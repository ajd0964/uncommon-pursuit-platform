"""The general ledger and the household record (decision 0018): the accounts list balances,
an account's lines run from its opening to its closing, the resident receivable ties to the
households, a journal entry balances and sits on a verified chain, exports are filed under
the asset's shortcode, and nothing outside the caller's assets can be opened.
Synthetic communities only."""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build, build_companions

DB = "upp_test_ledger"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    build_companions(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, **demo}
    plain.dispose()
    ledger.dispose()


def client(world, login: str) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    r = c.post("/sign-in", data={"login": login, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def money(value) -> str:
    v = Decimal(value)
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def kbx(world):
    return q(world, "SELECT id FROM entity.entity WHERE shortcode = 'KBX'")


def receivable(world) -> int:
    return q(
        world,
        "SELECT account_id FROM ledger.journal_line WHERE entity_id = :p "
        "AND account_type = 'RECEIVABLE' LIMIT 1",
        p=kbx(world),
    )


def test_the_accounts_list_is_in_balance(world):
    body = text_of(client(world, TEAM).get("/team/ledger?month=2026-11").text)
    assert "In balance" in body and "Debits equal credits for the period" in body
    debits = q(
        world,
        "SELECT sum(signed_amount) FROM ledger.journal_line WHERE entity_id = :p "
        "AND signed_amount > 0 AND transaction_date >= '2026-11-01' "
        "AND transaction_date < '2026-12-01'",
        p=kbx(world),
    )
    assert money(debits) in body


def test_an_account_runs_from_opening_to_closing_and_the_receivable_ties(world):
    acc = receivable(world)
    html = client(world, TEAM).get(f"/team/ledger/{acc}?month=2026-11").text
    body = text_of(html)
    closing = q(
        world,
        "SELECT sum(signed_amount) FROM ledger.journal_line WHERE entity_id = :p "
        "AND account_id = :a AND transaction_date < '2026-12-01'",
        p=kbx(world),
        a=acc,
    )
    balances = re.findall(r'<td class="r">(-?\$[\d,]+\.\d\d)</td></tr>', html)
    assert balances[-1] == money(closing)  # the totals row closes on the ledger's figure
    assert "Subledger difference $0.00" in body and "tied" in body
    assert "Hash chain Verified" in body


def test_the_account_export_is_filed_under_the_shortcode_and_runs_to_closing(world):
    acc = receivable(world)
    r = client(world, TEAM).get(f"/team/ledger/{acc}.csv?month=2026-11")
    assert re.search(
        r'filename="KBX_GeneralLedger\d+Nov2026_\d{4}-\d{2}-\d{2}_v01\.csv"',
        r.headers["content-disposition"],
    )
    rows = list(csv.reader(io.StringIO(r.text)))[1:]
    opening = Decimal(rows[0][8])
    net = sum(Decimal(x[6] or 0) - Decimal(x[7] or 0) for x in rows[1:])
    assert opening + net == Decimal(rows[-1][8])


def test_a_journal_entry_balances_and_sits_on_the_chain(world):
    t = q(
        world,
        "SELECT transaction_id FROM ledger.journal_line WHERE entity_id = :p "
        "AND account_type = 'RECEIVABLE' LIMIT 1",
        p=kbx(world),
    )
    body = text_of(client(world, TEAM).get(f"/team/ledger/entry/{t}").text)
    assert "Balanced" in body and "Chain verified" in body and "Linked" in body
    assert "Not linked" not in body


def test_nothing_outside_the_callers_assets_opens(world):
    team = client(world, TEAM)
    chx = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'CHX'")
    other_acc = q(
        world,
        "SELECT account_id FROM ledger.journal_line WHERE entity_id = :p LIMIT 1",
        p=chx,
    )
    other_t = q(
        world,
        "SELECT transaction_id FROM ledger.journal_line WHERE entity_id = :p LIMIT 1",
        p=chx,
    )
    assert team.get(f"/team/ledger/entry/{other_t}").status_code == 404
    if other_acc not in {
        q(
            world,
            "SELECT account_id FROM ledger.journal_line WHERE entity_id = :p LIMIT 1",
            p=kbx(world),
        )
    }:
        assert team.get(f"/team/ledger/{other_acc}").status_code == 404
    assert "Cedar Hollow" not in team.get("/team/ledger").text


def test_the_household_record_shows_its_ledger_balance_and_age(world):
    a = q(
        world,
        "SELECT agreement_id FROM ledger.journal_line WHERE account_type = 'RECEIVABLE' "
        "AND entity_id = :p AND agreement_id NOT IN (SELECT agreement_id FROM amenity.booking) "
        "GROUP BY agreement_id HAVING sum(signed_amount) > 0 LIMIT 1",
        p=kbx(world),
    )
    owed = q(
        world,
        "SELECT sum(signed_amount) FROM ledger.journal_line WHERE agreement_id = :a "
        "AND account_type = 'RECEIVABLE'",
        a=a,
    )
    html = client(world, TEAM).get(f"/team/residents/{a}").text
    body = text_of(html)
    assert f"Owes {money(owed)}" in body
    assert "Carried in at conversion" in body
    assert 'href="/team/ledger/entry/' in html
    statement = text_of(client(world, TEAM).get(f"/team/residents/{a}/statement").text)
    assert "Balance carried over" in statement and money(owed) in statement
