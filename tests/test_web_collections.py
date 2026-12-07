"""Open balance and service (decision 0019): the open balance by household adds up to what
households owe and ties to the ledger, every row's buckets add up to its balance, the export
is filed under the shortcode and sums to the screen, filters narrow without changing the
totals' meaning, and the service queue states each clock in words, past clock first.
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
from upp.web.demo import ASSET_MANAGER, PASSWORD, build, build_companions

DB = "upp_test_collections"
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


def owed(world, prop) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(b), 0) FROM (SELECT sum(signed_amount) AS b FROM "
        "ledger.journal_line WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL "
        "AND property_id = :p GROUP BY agreement_id) x WHERE b > 0",
        p=prop,
    )


def test_the_open_balance_adds_up_and_ties_to_the_ledger(world):
    body = text_of(client(world, TEAM).get("/team/balances").text)
    total = owed(world, kbx(world))
    assert f"Open balance {money(total)}" in body
    assert "$0.00 difference" in body
    receivable = q(
        world,
        "SELECT sum(signed_amount) FROM ledger.journal_line WHERE account_type = 'RECEIVABLE' "
        "AND property_id = :p",
        p=kbx(world),
    )
    assert f"Resident receivables, per the ledger {money(receivable)}" in body


def test_the_export_rows_add_up_and_each_rows_buckets_make_its_balance(world):
    r = client(world, TEAM).get("/team/balances.csv")
    assert re.search(
        r'filename="KBX_OpenBalance_\d{4}-\d{2}-\d{2}_v01\.csv"', r.headers["content-disposition"]
    )
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert sum(Decimal(x["Balance"]) for x in rows) == owed(world, kbx(world))
    buckets = [
        "Not yet due",
        "1 to 30 days",
        "31 to 60 days",
        "61 to 90 days",
        "Over 90 days",
        "Carried in at conversion",
    ]
    for x in rows:
        assert sum(Decimal(x[b]) for b in buckets) == Decimal(x["Balance"])


def test_filters_narrow_the_households_and_the_total_follows(world):
    team = client(world, TEAM)
    former = list(csv.DictReader(io.StringIO(team.get("/team/balances.csv?show=former").text)))
    assert former and all(x["Status"] == "Former" for x in former)
    page = text_of(team.get("/team/balances?show=former").text)
    shown = sum(Decimal(x["Balance"]) for x in former)
    assert f"{len(former)} household" in page and money(shown) in page


def test_an_asset_manager_scoped_to_another_asset_sees_and_files_its_own(world):
    am = client(world, ASSET_MANAGER)
    wbx = q(world, "SELECT id FROM entity.entity WHERE shortcode = 'WBX'")
    am.get(f"/team/scope/{wbx}")
    r = am.get("/team/balances.csv")
    assert "WBX_OpenBalance_" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert {x["Asset"] for x in rows} == {"WBX"}
    assert sum(Decimal(x["Balance"]) for x in rows) == owed(world, wbx)


def test_the_service_queue_states_each_clock_in_words_past_clock_first(world):
    html = client(world, TEAM).get("/team/requests").text
    html = html.split("<h2>Requests</h2>", 1)[1].split("</table>", 1)[0]
    clocks = re.findall(r'<span class="pill (urgent|attn|ok|)">([^<]+)', html)
    words = [w for _, w in clocks]
    assert words, "the queue lists open requests"
    late = [i for i, (tone, _) in enumerate(clocks) if tone == "urgent"]
    due = [i for i, (tone, _) in enumerate(clocks) if tone == "attn"]
    if late and due:
        assert max(late) < min(due)
    assert all(
        w.startswith(
            (
                "Response overdue",
                "Respond by",
                "Resolve by",
                "Resolution",
                "In progress",
                "No clock",
                "Resolved",
            )
        )
        for w in words
    )


def test_service_rates_wait_for_ten_clocked_requests(world):
    body = text_of(client(world, TEAM).get("/team/requests?show=all").text)
    clocked = q(
        world,
        "SELECT count(*) FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id "
        "WHERE i.property_id = :p AND i.response_due IS NOT NULL "
        "AND (i.responded_at IS NOT NULL OR c.response_late) "
        "AND i.reported_at >= now() - interval '30 days'",
        p=kbx(world),
    )
    if clocked < 10:
        assert "On time · 30 days Not yet meaningful" in body
