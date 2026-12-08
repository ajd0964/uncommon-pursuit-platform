"""Card payments in the console (decision 0033): the resident pays by card, the office sees
it waiting to settle, imports the acquirer's deposit, sees exceptions first, and refunds.
Simulated processor; synthetic community; no money moves."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_webcards"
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


@pytest.fixture(scope="module")
def paid(world):
    """Bill the month, then have each owing demo resident pay by card from the portal."""
    team = signed_in(world)
    bill = team.get("/team/billing").text
    month = re.search(r'name="month" value="([0-9-]+)"', bill).group(1)
    team.post("/team/billing/run", data={"csrf": csrf(bill), "month": month})
    refs = []
    for login, _home in world["logins"]:
        me = signed_in(world, login)
        pay = me.get("/pay").text
        if "all paid up" in pay:
            continue
        amount = re.search(r'name="amount" value="([0-9.]+)"', pay).group(1)
        r = me.post(
            "/pay",
            data={
                "csrf": csrf(pay),
                "amount": amount,
                "method": "card",
                "card": "new",
                "card_number": "4242 4242 4242 4242",
                "exp": "12/30",
                "cvc": "123",
            },
        )
        assert "Thank you" in r.text
        refs.append(
            (
                q(
                    world,
                    "SELECT processor_ref FROM payments.intent ORDER BY created_at DESC LIMIT 1",
                ),
                amount,
            )
        )
        if len(refs) == 2:
            break
    assert len(refs) == 2, "the demo needs two owing households"
    return refs


def test_resident_card_payment_waits_to_settle(world, paid):
    team = signed_in(world)
    page = team.get("/team/card-payments").text
    assert '<h1 class="serif">Card Payments</h1>' in page
    assert "Waiting to settle" in page and "2 card payments taken" in page
    assert "Visa ending 4242" in page
    assert 'href="/team/card-payments"' in page  # rail link
    assert "No money moves." in page


def test_import_matches_and_flags_exceptions(world, paid):
    team = signed_in(world)
    page = team.get("/team/card-payments").text
    (r1, a1), (r2, a2) = paid
    rows = (
        "batch_ref,deposit_on,processor_ref,kind,amount,fee\n"
        f"B-2001,2026-12-10,{r1},sale,{a1},2.90\n"
        f"B-2001,2026-12-10,{r2},sale,{a2},2.90\n"
        "B-2001,2026-12-10,sim_stranger,sale,15.00,0.45\n"
    )
    r = team.post("/team/card-payments/settlements", data={"csrf": csrf(page), "rows": rows})
    assert r.status_code == 200 and "/team/card-payments/settlements/" in str(r.url)
    assert "Some lines did not match" in r.text
    assert r.text.index("No card payment has this reference") < r.text.index("Matched")
    assert "Deposit B-2001" in r.text
    # The same deposit again is refused with the reason, and nothing posts twice.
    page = team.get("/team/card-payments").text
    again = team.post("/team/card-payments/settlements", data={"csrf": csrf(page), "rows": rows})
    assert "Deposit B-2001 was imported already." in again.text
    assert q(world, "SELECT count(*) FROM payments.settlement WHERE batch_ref = 'B-2001'") == 1


def test_file_upload_is_read(world, paid):
    team = signed_in(world)
    page = team.get("/team/card-payments").text
    body = (
        "batch_ref,deposit_on,processor_ref,kind,amount,fee\n"
        "B-2002,2026-12-11,sim_x,sale,9.00,0.30\n"
    )
    r = team.post(
        "/team/card-payments/settlements",
        data={"csrf": csrf(page)},
        files={"file": ("settlement_B-2002.csv", body.encode(), "text/csv")},
    )
    assert "Deposit B-2002" in r.text and "settlement_B-2002.csv" in r.text


def test_refund_from_the_console(world, paid):
    team = signed_in(world)
    page = team.get("/team/card-payments").text
    intent = re.search(r'action="/team/card-payments/([0-9a-f-]+)/refund"', page).group(1)
    r = team.post(f"/team/card-payments/{intent}/refund", data={"csrf": csrf(page), "reason": ""})
    assert "Refund recorded" in r.text
    assert q(world, "SELECT status FROM payments.intent WHERE id = :i", i=intent) == "refunded"
    again = team.post(
        f"/team/card-payments/{intent}/refund", data={"csrf": csrf(page), "reason": ""}
    )
    assert "Only a card payment that was taken" in again.text
