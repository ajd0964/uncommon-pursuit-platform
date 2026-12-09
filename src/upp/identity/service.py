"""Identity operations over the identity schema. The database enforces the rules; these
functions set audit context and keep call sites short."""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp import crypto
from upp.db import set_context
from upp.identity import secrets

# How long a sign-in lasts before the person must sign in again. One shift, as a ruling
# held for the Principal's veto (decision 0004); the doors' refresh flow arrives with the
# service API (E03).
SESSION_TTL = timedelta(hours=8)


def _one(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def create_person(
    session: Session,
    given_name: str,
    family_name: str,
    *,
    preferred_name: str | None = None,
    registered_at: uuid.UUID | None = None,
) -> uuid.UUID:
    """A new person. `registered_at` is the entity (usually a property) whose team first
    recorded them; under row-level security a team may only register people at its own
    properties, and sees them from that moment."""
    return _one(
        session,
        "INSERT INTO identity.party (kind, given_name, family_name, preferred_name, "
        "registered_entity_id) VALUES ('person', :g, :f, :p, :e) RETURNING id",
        g=given_name,
        f=family_name,
        p=preferred_name,
        e=registered_at,
    )


def create_organization(
    session: Session, name: str, *, registered_at: uuid.UUID | None = None
) -> uuid.UUID:
    return _one(
        session,
        "INSERT INTO identity.party (kind, organization_name, registered_entity_id) "
        "VALUES ('organization', :n, :e) RETURNING id",
        n=name,
        e=registered_at,
    )


def merge_parties(
    session: Session, merged: uuid.UUID, survivor: uuid.UUID, *, reason: str, actor: str
) -> None:
    set_context(session, actor=actor)
    session.execute(
        text("SELECT identity.merge_party(:m, :s, :r)"), {"m": merged, "s": survivor, "r": reason}
    )


def close_of_day(day: date, tz: str) -> datetime:
    """The first instant after `day` ends in the property's time zone."""
    return datetime.combine(day + timedelta(days=1), time(0), ZoneInfo(tz))


def grant_role(
    session: Session,
    party: uuid.UUID,
    role: str,
    entity: uuid.UUID,
    *,
    start: datetime,
    end: datetime | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    set_context(session, actor=actor)
    return _one(
        session,
        "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
        "VALUES (:p, :r, :e, tstzrange(:s, :x, '[)')) RETURNING id",
        p=party,
        r=role,
        e=entity,
        s=start,
        x=end,
    )


def end_role(session: Session, role_id: uuid.UUID, *, at: datetime) -> None:
    session.execute(
        text(
            "UPDATE identity.party_role SET valid = tstzrange(lower(valid), :at, '[)') "
            "WHERE id = :id"
        ),
        {"id": role_id, "at": at},
    )


def record_consent(
    session: Session,
    party: uuid.UUID,
    purpose: str,
    *,
    granted: bool,
    evidence: str,
    channel: str | None = None,
    actor: str | None = None,
) -> uuid.UUID:
    set_context(session, actor=actor)
    return _one(
        session,
        "INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence) "
        "VALUES (:p, :u, :c, :g, :e) RETURNING id",
        p=party,
        u=purpose,
        c=channel,
        g=granted,
        e=evidence,
    )


def has_consent(session: Session, party: uuid.UUID, purpose: str, channel: str) -> bool:
    return _one(session, "SELECT identity.has_consent(:p, :u, :c)", p=party, u=purpose, c=channel)


# Sign-in ----------------------------------------------------------------------------------


def create_account(
    session: Session, party: uuid.UUID, login: str, password: str, *, n: int | None = None
) -> uuid.UUID:
    pw = secrets.hash_password(password, **({"n": n} if n else {}))
    return _one(
        session,
        "INSERT INTO identity.user_account (party_id, login, password_hash) "
        "VALUES (:p, lower(btrim(:l)), :h) RETURNING id",
        p=party,
        l=login,
        h=pw,
    )


def _totp_binding(account: uuid.UUID) -> bytes:
    """Associated data for a sealed TOTP secret: it opens only on its own account."""
    return b"identity.authenticator:" + account.bytes


def _open_totp(account: uuid.UUID, sealed: bytes) -> bytes:
    return crypto.open_sealed(bytes(sealed), bound_to=_totp_binding(account))


def enroll_totp(session: Session, account: uuid.UUID) -> tuple[uuid.UUID, bytes]:
    """A new, unconfirmed TOTP authenticator. The secret is returned once, to show the
    person as a QR code; it is stored only sealed (crypto.seal)."""
    secret = secrets.new_totp_secret()
    auth_id = _one(
        session,
        "INSERT INTO identity.authenticator (user_account_id, kind, secret) "
        "VALUES (:a, 'totp', :s) RETURNING id",
        a=account,
        s=crypto.seal(secret, bound_to=_totp_binding(account)),
    )
    return auth_id, secret


def confirm_totp(session: Session, authenticator: uuid.UUID, code: str, *, at: float | None = None):
    row = session.execute(
        text(
            "SELECT user_account_id, secret FROM identity.authenticator "
            "WHERE id = :i AND retired_at IS NULL"
        ),
        {"i": authenticator},
    ).one()
    step = secrets.match_totp(_open_totp(row.user_account_id, row.secret), code, at=at)
    if step is None:
        return False
    session.execute(
        text(
            "UPDATE identity.authenticator SET confirmed_at = clock_timestamp(), "
            "last_used_step = :s WHERE id = :i"
        ),
        {"s": step, "i": authenticator},
    )
    return True


_DUMMY: str | None = None


def _dummy_hash() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = secrets.hash_password("no such account")
    return _DUMMY


class SignIn(enum.StrEnum):
    OK = "ok"
    DENIED = "denied"
    NEEDS_CODE = "needs_code"
    NEEDS_ENROLMENT = "needs_enrolment"


@dataclass(frozen=True)
class SignInResult:
    outcome: SignIn
    account_id: uuid.UUID | None = None
    session_token: str | None = None
    session_id: uuid.UUID | None = None


def sign_in(
    session: Session,
    login: str,
    password: str,
    code: str | None = None,
    *,
    now: datetime | None = None,
    session_ttl: timedelta = SESSION_TTL,
    kind: str = "browser",
) -> SignInResult:
    """Password, then the person's roles, then the second factor. Every failure looks the
    same to the caller (DENIED), so a response never reveals which check failed.

    Runs as the sign-in role (upp_auth), the only role that may read password hashes and
    authenticators. On success it opens a session and returns its token once; the token is
    stored only as a SHA-256 digest, and row-level security reads the person from it.

    `kind` is the channel the session works on: "browser" for the cookie doors, "api" for
    the API (decision 0059). A session resolves only on its own channel."""
    at = now or datetime.now(ZoneInfo("UTC"))
    acct = session.execute(
        text(
            "SELECT id, password_hash, mfa_required FROM identity.user_account "
            "WHERE login = lower(btrim(:l))"
        ),
        {"l": login},
    ).one_or_none()
    if acct is None or not acct.password_hash:
        secrets.verify_password(password, _dummy_hash())  # same cost as a real check
        return SignInResult(SignIn.DENIED)
    if not secrets.verify_password(password, acct.password_hash):
        return SignInResult(SignIn.DENIED)
    if not _one(session, "SELECT identity.may_sign_in(:a, :t)", a=acct.id, t=at):
        return SignInResult(SignIn.DENIED)

    if acct.mfa_required:
        auth = session.execute(
            text(
                "SELECT id, user_account_id, secret, last_used_step FROM identity.authenticator "
                "WHERE user_account_id = :a AND confirmed_at IS NOT NULL AND retired_at IS NULL "
                "ORDER BY confirmed_at DESC LIMIT 1 FOR UPDATE"
            ),
            {"a": acct.id},
        ).one_or_none()
        if auth is None:
            return SignInResult(SignIn.NEEDS_ENROLMENT, acct.id)
        if code is None:
            return SignInResult(SignIn.NEEDS_CODE, acct.id)
        step = secrets.match_totp(
            _open_totp(auth.user_account_id, auth.secret),
            code,
            at=at.timestamp(),
            after_step=auth.last_used_step if auth.last_used_step is not None else -1,
        )
        if step is None:
            return SignInResult(SignIn.DENIED)
        session.execute(
            text("UPDATE identity.authenticator SET last_used_step = :s WHERE id = :i"),
            {"s": step, "i": auth.id},
        )

    session.execute(
        text("UPDATE identity.user_account SET last_sign_in_at = :t WHERE id = :a"),
        {"t": at, "a": acct.id},
    )
    # API tokens carry a recognisable prefix so a leaked one can be found by a scanner.
    token = ("upp_" if kind == "api" else "") + token_urlsafe(32)
    session_id = session.execute(
        text(
            "INSERT INTO identity.app_session (user_account_id, token_hash, created_at, "
            "expires_at, kind) VALUES (:a, sha256(convert_to(:t, 'UTF8')), :c, :x, :k) "
            "RETURNING id"
        ),
        {"a": acct.id, "t": token, "c": at, "x": at + session_ttl, "k": kind},
    ).scalar()
    return SignInResult(SignIn.OK, acct.id, token, session_id)


def sign_out(session: Session, token: str) -> None:
    """End the session the token names. Any role may call it; it touches only that row."""
    session.execute(text("SELECT identity.end_session(:t)"), {"t": token})


def reseal_totp_secrets(session: Session) -> int:
    """Re-seal every authenticator secret not under the active data key (key rotation).
    Run as the sign-in role. Returns the number re-sealed."""
    rows = session.execute(
        text("SELECT id, user_account_id, secret FROM identity.authenticator FOR UPDATE")
    ).all()
    n = 0
    for r in rows:
        new = crypto.reseal(bytes(r.secret), bound_to=_totp_binding(r.user_account_id))
        if new is not None:
            session.execute(
                text("UPDATE identity.authenticator SET secret = :s WHERE id = :i"),
                {"s": new, "i": r.id},
            )
            n += 1
    return n
