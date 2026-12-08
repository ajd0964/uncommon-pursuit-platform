"""Review pass PR K (decision 0031): bank transfer, credit card and debit card preferred;
money orders and cashier's checks accepted; no cash or personal checks. Synthetic
communities only."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.receivables.methods import ALSO_ACCEPTED, METHODS, PREFERRED, words
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_paymethods"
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


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def owing(world):
    return q(
        world,
        "SELECT a.id FROM agreement.agreement a JOIN ledger.journal_line j ON j.agreement_id = "
        "a.id AND j.account_type = 'RECEIVABLE' WHERE NOT EXISTS (SELECT 1 FROM "
        "agreement.promise_to_pay p WHERE p.agreement_id = a.id) GROUP BY a.id "
        "HAVING sum(j.signed_amount) > 50 ORDER BY a.id LIMIT 1",
    )


def test_policy_order_and_words():
    assert [k for k, _ in PREFERRED] == ["ach", "card", "debit_card"]
    assert [k for k, _ in ALSO_ACCEPTED] == ["money_order", "cashiers_check"]
    assert "cash" not in dict(METHODS) and "check" not in dict(METHODS)
    assert words("check") == "Personal check" and words("card") == "Credit card"


def test_office_offers_preferred_first_and_refuses_cash_and_checks(world):
    c = client(world)
    a = owing(world)
    url = f"/team/residents/{a}"
    page = c.get(url).text
    form = page[page.index('name="method"') :]
    form = form[: form.index("</select>")]
    order = re.findall(r'<option value="([a-z_]+)"', form)
    assert order == ["ach", "card", "debit_card", "money_order", "cashiers_check"]
    assert "No cash or personal checks." in page
    t = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    for refused in ("cash", "check"):
        r = c.post(
            url + "/payment",
            data={"csrf": t, "amount": "10.00", "method": refused},
            follow_redirects=False,
        )
        assert r.headers["location"].endswith("problem=amount")
    r = c.post(
        url + "/payment",
        data={"csrf": t, "amount": "10.00", "method": "debit_card", "reference": "4242"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert (
        q(
            world,
            "SELECT method FROM ledger.payment WHERE agreement_id = :a ORDER BY created_at DESC "
            "LIMIT 1",
            a=a,
        )
        == "debit_card"
    )
    assert "Debit card" in c.get(url).text


def test_promise_says_how_they_plan_to_pay(world):
    c = client(world)
    a = owing(world)
    url = f"/team/residents/{a}"
    tz = q(world, "SELECT time_zone FROM inventory.property_profile LIMIT 1")
    today = datetime.now(ZoneInfo(tz)).date()
    page = c.get(url).text
    form = page[page.index(f'action="/team/residents/{a}/promise"') :]
    form = form[: form.index("</form>")]
    assert 'name="pay_by"' in form
    t = re.search(r'name="csrf" value="([^"]+)"', page).group(1)

    def promise(pay_by):
        return c.post(
            url + "/promise",
            data={
                "csrf": t,
                "amount": "40",
                "promised_on": str(today + timedelta(days=2)),
                "channel": "phone",
                "pay_by": pay_by,
            },
            follow_redirects=False,
        )

    assert promise("cash").headers["location"].endswith("done=promise_incomplete")
    assert promise("card").headers["location"].endswith("done=promise_recorded")
    assert "paying by credit card" in c.get(url).text


def test_the_books_refuse_a_new_cash_or_personal_check_payment(world):
    with world["plain"].connect() as c, pytest.raises(DBAPIError, match="not accepted"):
        c.execute(
            text(
                "INSERT INTO ledger.payment (property_id, party_id, agreement_id, "
                "bank_account_id, amount, method, received_on, transaction_id) "
                "SELECT property_id, party_id, agreement_id, bank_account_id, 1, 'cash', "
                "received_on, -1 FROM ledger.payment LIMIT 1"
            )
        )


def test_resident_chooses_bank_transfer_or_card(world):
    team = client(world)
    bill = team.get("/team/billing").text
    month = re.search(r'name="month" value="([0-9-]+)"', bill).group(1)
    t = re.search(r'name="csrf" value="([^"]+)"', bill).group(1)
    team.post("/team/billing/run", data={"csrf": t, "month": month})
    for login, _home in world["logins"]:
        me = TestClient(world["app"], base_url="https://testserver")
        assert me.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
        pay = me.get("/pay").text
        if "all paid up" not in pay:
            break
    else:
        raise AssertionError("no demo household owes anything")
    assert re.findall(r'name="method" value="([a-z_]+)"', pay) == ["ach", "card", "debit_card"]
    assert "We don't take cash or personal checks." in pay
    amount = re.search(r'name="amount" value="([0-9.]+)"', pay).group(1)
    t = re.search(r'name="csrf" value="([^"]+)"', pay).group(1)
    r = me.post(
        "/pay",
        data={
            "csrf": t,
            "amount": amount,
            "method": "card",
            "card": "new",
            "card_number": "4242 4242 4242 4242",
            "exp": "12/30",
            "cvc": "123",
        },
    )
    assert "Thank you" in r.text
    assert q(world, "SELECT method FROM ledger.payment ORDER BY created_at DESC LIMIT 1") == (
        "card"
    )
