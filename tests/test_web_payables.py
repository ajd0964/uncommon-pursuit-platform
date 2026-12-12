"""Accounts Payable in the console (decision 0050): an invoice taken through the seven stages
by two people (the property manager and the controller), the guards that keep each stage to
its own person, the vendor's terms and bank account, and the access catalog. Synthetic
community; simulated bank; no money moves."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.access.catalog import guard_for
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_webpayables"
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


def test_guards():
    assert guard_for("/team/payables", "GET") == ("acct.payables", "V")
    assert guard_for("/team/payables/requests/x/approve", "POST") == ("acct.vendor_payments", "AE")
    assert guard_for("/team/payables/vendors/x/bank", "POST") == ("acct.vendor_banking", "AE")


def test_demo_shows_every_stage(world):
    team = signed_in(world)
    page = team.get("/team/payables")
    assert page.status_code == 200
    for words in (
        "The Seven Stages",
        "Received",
        "Invoice Approved",
        "Payment Requested",
        "Paid Within Terms",
        "DE-5119",
        "Receive Invoice",
    ):
        assert words in page.text
    held = team.get("/team/payables?show=held").text
    assert "DP-2252" in held
    assert "Accounts Payable" in team.get("/team").text


def test_an_invoice_through_the_seven_stages_by_two_people(world):
    pm, ctl = signed_in(world), signed_in(world, CONTROLLER)
    vendor = q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        "WHERE p.organization_name = 'Demo Heating & Cooling'",
    )
    today = date.today()
    # 1. Receipt, by the property manager.
    page = pm.get("/team/payables").text
    r = pm.post(
        "/team/payables/invoices",
        data={
            "csrf": csrf(page),
            "vendor_id": str(vendor),
            "number": "HC-WEB-1",
            # Due today: its treasury pay date (decision 0067) is today or the bank day before.
            "bill_date": str(today - timedelta(days=30)),
            "received_on": str(today - timedelta(days=29)),
            "amount": "315.00",
            "memo": "Office thermostat",
        },
    )
    assert "Invoice received" in r.text
    bill_url = str(r.url).split("?")[0]
    bill = bill_url.rsplit("/", 1)[1]
    # 2. The same person cannot approve it.
    r = pm.post(bill_url + "/approve", data={"csrf": csrf(r.text)})
    assert "does not approve it" in r.text
    r = ctl.get(bill_url)
    assert "Within the General Manager's authority of $500.00" in r.text
    r = ctl.post(bill_url + "/approve", data={"csrf": csrf(r.text)})
    assert "Invoice approved" in r.text
    # 3. Entry: the lines must equal the invoice.
    r = ctl.post(
        bill_url + "/enter",
        data={"csrf": csrf(r.text), "account_1": "Contract services", "amount_1": "300.00"},
    )
    assert "must come to the invoice" in r.text
    r = ctl.post(
        bill_url + "/enter",
        data={"csrf": csrf(r.text), "account_1": "Contract services", "amount_1": "315.00"},
    )
    assert "posted to Vendor payables" in r.text
    # 4. Request for payment, by the property manager? No: the controller requests here and
    # the property manager has no right to approve payments.
    page = ctl.get(f"/team/payables/requests?pay_on={today}").text
    assert "HC-WEB-1" in page
    r = ctl.post("/team/payables/requests", data={"csrf": csrf(page), "pay_on": str(today)})
    assert "Payment requested" in r.text
    run_url = str(r.url).split("?")[0]
    # 5. The requester cannot approve; the property manager's role does not reach it.
    r = ctl.post(run_url + "/approve", data={"csrf": csrf(r.text)})
    assert "Someone other than the person who requested" in r.text
    assert pm.post(run_url + "/approve", data={"csrf": csrf(r.text)}).status_code == 403
    q_run = run_url.rsplit("/", 1)[1]
    with world["ledger"].begin() as c:
        # A second approver: make the property manager a controller for this step.
        c.execute(
            text(
                "INSERT INTO access.assignment (party_id, role_id, entity_id, valid) "
                "SELECT p.party_id, r.id, :e, tstzrange(now() - interval '1 day', NULL) "
                "FROM identity.user_account p, access.role r WHERE p.login = :l "
                "AND r.key = 'controller'"
            ),
            {"e": world["property"], "l": TEAM},
        )
    pm = signed_in(world)
    page = pm.get(run_url).text
    r = pm.post(run_url + "/approve", data={"csrf": csrf(page)})
    assert "Payment approved" in r.text
    # 6. Issued: the Nacha file can be downloaded and proven.
    r = ctl.post(run_url + "/issue", data={"csrf": csrf(ctl.get(run_url).text)})
    assert "Payment issued" in r.text
    f = ctl.get(run_url + "/file")
    assert f.status_code == 200 and f.text.startswith("101 011000015")
    assert "attachment" in f.headers["content-disposition"]
    # 7. Marked paid.
    r = ctl.post(run_url + "/paid", data={"csrf": csrf(r.text), "on": str(today)})
    assert "Marked paid" in r.text
    assert q(world, "SELECT status::text FROM payables.bill WHERE id = :b", b=bill) == "paid"
    assert q(world, "SELECT status::text FROM payables.run WHERE id = :r", r=q_run) == "paid"
    stands = ctl.get(bill_url).text
    assert "cleared" in stands and "Payment of $" in stands


def test_vendor_bank_account_is_shown_by_last_four_and_verified_by_another(world):
    pm, ctl = signed_in(world), signed_in(world, CONTROLLER)
    vendor = q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        "WHERE p.organization_name = 'Demo Appliance Service'",
    )
    url = f"/team/payables/vendors/{vendor}"
    page = ctl.get(url).text
    assert "No bank on file" in page
    r = ctl.post(
        url + "/bank",
        data={
            "csrf": csrf(page),
            "routing": "021000021",
            "account": "5550001234",
            "account_type": "checking",
            "holder_name": "Demo Appliance Service",
            "source": "vendor_form",
        },
    )
    assert "Bank account on file" in r.text and "ending 1234" in r.text
    assert "5550001234" not in r.text
    r = ctl.post(url + "/bank/verify", data={"csrf": csrf(r.text), "note": "Spoke to Sam"})
    assert "Someone other than the person who entered" in r.text
    page = pm.get(url).text
    r = pm.post(url + "/bank/verify", data={"csrf": csrf(page), "note": "Spoke to Sam"})
    assert "Verified" in r.text and "waiting period" in r.text


def test_settings_page_says_it_is_simulated(world):
    ctl = signed_in(world, CONTROLLER)
    page = ctl.get("/team/payables/settings").text
    assert "Simulated" in page and "D16 §03" in page


def test_treasury_settings_terms_and_the_payment_calendar(world):
    ctl = signed_in(world, CONTROLLER)
    page = ctl.get("/team/payables/settings").text
    assert "Cash earns" in page and "none connected" in page
    form = {
        "csrf": csrf(page),
        "rail": "ach",
        "funding_account_id": re.search(
            r'name="funding_account_id"><option value="([^"]+)"', page
        ).group(1),
        "odfi_routing": "011000015",
        "odfi_name": "Demonstration Bank",
        "company_id": "9000000001",
        "company_name": "KINGSBROOK EST",
        "cash_yield_pct": "4.25",
        "card_reward_pct": "1.5",
    }
    r = ctl.post("/team/payables/settings", data=form)
    assert "Payment settings saved" in r.text and 'value="4.25"' in r.text
    vendor = q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
        "WHERE p.organization_name = 'Demo Plumbing Co.'",
    )
    url = f"/team/payables/vendors/{vendor}"
    page = ctl.get(url).text
    r = ctl.post(
        url + "/terms",
        data={
            "csrf": csrf(page),
            "net_days": "30",
            "network_enrolled": "no",
            "discount_pct": "2",
            "discount_days": "45",
        },
    )
    assert "problem=terms" in str(r.url)
    r = ctl.post(
        url + "/terms",
        data={
            "csrf": csrf(page),
            "net_days": "30",
            "network_enrolled": "no",
            "discount_pct": "1.5",
            "discount_days": "10",
            "accepts_card": "yes",
            "card_surcharge_pct": "2.9",
        },
    )
    assert "Terms saved" in r.text
    assert (
        q(world, "SELECT discount_days FROM payables.vendor_terms WHERE vendor_id = :v", v=vendor)
        == 10
    )
    page = ctl.get("/team/payables/requests").text
    assert "Payment Calendar" in page and "Cash needed" in page
    assert "No card program is connected" in page
    home = ctl.get("/team/payables").text
    assert "Vendor Late Charges And Interest" in home and "Early-Pay Discounts Taken" in home


def test_a_mistyped_date_is_refused_on_the_page_not_a_server_error(world):
    """team_payables defined `_day` twice; the second raised outside any handler (W2)."""
    pm = signed_in(world)
    page = pm.get("/team/payables").text
    r = pm.post(
        "/team/payables/invoices",
        data={"csrf": csrf(page), "vendor_id": "x", "bill_date": "12/01/2026", "amount": "5"},
    )
    assert r.status_code == 200
    assert pm.get("/team/payables/requests?pay_on=soon").status_code == 200
