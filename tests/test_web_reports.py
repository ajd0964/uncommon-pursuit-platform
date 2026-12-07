"""Reports (decision 0020): the library runs each report on the caller's scope, the export
is exactly the screen's rows filed under the shortcode (or "Portfolio"), the operating
statement's revenue is the journal's, the trial balance balances, the aging adds up to what
households owe, and a report outside the library is a 404. Synthetic communities only."""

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
from upp.web.demo import ASSET_MANAGER, PASSWORD, build, build_companions

DB = "upp_test_reports"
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


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def rows_of(r) -> list[list[str]]:
    return list(csv.reader(io.StringIO(r.text)))


def ids(world, *codes):
    return [q(world, "SELECT id FROM entity.entity WHERE shortcode = :c", c=c) for c in codes]


def test_the_library_lists_every_report_and_each_one_runs(world):
    team = client(world, TEAM)
    page = team.get("/team/reports").text
    for key in ("operating-statement", "trial-balance", "aging", "rent-roll", "response-clock"):
        assert f"/team/reports?r={key}" in page
        assert team.get(f"/team/reports?r={key}").status_code == 200
        assert team.get(f"/team/reports/{key}.csv").status_code == 200
    assert team.get("/team/reports?r=budget-comparison").status_code == 404
    assert team.get("/team/reports/budget-comparison.csv").status_code == 404


def test_the_export_is_filed_under_the_shortcode_and_is_the_screens_rows(world):
    team = client(world, TEAM)
    r = team.get("/team/reports/rent-roll.csv")
    assert re.search(
        r'filename="KBX_RentRoll_\d{4}-\d{2}-\d{2}_v01\.csv"', r.headers["content-disposition"]
    )
    page = team.get("/team/reports?r=rent-roll").text
    body = page.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert body.count("<tr") == len(rows_of(r)) - 1  # the header row
    households = q(
        world,
        "SELECT count(*) FROM agreement.agreement a WHERE a.property_id = :p "
        "AND a.type = 'lot_lease' AND a.status NOT IN ('ended', 'cancelled') "
        "AND EXISTS (SELECT 1 FROM agreement.agreement_space s WHERE s.agreement_id = a.id)",
        p=ids(world, "KBX")[0],
    )
    assert f"Total · {households} households" in page


def test_operating_statement_revenue_is_the_journals(world):
    r = client(world, TEAM).get("/team/reports/operating-statement.csv")
    rows = rows_of(r)
    total = next(x for x in rows if x[0] == "Total revenue")
    t12 = Decimal(total[-2])
    accounts = [x for x in rows[1 : rows.index(total)] if x[-2]]
    assert sum(Decimal(x[-2]) for x in accounts) == t12
    assert sum(Decimal(v) for v in total[1:13]) == t12
    journal = q(
        world,
        "SELECT -coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :p "
        "AND account_type::text IN ('OPERATING_REVENUE', 'NON_OPERATING_REVENUE') "
        "AND transaction_date >= date_trunc('month', (SELECT max(transaction_date) FROM "
        "ledger.journal_line WHERE entity_id = :p)) - interval '11 months'",
        p=ids(world, "KBX")[0],
    )
    assert t12 == journal


def test_the_trial_balance_balances(world):
    rows = rows_of(client(world, TEAM).get("/team/reports/trial-balance.csv"))
    total = rows[-1]
    debit = sum(Decimal(x[2]) for x in rows[1:-1] if x[2])
    credit = sum(Decimal(x[3]) for x in rows[1:-1] if x[3])
    assert debit == credit == Decimal(total[2]) == Decimal(total[3])


def test_the_aging_adds_up_to_what_households_owe(world):
    rows = rows_of(client(world, TEAM).get("/team/reports/aging.csv"))
    head, body, total = rows[0], rows[1:-1], rows[-1]
    bal = head.index("Balance")
    first = head.index("Not yet due")
    for x in body:
        assert sum(Decimal(v or 0) for v in x[first:bal]) == Decimal(x[bal])
    owed = q(
        world,
        "SELECT coalesce(sum(b), 0) FROM (SELECT sum(signed_amount) AS b FROM "
        "ledger.journal_line WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL "
        "AND property_id = :p GROUP BY agreement_id) x WHERE b > 0",
        p=ids(world, "KBX")[0],
    )
    assert Decimal(total[bal]) == owed == sum(Decimal(x[bal]) for x in body)


def test_portfolio_scope_runs_across_assets_and_one_asset_narrows_it(world):
    am = client(world, ASSET_MANAGER)
    am.get("/team/scope/portfolio")
    r = am.get("/team/reports/aging.csv")
    assert 'filename="PortfolioAgingByHousehold_' in r.headers["content-disposition"]
    assets = {x[2] for x in rows_of(r)[1:-1]}
    assert assets <= {"KBX", "CHX", "WBX"} and len(assets) > 1
    tb = rows_of(am.get("/team/reports/trial-balance.csv"))
    codes = [x[0] for x in tb[1:-1]]
    assert len(codes) == len(set(codes)), "accounts combine across assets by code"
    wbx = ids(world, "WBX")[0]
    am.get(f"/team/scope/{wbx}")
    r = am.get("/team/reports/aging.csv")
    assert 'filename="WBX_AgingByHousehold_' in r.headers["content-disposition"]
    assert "Asset" not in rows_of(r)[0]
