"""The portfolio level (decision 0016): an asset manager sees every asset they can reach side
by side, every total is the sum of its rows and agrees with the ledger, the scope selector
narrows the asset screens to one asset, search spans the portfolio, and row-level security
still decides what any of it shows. Synthetic communities only."""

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

DB = "upp_test_portfolio"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    companions = build_companions(plain, ledger)
    app = create_app(plain, ledger)
    yield {"app": app, "plain": plain, "companions": companions, **demo}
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


def test_the_asset_manager_sees_every_asset_and_totals_that_add_up(world):
    am = client(world, ASSET_MANAGER)
    page = am.get("/team/portfolio")
    assert page.status_code == 200
    body = text_of(page.text)
    for name in ("Kingsbrook Estates", "Cedar Hollow", "Willow Bend"):
        assert name in body
    assert "Portfolio · 3 properties" in body
    units = q(
        world,
        "SELECT count(*) FROM inventory.space s JOIN entity.entity e ON e.id = s.property_id "
        "WHERE e.shortcode IN ('KBX', 'CHX', 'WBX') AND s.space_type = 'lot' "
        "AND s.retired_at IS NULL",
    )
    assert units == 233 + 186 + 148
    assert f"{units:,} units" in body
    receivable = q(
        world,
        "SELECT sum(j.signed_amount) FROM ledger.journal_line j JOIN entity.entity e "
        "ON e.id = j.entity_id WHERE e.shortcode IN ('KBX', 'CHX', 'WBX') "
        "AND j.account_type = 'RECEIVABLE'",
    )
    assert money(receivable) in body  # the receivables trend is the ledger's own figure
    owed = q(
        world,
        "SELECT sum(b) FROM (SELECT sum(j.signed_amount) AS b FROM ledger.journal_line j "
        "JOIN entity.entity e ON e.id = j.entity_id WHERE e.shortcode IN ('KBX', 'CHX', 'WBX') "
        "AND j.account_type = 'RECEIVABLE' AND j.agreement_id IS NOT NULL "
        "GROUP BY j.agreement_id HAVING sum(j.signed_amount) > 0) x",
    )
    assert money(owed) in body  # open balance: what households owe, as on its own screen


def test_the_portfolio_open_balance_matches_the_open_balance_screen(world):
    am = client(world, ASSET_MANAGER)
    kbx = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'KBX'")
    am.get(f"/team/scope/{kbx}")
    screen = text_of(am.get("/team/balances").text)
    rows = list(csv.DictReader(io.StringIO(am.get("/team/portfolio.csv").text)))
    kb = next(r for r in rows if r["Code"] == "KBX")
    assert money(kb["Open balance"]) in screen


def test_the_export_is_the_table_and_its_total_is_the_sum_of_its_rows(world):
    am = client(world, ASSET_MANAGER)
    r = am.get("/team/portfolio.csv")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assets, total = rows[:-1], rows[-1]
    assert len(assets) == 3 and total["Asset"] == "Portfolio total"
    for col in ("Units", "Occupied", "Households owing", "Service open"):
        assert int(total[col]) == sum(int(a[col]) for a in assets)
    for col in ("Monthly charges", "Open balance", "Receivables net", "Deposits held"):
        assert Decimal(total[col]) == sum(Decimal(a[col]) for a in assets)


def test_a_rate_on_too_few_requests_reads_not_yet_meaningful(world):
    am = client(world, ASSET_MANAGER)
    body = text_of(am.get("/team/portfolio").text)
    assert "Not yet meaningful" in body
    assert "shown from 10" in body
    # Parts used on the demonstration's preventive work are expenses (decision 0046), so NOI shows.
    assert "NOI not yet meaningful" not in body and "NOI " in body


def test_a_single_community_team_member_sees_only_their_own(world):
    team = client(world, TEAM)
    body = text_of(team.get("/team/portfolio").text)
    assert "Kingsbrook Estates" in body
    assert "Cedar Hollow" not in body and "Willow Bend" not in body
    assert "Portfolio · 1 property" in body


def test_the_scope_narrows_the_asset_screens_to_the_chosen_asset(world):
    am = client(world, ASSET_MANAGER)
    cedar = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'CHX'")
    r = am.get(f"/team/scope/{cedar}?next=/team/community", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/team/community"
    page = text_of(am.get("/team/community").text)
    assert "Cedar Hollow" in page and "186 home sites" in page
    sites = text_of(am.get("/team/sites").text)
    assert "Kingsbrook" not in sites.split("Accounting")[-1]
    # Back to the portfolio: every asset again.
    am.get("/team/scope/portfolio")
    assert "Willow Bend" in am.get("/team/portfolio").text


def test_the_scope_refuses_an_asset_outside_the_callers_reach(world):
    team = client(world, TEAM)
    cedar = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'CHX'")
    assert team.get(f"/team/scope/{cedar}", follow_redirects=False).status_code == 404
    # A forged cookie cannot widen it either: the asset screens fall back to their own.
    team.cookies.set("upp_scope", str(cedar), path="/team")
    assert "Cedar Hollow" not in team.get("/team/community").text


def test_the_scope_never_redirects_off_the_console(world):
    am = client(world, ASSET_MANAGER)
    r = am.get("/team/scope/portfolio?next=https://elsewhere.example/", follow_redirects=False)
    assert r.headers["location"] == "/team/portfolio"


def test_search_spans_the_portfolio_and_respects_access(world):
    am = client(world, ASSET_MANAGER)
    hits = text_of(am.get("/team/search?q=Willow").text)
    assert "Willow Bend" in hits and "Assets" in hits
    site = text_of(am.get("/team/search?q=118").text)
    assert "Home site 118" in site and "CHX" in site and "KBX" in site
    team = client(world, TEAM)
    only = text_of(team.get("/team/search?q=118").text)
    assert "KBX" in only and "CHX" not in only
    none = text_of(am.get("/team/search?q=zzzz-nothing").text)
    assert "Nothing matches" in none


def test_the_watch_list_names_its_rule(world):
    am = client(world, ASSET_MANAGER)
    body = text_of(am.get("/team/portfolio").text)
    assert "Watch List" in body
    assert "leases not yet signed on the platform" in body
    assert "rule:" in body
