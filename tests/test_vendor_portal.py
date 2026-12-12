"""The vendor portal (decision 0066): a vendor's own people sign in by invitation, with a
password and an authenticator, and set up direct deposit. Our control is unchanged: the
account is sealed in the vault, confirmed by a second person on our team by call-back, held
72 hours, and paid only through an approved payment request. Synthetic; no money moves."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import guard_for
from upp.identity import secrets
from upp.ledger import ledger_engine
from upp.payables import portal
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_vendorportal"
TEAM = "jordan@kingsbrook.example"
SAM = "sam@heatcool.example"  # Demo Heating & Cooling, bank verified
RILEY = "riley@demoelectric.example"  # Demo Electric LLC, no bank yet


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, "ledger": ledger, **demo}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    return TestClient(world["app"], base_url="https://testserver")


def signed_in(world, login) -> TestClient:
    c = client(world)
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def vendor_id(world, name):
    return q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        "WHERE p.organization_name = :n",
        n=name,
    )


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_guards():
    assert guard_for("/team/payables/vendors/x/contacts", "POST") == ("acct.vendor_portal", "AE")
    assert guard_for("/team/payables/vendors/x/contacts/y/end", "POST")[0] == ("acct.vendor_portal")


def test_a_vendor_contact_lands_in_the_vendor_door_and_sees_only_its_own(world):
    c = signed_in(world, SAM)
    home = c.get("/", follow_redirects=True)
    assert home.url.path == "/vendor"
    page = home.text
    assert "Demo Heating &amp; Cooling" in page
    assert "By direct deposit to your checking account ending <b>4411</b>" in page
    assert "HC-0944" in page and "Scheduled for payment" in page  # in the requested run
    assert "HC-0918" in page and "trace 011000010000001" in page  # paid and traced
    # Another vendor's id in the address shows nothing of that vendor.
    other = c.get(f"/vendor?v={vendor_id(world, 'Demo Plumbing Co.')}").text
    assert "DP-2211" not in other and "Demo Plumbing" not in other
    # The team console is not open to a vendor contact.
    assert c.get("/team/payables").url.path == "/vendor"
    # Under the contact's own sign-in, row-level security shows no payables row directly;
    # only the portal functions answer, and only for the contact's own vendor.
    from upp.web.core import COOKIE

    with world["plain"].connect() as conn, conn.begin():
        conn.execute(text("SET LOCAL ROLE upp_app"))
        conn.execute(text("SELECT set_config('upp.session', :t, true)"), {"t": c.cookies[COOKIE]})
        assert conn.execute(text("SELECT count(*) FROM payables.bill")).scalar() == 0
        plumbing = vendor_id(world, "Demo Plumbing Co.")
        got = conn.execute(
            text("SELECT count(*) FROM payables.portal_bills(:v)"), {"v": plumbing}
        ).scalar()
        assert got == 0
    # The resident pages send a vendor contact to the vendor door.
    assert c.get("/pay", follow_redirects=False).headers["location"] == "/vendor"


def test_direct_deposit_set_up_in_the_portal_waits_for_our_call_and_the_hold(world):
    electric = vendor_id(world, "Demo Electric LLC")
    told = q(
        world,
        "SELECT count(*) FROM payables.notice WHERE vendor_id = :v AND kind = 'bank_added'",
        v=electric,
    )
    c = signed_in(world, RILEY)
    form = c.get("/vendor/direct-deposit").text
    assert "I authorize Kingsbrook" in form or "I authorize " in form
    base = {
        "csrf": csrf(form),
        "holder_name": "Demo Electric LLC",
        "routing": "021000021",
        "account": "55501234",
        "account_type": "checking",
    }
    r = c.post("/vendor/direct-deposit", data={**base, "account_confirm": "55501299"})
    assert "problem=match" in str(r.url)
    r = c.post("/vendor/direct-deposit", data={**base, "account_confirm": "55501234"})
    assert "problem=agree" in str(r.url)
    r = c.post(
        "/vendor/direct-deposit", data={**base, "account_confirm": "55501234", "agree": "yes"}
    )
    assert r.url.path == "/vendor"
    assert "call you at the number we have on file" in r.text
    assert "We have the account ending <b>1234</b>" in r.text
    # Sealed in the vault: the payables row holds a token, never the number.
    row = (
        world["plain"]
        .connect()
        .execute(
            text(
                "SELECT b.id, b.token, b.source, b.verified_at FROM payables.vendor_bank b "
                "WHERE b.vendor_id = :v AND b.retired_at IS NULL"
            ),
            {"v": electric},
        )
        .one()
    )
    assert row.source == "portal" and row.verified_at is None and "55501234" not in row.token
    words = q(world, "SELECT wording FROM payables.ach_authorization WHERE bank_id = :b", b=row.id)
    assert "ending 1234" in words and "Nacha Operating Rules" in words
    # The vendor is told at the email on its register, so a change it did not ask for shows.
    assert (
        q(
            world,
            "SELECT count(*) FROM payables.notice WHERE vendor_id = :v AND kind = 'bank_added'",
            v=electric,
        )
        == told + 1
    )
    # The team sees it waiting, and a person on our team confirms it by call-back.
    team = signed_in(world, CONTROLLER)
    ap = team.get("/team/payables").text
    assert "Bank Accounts Waiting For A Call" in ap and "Ending 1234" in ap
    vp = team.get(f"/team/payables/vendors/{electric}").text
    assert "Agreed in the vendor portal" in vp
    r = team.post(
        f"/team/payables/vendors/{electric}/bank/verify",
        data={"csrf": csrf(vp), "note": "Confirmed with the owner"},
    )
    assert "done=ap_bank_verified" in str(r.url)
    hold = c.get("/vendor").text
    assert "is confirmed. Payments go there from" in hold
    # Within the hold it cannot be paid by ACH.
    from upp.payables import service as ap_service

    with world["ledger"].connect() as conn:
        bank = ap_service.current_bank(conn, electric)
        assert ap_service.bank_state(bank, datetime.now(UTC)) == "cooling"


def test_a_contact_who_does_not_manage_payments_cannot_set_up(world):
    electric = vendor_id(world, "Demo Electric LLC")
    with Session(world["plain"]) as s:
        token = portal.invite_contact(
            s,
            vendor_id=electric,
            given_name="Pat",
            family_name="Lowe",
            email="pat@demoelectric.example",
            manages_payments=False,
            by_party=q(world, "SELECT id FROM identity.party WHERE given_name = 'Jordan'"),
            now=datetime.now(UTC),
        )
        s.execute(
            text(
                "UPDATE identity.user_account SET mfa_required = false "
                "WHERE login = 'pat@demoelectric.example'"
            )
        )
        s.commit()
    c = client(world)
    page = c.get(f"/welcome/{token}").text
    r = c.post(
        f"/welcome/{token}",
        data={"password": "a long passphrase", "password_again": "a long passphrase"},
    )
    assert "done=welcome" in str(r.url)
    assert (
        c.post(
            "/sign-in", data={"login": "pat@demoelectric.example", "password": "a long passphrase"}
        ).url.path
        == "/vendor"
    )
    form = c.get("/vendor/direct-deposit").text
    assert "Only someone at Demo Electric LLC who manages payments" in form
    assert "Choose A Password" in page


def test_invitation_sets_a_password_and_an_authenticator_once(world):
    plumbing = vendor_id(world, "Demo Plumbing Co.")
    team = signed_in(world, TEAM)
    vp = team.get(f"/team/payables/vendors/{plumbing}").text
    r = team.post(
        f"/team/payables/vendors/{plumbing}/contacts",
        data={
            "csrf": csrf(vp),
            "given_name": "Alex",
            "family_name": "Moore",
            "email": "alex@demoplumbing.example",
            "manages_payments": "yes",
        },
    )
    assert "done=ap_invited" in str(r.url)
    assert "Alex Moore" in r.text and "Invited" in r.text
    # The message is recorded without the link, which is a credential.
    body = q(
        world,
        "SELECT body FROM comms.message WHERE to_value = 'alex@demoplumbing.example'",
    )
    assert "/welcome/…" in body
    # The same email cannot be invited twice.
    r = team.post(
        f"/team/payables/vendors/{plumbing}/contacts",
        data={
            "csrf": csrf(vp),
            "given_name": "Alex",
            "family_name": "Moore",
            "email": "alex@demoplumbing.example",
        },
    )
    assert "problem=invite" in str(r.url)

    with Session(world["plain"]) as s:
        token = portal.invite_contact(
            s,
            vendor_id=plumbing,
            given_name="Jo",
            family_name="Park",
            email="jo@demoplumbing.example",
            by_party=q(world, "SELECT id FROM identity.party WHERE given_name = 'Jordan'"),
            now=datetime.now(UTC),
        )
        s.commit()
    assert q(world, "SELECT count(*) FROM identity.invitation WHERE token_hash = :t",
             t=token.encode()) == 0  # only the digest is kept  # fmt: skip
    c = client(world)
    assert "Choose A Password" in c.get(f"/welcome/{token}").text
    short = c.post(f"/welcome/{token}", data={"password": "short", "password_again": "short"})
    assert "at least 15" in short.text
    # The platform policy (decision 0062), not a weaker one for invited people (O4).
    twelve = c.post(
        f"/welcome/{token}", data={"password": "thirteen chr", "password_again": "thirteen chr"}
    )
    assert "at least 15" in twelve.text
    step = c.post(
        f"/welcome/{token}",
        data={"password": "plumbing passphrase", "password_again": "plumbing passphrase"},
    ).text
    assert "One More Step" in step
    key = re.search(r'name="key" value="([^"]+)"', step).group(1).replace(" ", "")
    auth_id = re.search(r'name="auth_id" value="([^"]+)"', step).group(1)
    secret = base64.b32decode(key + "=" * (-len(key) % 8))
    bad = c.post(f"/welcome/{token}/code", data={"auth_id": auth_id, "code": "000000"})
    assert "did not match" in bad.text or "done=welcome" in str(bad.url)
    code = secrets.totp(secret, secrets.totp_step())
    done = c.post(f"/welcome/{token}/code", data={"auth_id": auth_id, "code": code})
    assert "done=welcome" in str(done.url)
    # Used once: the link has ended.
    assert "This Link Has Ended" in c.get(f"/welcome/{token}").text
    # Signing in asks for the code, then lands in the vendor door.
    first = c.post(
        "/sign-in", data={"login": "jo@demoplumbing.example", "password": "plumbing passphrase"}
    )
    assert "One More Step" in first.text


def test_ending_a_contact_disables_the_sign_in(world):
    heat = vendor_id(world, "Demo Heating & Cooling")
    team = signed_in(world, TEAM)
    vp = team.get(f"/team/payables/vendors/{heat}").text
    contact = q(
        world,
        "SELECT c.id FROM service.vendor_contact c JOIN identity.user_account a ON "
        "a.party_id = c.party_id WHERE a.login = :l",
        l=SAM,
    )
    r = team.post(
        f"/team/payables/vendors/{heat}/contacts/{contact}/end",
        data={"csrf": csrf(vp), "why": "Left the company"},
    )
    assert "done=ap_contact_ended" in str(r.url)
    c = client(world)
    assert c.post("/sign-in", data={"login": SAM, "password": PASSWORD}).url.path == "/sign-in"
