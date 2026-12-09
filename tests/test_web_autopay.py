"""Payment methods and autopay in the portal and the console (decision 0053): the resident
adds a bank account, confirms the two small deposits, pays from it, signs an autopay and ends
it; the office sees enrollments, runs the day, sends the bank file and records a return.
Synthetic community; simulated bank; no money moves."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_webautopay"
TEAM = "jordan@kingsbrook.example"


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


def signed_in(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def add_and_confirm(me) -> str:
    page = me.get("/pay/methods").text
    r = me.post(
        "/pay/methods/bank",
        data={
            "csrf": csrf(page),
            "holder": "Test Holder",
            "routing": "011000015",
            "account": "4400 1234 5678",
            "account_again": "440012345678",
            "account_type": "checking",
        },
    )
    assert "Two small deposits are on their way" in r.text
    assert "Checking ending 5678" in r.text
    assert "440012345678" not in r.text
    token = re.search(r"/pay/methods/bank/(tok_b_[^/]+)/confirm", r.text).group(1)
    first, second = re.search(
        r"The amounts are ([0-9]+\.[0-9]{2}) and ([0-9]+\.[0-9]{2})", r.text
    ).groups()
    r = me.post(
        f"/pay/methods/bank/{token}/confirm",
        data={"csrf": csrf(r.text), "first": first, "second": second},
    )
    assert "Account confirmed" in r.text
    return token


def test_resident_adds_confirms_pays_and_signs_autopay(world):
    login, h = world["logins"][2]
    team = signed_in(world)
    bill = team.get("/team/billing").text
    month = re.search(r'name="month" value="([0-9-]+)"', bill).group(1)
    team.post("/team/billing/run", data={"csrf": csrf(bill), "month": month})

    me = signed_in(world, login)
    # Mismatched account numbers are caught before anything is sealed.
    page = me.get("/pay/methods").text
    r = me.post(
        "/pay/methods/bank",
        data={
            "csrf": csrf(page),
            "holder": "X",
            "routing": "011000015",
            "account": "111122223333",
            "account_again": "111122224444",
            "account_type": "checking",
        },
    )
    assert "match. Please type them again" in r.text
    assert (
        q(world, "SELECT count(*) FROM payments.bank_method WHERE party_id = :p", p=h.party_id) == 0
    )

    token = add_and_confirm(me)

    # Autopay set-up: review, then sign.
    page = me.get("/pay/autopay").text
    assert "Set Up Autopay" in page and "Checking ending 5678" in page
    r = me.post(
        "/pay/autopay/review",
        data={"csrf": csrf(page), "method": token, "rule": "balance", "limit": "3000", "day": "1"},
    )
    assert "Sign Your Autopay" in r.text and "not a condition of my lease" in r.text
    sha = re.search(r'name="sha" value="([0-9a-f]{64})"', r.text).group(1)
    form = {
        "csrf": csrf(r.text),
        "method": token,
        "rule": "balance",
        "limit": "3000.00",
        "day": "1",
        "sha": sha,
        "agree": "yes",
    }
    bad = me.post("/pay/autopay", data=form | {"signed_name": "Somebody Else"})
    assert "Please type your name" in bad.text
    name = f"{h.given_name} {h.family_name}"
    ok = me.post("/pay/autopay", data=form | {"signed_name": name})
    assert "Autopay is set up" in ok.text and "Autopay Is On" in ok.text
    assert (
        q(world, "SELECT signed_name FROM payments.autopay WHERE party_id = :p", p=h.party_id)
        == name
    )

    # Pay by bank from the Pay screen.
    pay = me.get("/pay").text
    assert "Autopay is on" in pay
    assert "all paid up" not in pay
    amount = re.search(r'name="amount" value="([0-9.]+)"', pay).group(1)
    r = me.post("/pay", data={"csrf": csrf(pay), "amount": amount, "method": "ach", "bank": token})
    assert "Thank you" in r.text
    assert (
        q(
            world,
            "SELECT count(*) FROM payments.ach_debit WHERE party_id = :p AND NOT recurring",
            p=h.party_id,
        )
        == 1
    )

    # The office sees the enrollment and the debit, sends the file and records a return.
    page = team.get("/team/autopay").text
    assert "Enrolled Homes" in page and "Checking account ending 5678" in page
    r = team.post("/team/autopay/file", data={"csrf": csrf(page)})
    assert "bank file is built" in r.text or "No bank debits" in r.text
    debit = q(world, "SELECT id FROM payments.ach_debit WHERE party_id = :p", p=h.party_id)
    assert debit
    r = team.post(
        f"/team/autopay/debits/{debit}/return", data={"csrf": csrf(r.text), "code": "R01"}
    )
    assert "Return recorded" in r.text
    assert "Returned R01" in r.text

    # The household ends autopay itself.
    page = me.get("/pay/autopay").text
    autopay_id = re.search(r"/pay/autopay/([0-9a-f-]{36})/end", page).group(1)
    r = me.post(f"/pay/autopay/{autopay_id}/end", data={"csrf": csrf(page)})
    assert "Autopay has ended" in r.text
    assert q(world, "SELECT status FROM payments.autopay WHERE id = :i", i=autopay_id) == "ended"


def test_removing_the_account_ends_autopay_and_others_cannot_touch_it(world):
    login, h = world["logins"][3]
    me = signed_in(world, login)
    token = add_and_confirm(me)
    page = me.get("/pay/autopay").text
    r = me.post(
        "/pay/autopay/review",
        data={"csrf": csrf(page), "method": token, "rule": "fixed", "limit": "100", "day": "15"},
    )
    sha = re.search(r'name="sha" value="([0-9a-f]{64})"', r.text).group(1)
    me.post(
        "/pay/autopay",
        data={
            "csrf": csrf(r.text),
            "method": token,
            "rule": "fixed",
            "limit": "100.00",
            "day": "15",
            "sha": sha,
            "agree": "yes",
            "signed_name": f"{h.given_name} {h.family_name}",
        },
    )
    autopay_id = q(
        world,
        "SELECT id FROM payments.autopay WHERE party_id = :p AND status = 'active'",
        p=h.party_id,
    )
    assert autopay_id

    other_login, _ = world["logins"][4]
    other = signed_in(world, other_login)
    page = other.get("/pay/methods").text
    assert token not in page
    assert (
        other.post(f"/pay/methods/bank/{token}/remove", data={"csrf": csrf(page)}).status_code
        == 404
    )
    assert (
        other.post(f"/pay/autopay/{autopay_id}/end", data={"csrf": csrf(page)}).status_code == 404
    )
    assert q(world, "SELECT status FROM payments.autopay WHERE id = :i", i=autopay_id) == "active"

    page = me.get("/pay/methods").text
    assert "Used by autopay" in page
    r = me.post(f"/pay/methods/bank/{token}/remove", data={"csrf": csrf(page)})
    assert "autopay has ended too" in r.text
    assert q(world, "SELECT status FROM payments.autopay WHERE id = :i", i=autopay_id) == "ended"


def test_office_runs_the_day_and_ends_at_request(world):
    login, h = world["logins"][5]
    me = signed_in(world, login)
    token = add_and_confirm(me)
    page = me.get("/pay/autopay").text
    r = me.post(
        "/pay/autopay/review",
        data={"csrf": csrf(page), "method": token, "rule": "balance", "limit": "5000", "day": "1"},
    )
    sha = re.search(r'name="sha" value="([0-9a-f]{64})"', r.text).group(1)
    me.post(
        "/pay/autopay",
        data={
            "csrf": csrf(r.text),
            "method": token,
            "rule": "balance",
            "limit": "5000.00",
            "day": "1",
            "sha": sha,
            "agree": "yes",
            "signed_name": f"{h.given_name} {h.family_name}",
        },
    )
    team = signed_in(world)
    page = team.get("/team/autopay").text
    assert 'href="/team/autopay"' in page  # the rail entry
    r = team.post("/team/autopay/run", data={"csrf": csrf(page)})
    assert "autopay draws are made" in r.text
    autopay_id = q(
        world,
        "SELECT id FROM payments.autopay WHERE party_id = :p AND status = 'active'",
        p=h.party_id,
    )
    r2 = team.post(f"/team/autopay/{autopay_id}/end", data={"csrf": csrf(r.text), "reason": ""})
    assert "Please say how" in r2.text
    r3 = team.post(
        f"/team/autopay/{autopay_id}/end", data={"csrf": csrf(r2.text), "reason": "Phone call"}
    )
    assert (
        "Autopay ended at the household's request" in r3.text
        or "household&#39;s request" in r3.text
    )
    assert q(world, "SELECT end_reason FROM payments.autopay WHERE id = :i", i=autopay_id).endswith(
        "Phone call"
    )
