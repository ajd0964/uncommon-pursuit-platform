"""Passkeys (WebAuthn) on every door (decision 0064).

A passkey is a key pair made on the person's phone or computer; the platform keeps only the
public key. Signing in with one proves possession of the device and, because user
verification is required, the person's fingerprint, face or device PIN: two factors in one
touch, and it cannot be phished, because the browser signs only for this site's own name.

Registration happens from the Security screen after the person is signed in, with a fresh
six-digit code as a step-up check. Each challenge is single-use and lasts five minutes.
Only ECDSA P-256 and RSA signatures with SHA-256 are accepted, both FIPS-approved.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from upp.config import SecretMissing, is_production
from upp.identity.service import (
    SESSION_TTL,
    Client,
    SignIn,
    SignInResult,
    _log,
    _one,
    _open_session,
    _record_failure,
)

RP_NAME = "The Uncommon Pursuit"
ALGORITHMS = [
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]


class PasskeyRefused(ValueError):
    """The passkey could not be registered or used; the message is for the person."""


def relying_party(request_origin: str) -> tuple[str, str]:
    """(rp_id, origin). Production uses UPP_PUBLIC_ORIGIN only, never the request's Host
    header, which a caller controls; development and test fall back to the request."""
    origin = os.environ.get("UPP_PUBLIC_ORIGIN", "").strip().rstrip("/")
    if not origin:
        if is_production():
            raise SecretMissing("UPP_PUBLIC_ORIGIN must be set for passkeys outside development")
        origin = request_origin.rstrip("/")
    host = urlsplit(origin).hostname or ""
    if not host:
        raise SecretMissing("UPP_PUBLIC_ORIGIN is not an origin such as https://example.com")
    return host, origin


def _new_challenge(session: Session, purpose: str, account: uuid.UUID | None) -> bytes:
    challenge = os.urandom(32)
    session.execute(
        text(
            "INSERT INTO identity.webauthn_challenge (purpose, user_account_id, challenge) "
            "VALUES (:p, :a, :c)"
        ),
        {"p": purpose, "a": account, "c": challenge},
    )
    return challenge


def _take_challenge(session: Session, client_data: bytes, purpose: str, account=None) -> bytes:
    """The challenge the browser signed, if it is ours, unused, unexpired and for this
    purpose (and account); it is then used up."""
    challenge = parse_client_data_json(client_data).challenge
    row = session.execute(
        text(
            "UPDATE identity.webauthn_challenge SET used_at = clock_timestamp() "
            "WHERE challenge = :c AND purpose = :p AND used_at IS NULL "
            "AND expires_at > clock_timestamp() "
            "AND (CAST(:a AS uuid) IS NULL OR user_account_id = CAST(:a AS uuid)) RETURNING id"
        ),
        {"c": challenge, "p": purpose, "a": account},
    ).one_or_none()
    if row is None:
        raise PasskeyRefused("That request expired. Please try again.")
    return challenge


# Registration ---------------------------------------------------------------------------------


def registration_options(session: Session, account: uuid.UUID, rp_id: str) -> str:
    """Options for navigator.credentials.create, as JSON. Run as upp_auth."""
    # The sign-in role reads accounts, not people, so the device shows the sign-in email.
    login = session.execute(
        text("SELECT login FROM identity.user_account WHERE id = :a"), {"a": account}
    ).scalar_one()
    existing = session.execute(
        text(
            "SELECT credential_id FROM identity.passkey WHERE user_account_id = :a "
            "AND retired_at IS NULL"
        ),
        {"a": account},
    ).scalars()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        user_id=account.bytes,
        user_name=login,
        user_display_name=login,
        challenge=_new_challenge(session, "register", account),
        timeout=300_000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(c)) for c in existing],
        supported_pub_key_algs=ALGORITHMS,
    )
    return options_to_json(options)


def finish_registration(
    session: Session,
    account: uuid.UUID,
    credential_json: str,
    name: str,
    rp_id: str,
    origin: str,
    *,
    client: Client | None = None,
) -> uuid.UUID:
    """Verify the new passkey and keep its public key. Run as upp_auth."""
    try:
        credential = parse_registration_credential_json(credential_json)
        challenge = _take_challenge(
            session, credential.response.client_data_json, "register", account
        )
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
            supported_pub_key_algs=ALGORITHMS,
        )
    except PasskeyRefused:
        raise
    except Exception as exc:  # malformed, wrong origin, unsupported key: all one answer
        raise PasskeyRefused("That passkey could not be added. Please try again.") from exc
    label = " ".join((name or "").split())[:60] or "Passkey"
    passkey_id = session.execute(
        text(
            "INSERT INTO identity.passkey (user_account_id, credential_id, public_key, "
            "sign_count, name, backed_up) VALUES (:a, :c, :k, :n, :l, :b) RETURNING id"
        ),
        {
            "a": account,
            "c": verified.credential_id,
            "k": verified.credential_public_key,
            "n": verified.sign_count,
            "l": label,
            "b": bool(verified.credential_backed_up),
        },
    ).scalar_one()
    _log(session, "passkey_added", account, None, None, client, label)
    return passkey_id


# Sign-in ---------------------------------------------------------------------------------------


def sign_in_options(session: Session, rp_id: str) -> str:
    """Options for navigator.credentials.get, as JSON: any passkey for this site, chosen on
    the device, so the person types nothing. Run as upp_auth."""
    options = generate_authentication_options(
        rp_id=rp_id,
        challenge=_new_challenge(session, "sign_in", None),
        timeout=300_000,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return options_to_json(options)


def passkey_sign_in(
    session: Session,
    credential_json: str,
    rp_id: str,
    origin: str,
    *,
    now: datetime | None = None,
    client: Client | None = None,
) -> SignInResult:
    """Sign in with a passkey. Every refusal looks the same (DENIED). Run as upp_auth."""
    at = now or datetime.now(ZoneInfo("UTC"))
    try:
        credential = parse_authentication_credential_json(credential_json)
    except Exception:
        return SignInResult(SignIn.DENIED)
    key = session.execute(
        text(
            "SELECT k.id, k.public_key, k.sign_count, ua.id AS account, ua.failed_attempts, "
            "ua.last_failed_at, ua.locked_until FROM identity.passkey k "
            "JOIN identity.user_account ua ON ua.id = k.user_account_id "
            "WHERE k.credential_id = :c AND k.retired_at IS NULL FOR UPDATE OF k, ua"
        ),
        {"c": credential.raw_id},
    ).one_or_none()
    if key is None:
        _log(session, "denied_passkey", None, "unknown passkey", at, client)
        return SignInResult(SignIn.DENIED)
    if key.locked_until is not None and key.locked_until > at:
        _log(session, "denied_locked", key.account, None, at, client)
        return SignInResult(SignIn.DENIED)
    try:
        challenge = _take_challenge(session, credential.response.client_data_json, "sign_in")
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=bytes(key.public_key),
            credential_current_sign_count=key.sign_count,
            require_user_verification=True,
        )
    except Exception:
        acct = SimpleNamespace(
            id=key.account, failed_attempts=key.failed_attempts, last_failed_at=key.last_failed_at
        )
        _record_failure(session, acct, at, client, "denied_passkey")
        return SignInResult(SignIn.DENIED)
    if not _one(session, "SELECT identity.may_sign_in(:a, :t)", a=key.account, t=at):
        _log(session, "denied_role", key.account, None, at, client)
        return SignInResult(SignIn.DENIED)
    session.execute(
        text(
            "UPDATE identity.passkey SET sign_count = :n, last_used_at = :t, backed_up = :b "
            "WHERE id = :i"
        ),
        {
            "n": verified.new_sign_count,
            "t": at,
            "b": bool(verified.credential_backed_up),
            "i": key.id,
        },
    )
    session.execute(
        text(
            "UPDATE identity.user_account SET last_sign_in_at = :t, failed_attempts = 0, "
            "last_failed_at = NULL, locked_until = NULL WHERE id = :a"
        ),
        {"t": at, "a": key.account},
    )
    _log(session, "signed_in_passkey", key.account, None, at, client)
    token, _ = _open_session(session, key.account, at, SESSION_TTL, client)
    return SignInResult(SignIn.OK, key.account, token)
