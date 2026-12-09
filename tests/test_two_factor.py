"""Two-step sign-in on every door (decision 0063): setting up an authenticator app at the
first sign-in, recovery codes, the Security screen, and the office's reset for a lost
phone. Service-level checks first, then the doors over HTTP on the synthetic Kingsbrook."""

from __future__ import annotations

import base64
import re
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate, as_role, db_raises
from upp.entity import EntityKind, create_entity
from upp.identity import secrets
from upp.identity.service import (
    SignIn,
    create_account,
    create_person,
    finish_enrolment,
    grant_role,
    issue_recovery_codes,
    reset_second_factor,
    sign_in,
    start_enrolment,
)
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build
from upp.web.security_pages import enrolment_ticket, ticket_account

T0 = datetime(2026, 1, 1, tzinfo=UTC)
FAST = 2**4
PW = "a long pass phrase for tests"


def q(session, sql, **params):
    return session.execute(text(sql), params)


@pytest.fixture
def ke(session):
    return create_entity(
        session, shortcode="KE", legal_name="Kingsbrook Estates", kind=EntityKind.SPE
    ).id


def _person(session, ke, login, role="resident"):
    p = create_person(session, "Avery", "Stone", registered_at=ke)
    grant_role(session, p, role, ke, start=T0)
    return p, create_account(session, p, login, PW, n=FAST)


def _code(secret: bytes) -> str:
    return secrets.totp(secret, secrets.totp_step())


# Service --------------------------------------------------------------------------------------


def test_every_new_account_needs_a_second_step(session, ke):
    _, acct = _person(session, ke, "new@example.com")
    with as_role(session, "upp_auth"):
        r = sign_in(session, "new@example.com", PW)
    assert r.outcome is SignIn.NEEDS_ENROLMENT and r.account_id == acct


def test_enrolment_confirms_issues_codes_and_signs_in(session, ke):
    party, acct = _person(session, ke, "enrol@example.com")
    with as_role(session, "upp_auth"):
        auth, secret = start_enrolment(session, acct)
        again, same = start_enrolment(session, acct)  # a reload shows the same key
        assert (again, same) == (auth, secret)
        assert finish_enrolment(session, acct, auth, "000000") is None
        token, codes = finish_enrolment(session, acct, auth, _code(secret))
    assert len(codes) == 10 and all(
        re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", c) for c in codes
    )
    with as_role(session, "upp_app", token):
        assert q(session, "SELECT governance.actor_party()").scalar() == party
        f = q(session, "SELECT * FROM identity.my_second_factor()").one()
        assert f.has_authenticator and f.codes_left == 10
    stored = (
        q(
            session,
            "SELECT code_hash FROM identity.recovery_code WHERE user_account_id = :a",
            a=acct,
        )
        .scalars()
        .all()
    )
    assert all(codes[0] not in h for h in stored)  # kept only as hashes


def test_a_recovery_code_signs_in_once(session, ke):
    _, acct = _person(session, ke, "lost@example.com")
    with as_role(session, "upp_auth"):
        auth, secret = start_enrolment(session, acct)
        _, codes = finish_enrolment(session, acct, auth, _code(secret))
        r = sign_in(session, "lost@example.com", PW, codes[3].lower().replace("-", " "))
        assert r.outcome is SignIn.OK
        r = sign_in(session, "lost@example.com", PW, codes[3])
        assert r.outcome is SignIn.DENIED  # used up
        fresh = issue_recovery_codes(session, acct, cost=FAST)
        assert sign_in(session, "lost@example.com", PW, codes[4]).outcome is SignIn.DENIED
        assert sign_in(session, "lost@example.com", PW, fresh[0]).outcome is SignIn.OK
    kinds = (
        q(session, "SELECT kind FROM identity.auth_event WHERE user_account_id = :a", a=acct)
        .scalars()
        .all()
    )
    assert "recovery_code_used" in kinds and "enrolled" in kinds


def test_the_doors_cannot_read_recovery_codes(session, ke):
    _, acct = _person(session, ke, "hidden@example.com")
    with as_role(session, "upp_auth"):
        auth, secret = start_enrolment(session, acct)
        token, _ = finish_enrolment(session, acct, auth, _code(secret))
    with as_role(session, "upp_app", token), db_raises(session, DBAPIError, match="permission"):
        q(session, "SELECT * FROM identity.recovery_code")


def test_the_office_resets_a_lost_phone_in_scope_only(session, ke):
    _, acct = _person(session, ke, "phone@example.com")
    with as_role(session, "upp_auth"):
        auth, secret = start_enrolment(session, acct)
        resident_token, _ = finish_enrolment(session, acct, auth, _code(secret))
    gm, gm_acct = _person(session, ke, "gm@example.com", role="team_member")
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=gm_acct)
    with as_role(session, "upp_auth"):
        gm_token = sign_in(session, "gm@example.com", PW).session_token
    with as_role(session, "upp_app", gm_token):
        reset_second_factor(session, acct)
    with as_role(session, "upp_app", resident_token):
        assert q(session, "SELECT governance.actor_party()").scalar() is None  # signed out
    with as_role(session, "upp_auth"):
        assert sign_in(session, "phone@example.com", PW).outcome is SignIn.NEEDS_ENROLMENT
    with as_role(session, "upp_app", gm_token), db_raises(session, DBAPIError, match="another"):
        reset_second_factor(session, gm_acct)  # never your own
    other = create_entity(session, shortcode="MP", legal_name="Maple", kind=EntityKind.SPE).id
    _, far = _person(session, other, "far@example.com")
    with as_role(session, "upp_app", gm_token), db_raises(session, DBAPIError, match="scope"):
        reset_second_factor(session, far)


def test_enrolment_tickets_are_signed_and_expire():
    import uuid

    a = uuid.uuid4()
    t = enrolment_ticket(a)
    assert ticket_account(t) == a
    assert ticket_account(t, now=time.time() + 601) is None
    body, mac = t.rsplit(".", 1)
    assert ticket_account(f"{uuid.uuid4()}.{body.split('.')[1]}.{mac}") is None
    assert ticket_account("garbage") is None and ticket_account(None) is None


# The doors -----------------------------------------------------------------------------------

WEB_DB = "upp_test_web_tfa"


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


def _client(world) -> TestClient:
    return TestClient(world["app"], base_url="https://testserver")


def _csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def _sql(world, sql, **params):
    with world["plain"].begin() as c:
        result = c.execute(text(sql), params)
        return result.scalar() if result.returns_rows else None


def test_first_sign_in_sets_up_the_second_step_then_codes_then_home(world):
    login, _ = world["logins"][0]
    _sql(world, "UPDATE identity.user_account SET mfa_required = true WHERE login = :l", l=login)
    c = _client(world)
    r = c.post("/sign-in", data={"login": login, "password": PASSWORD}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/sign-in/setup"
    assert "upp_session" not in c.cookies
    page = c.get("/sign-in/setup")
    assert "Set Up Your Second Step" in page.text and "data:image/svg+xml" in page.text
    key = re.search(r'aria-label="Setup key"><strong>([A-Z2-7 ]+)</strong>', page.text).group(1)
    secret = base64.b32decode(key.replace(" ", "") + "=" * (-len(key.replace(" ", "")) % 8))
    auth = re.search(r'name="authenticator" value="([0-9a-f-]+)"', page.text).group(1)
    wrong = c.post("/sign-in/setup", data={"authenticator": auth, "code": "000001"})
    assert "didn't match" in wrong.text
    done = c.post("/sign-in/setup", data={"authenticator": auth, "code": _code(secret)})
    assert "Save Your Recovery Codes" in done.text
    codes = re.findall(r"<strong>([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})</strong>", done.text)
    assert len(codes) == 10
    assert c.get("/").status_code == 200

    sec = c.get("/security")
    assert "Sign-In Security" in sec.text and "Second step set up" in sec.text
    assert "10 recovery codes left" in sec.text

    # Signing in again with a recovery code works once.
    other = _client(world)
    r = other.post("/sign-in", data={"login": login, "password": PASSWORD})
    assert "recovery code" in r.text
    r = other.post(
        "/sign-in",
        data={"login": login, "password": PASSWORD, "code": codes[0]},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "upp_session" in other.cookies

    # Sign out everywhere else ends the first browser's session.
    r = other.post("/security/sessions", data={"csrf": _csrf(other.get("/security").text)})
    assert "signed out everywhere else" in r.text
    assert c.get("/", follow_redirects=False).headers["location"] == "/sign-in"


def test_the_office_releases_a_lock_and_resets_a_second_step(world):
    login, _ = world["logins"][1]
    _sql(
        world,
        "UPDATE identity.user_account SET locked_until = now() + interval '1 hour' "
        "WHERE login = :l",
        l=login,
    )
    agreement = _sql(
        world,
        "SELECT ap.agreement_id FROM agreement.agreement_party ap JOIN identity.user_account ua "
        "ON ua.party_id = ap.party_id WHERE ua.login = :l LIMIT 1",
        l=login,
    )
    account = _sql(world, "SELECT id FROM identity.user_account WHERE login = :l", l=login)
    team = _client(world)
    team.post("/sign-in", data={"login": "jordan@kingsbrook.example", "password": PASSWORD})
    detail = team.get(f"/team/residents/{agreement}")
    assert "Portal Sign-In" in detail.text and "Locked after failed attempts" in detail.text
    r = team.post(
        f"/team/residents/{agreement}/sign-in/release",
        data={"csrf": _csrf(detail.text), "account": str(account)},
    )
    assert "sign-in lock is released" in r.text
    r = team.post(
        f"/team/residents/{agreement}/sign-in/reset",
        data={"csrf": _csrf(detail.text), "account": str(account)},
    )
    assert "second step is reset" in r.text
    kinds = {
        _sql(
            world,
            "SELECT string_agg(kind, ',') FROM identity.auth_event WHERE user_account_id = :a",
            a=account,
        )
    }
    assert "lock_released" in next(iter(kinds)) and "second_factor_reset" in next(iter(kinds))
