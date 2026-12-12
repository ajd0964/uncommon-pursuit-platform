"""Collectibility, write-offs and deposits due on the household page (decision 0084).
Synthetic communities only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import ensure_account, use_books
from upp.web.app import create_app
from upp.web.demo import CONTROLLER, PASSWORD, build

DB = "upp_test_collectibility"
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


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def _owing(world):
    return q(
        world,
        "SELECT a.id FROM agreement.agreement a JOIN ledger.journal_line j ON j.agreement_id = "
        "a.id AND j.account_type = 'RECEIVABLE' WHERE a.type IN ('lot_lease', "
        "'residential_lease') GROUP BY a.id "
        "HAVING sum(j.signed_amount) > 100 ORDER BY a.id LIMIT 1",
    )


def test_a_deposit_due_is_received_into_trust_from_the_household(world):
    a = _owing(world)
    prop = q(world, "SELECT issuing_entity_id FROM agreement.agreement WHERE id = :a", a=a)
    with world["plain"].begin() as c:
        c.execute(
            text(
                "INSERT INTO agreement.charge_schedule (agreement_id, code, description, amount, "
                "frequency, ledger_account, effective) VALUES (:a, 'security_deposit', "
                "'Security deposit', 100.00, 'one_time', 'Security deposits held', "
                "daterange('2026-01-01', NULL))"
            ),
            {"a": a},
        )
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, prop)
        trust = ensure_account(s, books, "Trust bank")
        s.connection().execute(
            text(
                "INSERT INTO ledger.bank_account (entity_id, ledger_account_id, name, "
                "institution, account_last4, is_trust, purpose, opened_on) VALUES (:e, :l, "
                "'Trust', 'Demonstration Bank', '0001', true, 'security_deposits', '2026-01-01')"
            ),
            {"e": prop, "l": trust.id},
        )
    c = client(world)
    url = f"/team/residents/{a}"
    page = c.get(url).text
    assert "Deposit due" in page and "Receive the security deposit" in page
    held_before = q(
        world, "SELECT coalesce(sum(amount), 0) FROM ledger.deposit WHERE agreement_id = :a", a=a
    )
    r = c.post(
        url + "/deposit",
        data={"csrf": csrf(c, url), "amount": "100.00"},
        follow_redirects=False,
    )
    assert "done=deposit_received" in r.headers["location"]
    held = q(
        world, "SELECT coalesce(sum(amount), 0) FROM ledger.deposit WHERE agreement_id = :a", a=a
    )
    assert held - held_before == 100
    assert "Receive the security deposit" not in c.get(url).text


def test_collectibility_and_write_off_are_the_controllers(world):
    a = _owing(world)
    url = f"/team/residents/{a}"
    pm = client(world)
    assert "Assess collectibility" not in pm.get(url).text
    r = pm.post(
        url + "/collectibility",
        data={"csrf": csrf(pm, url), "probable": "no", "why": "No payment in four months"},
        follow_redirects=False,
    )
    assert r.status_code == 403

    ctl = client(world, CONTROLLER)
    page = ctl.get(url).text
    assert "Assess collectibility" in page and "Write off the open charges" not in page
    r = ctl.post(
        url + "/collectibility",
        data={"csrf": csrf(ctl, url), "probable": "no", "why": "No payment in four months"},
        follow_redirects=False,
    )
    assert "done=collect_not_probable" in r.headers["location"]
    page = ctl.get(url).text
    assert "Not probable" in page and "Write off the open charges" in page
    r = ctl.post(
        url + "/write-off",
        data={"csrf": csrf(ctl, url), "why": ""},
        follow_redirects=False,
    )
    assert "problem=writeoff_why" in r.headers["location"]
    r = ctl.post(
        url + "/write-off",
        data={"csrf": csrf(ctl, url), "why": "Judgment returned uncollectible"},
        follow_redirects=False,
    )
    assert "done=written_off" in r.headers["location"]
    assert (
        q(
            world,
            "SELECT coalesce(sum(open_amount), 0) FROM ledger.open_charge WHERE agreement_id = :a",
            a=a,
        )
        == 0
    )
    assert (
        q(
            world,
            "SELECT count(*) FROM ledger.write_off w JOIN ledger.charge c "
            "ON c.id = w.charge_id WHERE c.agreement_id = :a",
            a=a,
        )
        > 0
    )
