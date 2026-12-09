"""Passkeys (decision 0064): registration and sign-in with a software authenticator that
signs exactly as a phone or security key does (ECDSA P-256, "none" attestation)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import UTC, datetime

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate, as_role
from upp.entity import EntityKind, create_entity
from upp.identity import secrets
from upp.identity.passkeys import (
    PasskeyRefused,
    finish_registration,
    passkey_sign_in,
    registration_options,
    relying_party,
    sign_in_options,
)
from upp.identity.service import (
    SignIn,
    create_account,
    create_person,
    finish_enrolment,
    grant_role,
    reset_second_factor,
    start_enrolment,
)
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

T0 = datetime(2026, 1, 1, tzinfo=UTC)
FAST = 2**4
PW = "a long pass phrase for tests"
RP, ORIGIN = "testserver", "https://testserver"


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class SoftAuthenticator:
    """A passkey on a pretend device: one key pair, a counter, user verification on."""

    def __init__(self, rp_id: str = RP, origin: str = ORIGIN):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.count = 0
        self.rp_id, self.origin = rp_id, origin

    def _client_data(self, kind: str, challenge: str) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}
        ).encode()

    def create(self, options: dict) -> dict:
        nums = self.key.public_key().public_numbers()
        cose = cbor2.dumps(
            {1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")}
        )
        auth_data = (
            hashlib.sha256(self.rp_id.encode()).digest()
            + bytes([0x45])  # user present, user verified, attested credential data
            + self.count.to_bytes(4, "big")
            + bytes(16)
            + len(self.cred_id).to_bytes(2, "big")
            + self.cred_id
            + cose
        )
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        cd = self._client_data("webauthn.create", options["challenge"])
        return {
            "id": b64u(self.cred_id),
            "rawId": b64u(self.cred_id),
            "type": "public-key",
            "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(att)},
            "clientExtensionResults": {},
        }

    def get(self, options: dict, *, user_handle: bytes = b"") -> dict:
        self.count += 1
        auth_data = (
            hashlib.sha256(self.rp_id.encode()).digest()
            + bytes([0x05])  # user present, user verified
            + self.count.to_bytes(4, "big")
        )
        cd = self._client_data("webauthn.get", options["challenge"])
        sig = self.key.sign(auth_data + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": b64u(self.cred_id),
            "rawId": b64u(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64u(cd),
                "authenticatorData": b64u(auth_data),
                "signature": b64u(sig),
                "userHandle": b64u(user_handle),
            },
            "clientExtensionResults": {},
        }


def q(session, sql, **params):
    return session.execute(text(sql), params)


@pytest.fixture
def ke(session):
    return create_entity(
        session, shortcode="KE", legal_name="Kingsbrook Estates", kind=EntityKind.SPE
    ).id


def _enrolled(session, ke, login, role="resident"):
    p = create_person(session, "Avery", "Stone", registered_at=ke)
    grant_role(session, p, role, ke, start=T0)
    acct = create_account(session, p, login, PW, n=FAST)
    with as_role(session, "upp_auth"):
        auth, secret = start_enrolment(session, acct)
        token, _ = finish_enrolment(session, acct, auth, secrets.totp(secret, secrets.totp_step()))
    return p, acct, token


def _register(session, acct, device: SoftAuthenticator, name="My phone"):
    with as_role(session, "upp_auth"):
        options = json.loads(registration_options(session, acct, RP))
        assert options["authenticatorSelection"]["userVerification"] == "required"
        return finish_registration(
            session, acct, json.dumps(device.create(options)), name, RP, ORIGIN
        )


def _sign_in(session, device: SoftAuthenticator, **kw):
    with as_role(session, "upp_auth"):
        options = json.loads(sign_in_options(session, RP))
        cred = device.get(options)
        return passkey_sign_in(session, json.dumps(cred), RP, ORIGIN, **kw), cred


def test_a_registered_passkey_signs_in_with_one_touch(session, ke):
    party, acct, _ = _enrolled(session, ke, "pk@example.com")
    device = SoftAuthenticator()
    _register(session, acct, device)
    result, _ = _sign_in(session, device)
    assert result.outcome is SignIn.OK
    with as_role(session, "upp_app", result.session_token):
        assert q(session, "SELECT governance.actor_party()").scalar() == party
        names = q(session, "SELECT name FROM identity.my_passkeys()").scalars().all()
        assert names == ["My phone"]
    row = q(session, "SELECT sign_count, last_used_at FROM identity.passkey").one()
    assert row.sign_count == 1 and row.last_used_at is not None
    kinds = (
        q(session, "SELECT kind FROM identity.auth_event WHERE user_account_id = :a", a=acct)
        .scalars()
        .all()
    )
    assert "passkey_added" in kinds and "signed_in_passkey" in kinds


def test_a_signed_response_cannot_be_replayed(session, ke):
    _, acct, _ = _enrolled(session, ke, "replay@example.com")
    device = SoftAuthenticator()
    _register(session, acct, device)
    result, cred = _sign_in(session, device)
    assert result.outcome is SignIn.OK
    with as_role(session, "upp_auth"):
        again = passkey_sign_in(session, json.dumps(cred), RP, ORIGIN)
    assert again.outcome is SignIn.DENIED


def test_a_phishing_site_cannot_use_the_passkey(session, ke):
    _, acct, _ = _enrolled(session, ke, "phish@example.com")
    device = SoftAuthenticator()
    _register(session, acct, device)
    device.origin = "https://testserver.evil.example"  # the browser signs for the page's origin
    result, _ = _sign_in(session, device)
    assert result.outcome is SignIn.DENIED


def test_a_cloned_key_with_a_stale_counter_is_refused(session, ke):
    _, acct, _ = _enrolled(session, ke, "clone@example.com")
    device = SoftAuthenticator()
    _register(session, acct, device)
    assert _sign_in(session, device)[0].outcome is SignIn.OK
    assert _sign_in(session, device)[0].outcome is SignIn.OK
    device.count = 0  # a copy of the key that has fallen behind
    assert _sign_in(session, device)[0].outcome is SignIn.DENIED


def test_registration_needs_its_own_fresh_challenge(session, ke):
    _, acct, _ = _enrolled(session, ke, "reg@example.com")
    device = SoftAuthenticator()
    with as_role(session, "upp_auth"):
        forged = {"challenge": b64u(os.urandom(32))}
        with pytest.raises(PasskeyRefused):
            finish_registration(session, acct, json.dumps(device.create(forged)), "x", RP, ORIGIN)


def test_removed_and_reset_passkeys_no_longer_sign_in(session, ke):
    _, acct, token = _enrolled(session, ke, "gone@example.com")
    phone, laptop = SoftAuthenticator(), SoftAuthenticator()
    phone_id = _register(session, acct, phone, "Phone")
    _register(session, acct, laptop, "Laptop")
    with as_role(session, "upp_app", token):
        assert q(session, "SELECT identity.retire_my_passkey(:k)", k=phone_id).scalar()
    assert _sign_in(session, phone)[0].outcome is SignIn.DENIED
    assert _sign_in(session, laptop)[0].outcome is SignIn.OK

    gm = create_person(session, "Jordan", "Blake", registered_at=ke)
    grant_role(session, gm, "team_member", ke, start=T0)
    gm_acct = create_account(session, gm, "gm@example.com", PW, n=FAST)
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=gm_acct)
    from upp.identity.service import sign_in

    with as_role(session, "upp_auth"):
        gm_token = sign_in(session, "gm@example.com", PW).session_token
    with as_role(session, "upp_app", gm_token):
        reset_second_factor(session, acct)
    assert _sign_in(session, laptop)[0].outcome is SignIn.DENIED


def test_production_takes_the_origin_from_configuration_only(monkeypatch):
    from upp.config import SecretMissing

    monkeypatch.setenv("UPP_ENV", "production")
    monkeypatch.delenv("UPP_PUBLIC_ORIGIN", raising=False)
    with pytest.raises(SecretMissing):
        relying_party("https://attacker.example")
    monkeypatch.setenv("UPP_PUBLIC_ORIGIN", "https://portal.example.com/")
    assert relying_party("https://attacker.example") == (
        "portal.example.com",
        "https://portal.example.com",
    )


# The doors ------------------------------------------------------------------------------------

WEB_DB = "upp_test_web_passkey"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, WEB_DB, TEMPLATE)
    url = TEST_URL.set(database=WEB_DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, **demo}
    plain.dispose()
    ledger.dispose()


def test_add_a_passkey_on_the_security_screen_then_sign_in_with_it(world):
    login, _ = world["logins"][0]
    with world["plain"].begin() as c:
        c.execute(
            text("UPDATE identity.user_account SET mfa_required = true WHERE login = :l"),
            {"l": login},
        )
    browser = TestClient(world["app"], base_url=ORIGIN)
    browser.post("/sign-in", data={"login": login, "password": PASSWORD})
    page = browser.get("/sign-in/setup").text
    key = re.search(r'aria-label="Setup key"><strong>([A-Z2-7 ]+)</strong>', page).group(1)
    key = key.replace(" ", "")
    secret = base64.b32decode(key + "=" * (-len(key) % 8))
    auth = re.search(r'name="authenticator" value="([0-9a-f-]+)"', page).group(1)
    browser.post(
        "/sign-in/setup",
        data={"authenticator": auth, "code": secrets.totp(secret, secrets.totp_step())},
    )
    sec = browser.get("/security").text
    assert "Add a Passkey" in sec and "/static/passkey.js" in sec
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', sec).group(1)

    assert browser.post("/security/passkeys/options", json={}).status_code == 403  # no token
    options = browser.post("/security/passkeys/options", json={}, headers={"X-CSRF": csrf}).json()
    device = SoftAuthenticator()
    cred = device.create(options)
    # The step-up code is the next one: the current step was spent on setup.
    import time

    code = secrets.totp(secret, secrets.totp_step(time.time() + 30))
    r = browser.post(
        "/security/passkeys",
        json={"credential": cred, "name": "Kitchen iPad", "code": "000000"},
        headers={"X-CSRF": csrf},
    )
    assert r.status_code == 400 and "didn't match" in r.json()["message"]
    options = browser.post("/security/passkeys/options", json={}, headers={"X-CSRF": csrf}).json()
    r = browser.post(
        "/security/passkeys",
        json={"credential": device.create(options), "name": "Kitchen iPad", "code": code},
        headers={"X-CSRF": csrf},
    )
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert "Kitchen iPad" in browser.get("/security").text

    fresh = TestClient(world["app"], base_url=ORIGIN)
    assert "Sign In With a Passkey" in fresh.get("/sign-in").text
    options = fresh.post("/sign-in/passkey/options").json()
    r = fresh.post("/sign-in/passkey", content=json.dumps(device.get(options)))
    assert r.status_code == 200 and r.json()["next"] == "/"
    assert fresh.get("/").status_code == 200
    bad = fresh.post("/sign-in/passkey", content="{not json")
    assert bad.status_code == 401
