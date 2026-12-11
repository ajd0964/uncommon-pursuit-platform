"""The asset record (decision 0017): the operating statement agrees with the journal, the
rent roll by site type adds up to the home sites, the open balance by age adds up to what
households owe, the export is filed under the asset's shortcode, and the activity trail
names people, never raw identifiers, and answers only for an asset the caller may see.
Synthetic communities only."""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import ASSET_MANAGER, PASSWORD, build, build_companions

DB = "upp_test_asset"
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


def test_the_operating_statement_agrees_with_the_journal(world):
    body = text_of(client(world, TEAM).get("/team/community").text)
    income = q(
        world,
        "SELECT -coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :p "
        "AND account_type::text IN ('OPERATING_REVENUE', 'NON_OPERATING_REVENUE') "
        "AND transaction_date >= :y",
        p=kbx(world),
        y=date(date.today().year, 1, 1),
    )
    assert income > 0
    assert f"Total income {money(income)}" in body
    assert "Operating Statement" in body and "never estimated" in body


def test_the_statement_export_is_filed_under_the_shortcode_and_adds_up(world):
    r = client(world, TEAM).get("/team/community/statement.csv")
    assert r.status_code == 200
    name = r.headers["content-disposition"]
    assert re.search(r'filename="KBX_OperatingStatement\d{4}_\d{4}-\d{2}-\d{2}_v01\.csv"', name)
    rows = list(csv.reader(io.StringIO(r.text)))
    lines = [Decimal(x[2]) for x in rows[1:] if x[0] == "Income" and not x[1].startswith("Total")]
    total = next(Decimal(x[2]) for x in rows if x[1] == "Total income")
    assert sum(lines) == total
    noi = next(Decimal(x[2]) for x in rows if x[0] == "Net operating income")
    expense = next(Decimal(x[2]) for x in rows if x[1] == "Total operating expenses")
    assert noi == total - expense


def test_the_rent_roll_by_site_type_adds_up_to_the_home_sites(world):
    html = client(world, TEAM).get("/team/community").text
    roll = html.split("Rent Roll by Site Type", 1)[1].split("Open Balance by Age", 1)[0]
    total = re.search(
        r'<tr class="tot"><td>Total</td><td class="r">(\d+)</td>'
        r'<td class="r">(\d+)</td>',
        roll,
    )
    sites = q(
        world,
        "SELECT count(*) FROM inventory.space WHERE property_id = :p AND space_type = 'lot' "
        "AND retired_at IS NULL",
        p=kbx(world),
    )
    assert total and int(total.group(1)) == sites
    rows = re.findall(r'</a></td><td class="r">(\d+)</td><td class="r">(\d+)</td>', roll)
    assert sum(int(s) for s, _ in rows) == sites
    assert sum(int(o) for _, o in rows) == int(total.group(2))


def test_the_open_balance_by_age_adds_up_to_what_households_owe(world):
    body = text_of(client(world, TEAM).get("/team/community").text)
    owed = q(
        world,
        "SELECT sum(b) FROM (SELECT sum(signed_amount) AS b FROM ledger.journal_line "
        "WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL AND property_id = :p "
        "GROUP BY agreement_id) x WHERE b > 0",
        p=kbx(world),
    )
    aged = body.split("Open Balance by Age", 1)[1]
    assert f"Open Balance {money(owed)} 100.0%" in aged
    # Opening balances carry no due date: shown on their own line, never guessed into a bucket.
    assert "Carried in at conversion" in aged


def test_the_activity_names_people_and_reasons_never_identifiers(world):
    html = client(world, TEAM).get("/team/community").text
    feed = html.split('id="activity"', 1)[1].split("</section>", 1)[0]
    assert "party:" not in feed
    assert "lease sent for signature" in feed
    assert "Lease changed" in feed


def test_the_activity_trail_answers_only_for_a_visible_asset(world):
    with world["plain"].connect() as c:
        c.execute(text("SET ROLE upp_app"))
        with pytest.raises(ProgrammingError):
            c.execute(text("SELECT count(*) FROM governance.audit_event")).scalar()
    with world["plain"].connect() as c:
        c.execute(text("SET ROLE upp_app"))
        n = c.execute(
            text("SELECT count(*) FROM governance.property_activity(:p)"), {"p": kbx(world)}
        ).scalar()
        assert n == 0  # no signed-in team member, no scope, nothing returned


def test_an_asset_manager_scoped_to_another_asset_sees_its_own_statement(world):
    am = client(world, ASSET_MANAGER)
    chx = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'CHX'")
    am.get(f"/team/scope/{chx}", follow_redirects=False)
    body = text_of(am.get("/team/community").text)
    assert "Cedar Hollow" in body and "CHX" in body
    r = am.get("/team/community/statement.csv")
    assert "CHX_OperatingStatement" in r.headers["content-disposition"]
