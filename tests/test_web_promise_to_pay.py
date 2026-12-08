"""Review pass PR B (decision 0026): Promise to Pay recorded on the household, read as kept,
broken, replaced or withdrawn from the ledger, and shown on the open balance with filters
and in its CSV. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.agreement.promise import status_of
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_promise"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, **demo}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def local_today(world) -> date:
    tz = q(world, "SELECT time_zone FROM inventory.property_profile LIMIT 1")
    return datetime.now(ZoneInfo(tz)).date()


def row(**kw):
    base = dict(withdrawn_at=None, paid_toward=Decimal(0), amount=Decimal(100), replaced=False)
    return base | kw


def test_status_is_read_in_order():
    today = date(2026, 12, 8)
    assert status_of(row(promised_on=today), today) == "due"
    assert status_of(row(promised_on=today + timedelta(days=1)), today) == "open"
    assert status_of(row(promised_on=today - timedelta(days=1)), today) == "broken"
    assert (
        status_of(row(promised_on=today - timedelta(days=1), paid_toward=Decimal(100)), today)
        == "kept"
    )
    assert status_of(row(promised_on=today, replaced=True), today) == "replaced"
    assert status_of(row(promised_on=today, withdrawn_at=1), today) == "withdrawn"


def test_demo_promises_show_on_open_balance_with_filters(world):
    c = client(world)
    page = c.get("/team/balances").text
    assert "<th>Promise</th>" in page
    assert ">Broken<" in page and 'class="pill attn"' in page
    broken = c.get("/team/balances?show=broken").text
    assert broken.count('href="/team/residents/') >= 1 and ">Broken<" in broken
    assert "Promises broken" in page
    csv = c.get("/team/balances.csv").text
    assert "Received toward promise" in csv.splitlines()[0] and ",Broken," in csv


def test_a_promise_is_recorded_kept_by_payment_and_replaced(world):
    c = client(world)
    a = q(
        world,
        "SELECT a.id FROM agreement.agreement a JOIN ledger.journal_line j ON j.agreement_id = "
        "a.id AND j.account_type = 'RECEIVABLE' WHERE NOT EXISTS (SELECT 1 FROM "
        "agreement.promise_to_pay p WHERE p.agreement_id = a.id) AND NOT EXISTS (SELECT 1 FROM "
        "agreement.legal_matter m WHERE m.agreement_id = a.id) GROUP BY a.id "
        "HAVING sum(j.signed_amount) > 100 ORDER BY a.id LIMIT 1",
    )
    url = f"/team/residents/{a}"
    today = local_today(world)
    t = csrf(c, url)

    def post(path, **data):
        return c.post(url + path, data={"csrf": t, **data}, follow_redirects=False)

    late = str(today + timedelta(days=46))
    assert (
        post("/promise", amount="100", promised_on=late, channel="phone")
        .headers["location"]
        .endswith("done=promise_window")
    )
    assert (
        post("/promise", amount="", promised_on=str(today), channel="phone")
        .headers["location"]
        .endswith("done=promise_incomplete")
    )
    r = post(
        "/promise",
        amount="100.00",
        promised_on=str(today + timedelta(days=3)),
        channel="phone",
        their_words="Friday, after work.",
    )
    assert r.headers["location"].endswith("done=promise_recorded")
    page = c.get(url).text
    assert "Promised $100.00 by" in page and "Friday, after work." in page
    # A payment today counts toward it: kept.
    r = post("/payment", amount="100.00", method="money_order", reference="1001")
    assert r.status_code == 303
    page = c.get(url).text
    assert "Promise kept" in page and "$100.00 received toward it" in page
    # A newer promise; the kept one stays kept and moves to earlier promises.
    post("/promise", amount="50", promised_on=str(today), channel="in_person")
    page = c.get(url).text
    assert "Promised $50.00 by" in page and "Earlier promises (1)" in page
    pid = q(
        world,
        "SELECT id FROM agreement.promise_to_pay WHERE agreement_id = :a AND amount = 50",
        a=a,
    )
    assert (
        post(f"/promise/{pid}/withdraw", why="")
        .headers["location"]
        .endswith("done=promise_withdraw_why")
    )
    assert (
        post(f"/promise/{pid}/withdraw", why="Paid by a relative instead")
        .headers["location"]
        .endswith("done=promise_withdrawn")
    )
    page = c.get(url).text
    assert "Promise kept" in page  # the kept promise speaks again


def test_promises_cannot_be_edited_or_deleted(world):
    p = q(world, "SELECT id FROM agreement.promise_to_pay LIMIT 1")
    for sql in (
        "UPDATE agreement.promise_to_pay SET amount = 1 WHERE id = :p",
        "DELETE FROM agreement.promise_to_pay WHERE id = :p",
    ):
        with world["plain"].connect() as c, pytest.raises(DBAPIError):
            c.execute(text(sql), {"p": p})
