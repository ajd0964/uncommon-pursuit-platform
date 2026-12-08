"""Industry and cohort benchmarks (decision 0048). Every figure carries its source, period
and confidence; a licensed source loads only once its licence is held; each property is
measured on the benchmark's own terms; gaps are ranked by what closing them is worth;
suggestions are advisory and each decision is recorded. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.benchmark import metrics as M
from upp.benchmark import service as bench
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build, build_companions

DB = "upp_test_benchmarks"
TEAM = "jordan@kingsbrook.example"
MANAGER = "avery@portfolio.example"
TODAY = date(2026, 12, 8)
HEAD = ",".join(bench.CSV_COLUMNS) + "\n"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    build_companions(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain, "prop": result["property"]}
    plain.dispose()
    ledger.dispose()


def client(world, login=TEAM) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": login, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def reading(**kw):
    r = {
        "metric": "occupancy",
        "statistic": "median",
        "asset_class": "manufactured_housing",
        "region": "US",
        "size_band": "any",
        "period_end": date(2025, 12, 31),
        "value": 90,
    }
    r.update(kw)
    return r


# The rules, without a database ----------------------------------------------------------------


def test_the_most_specific_fresh_figure_wins():
    rows = [
        reading(value=91),
        reading(value=92, region="MI"),
        reading(value=93, asset_class="all", region="MI", size_band="100_299"),
        reading(value=94, region="MI", size_band="100_299"),
        reading(value=99, region="MI", size_band="100_299", period_end=date(2023, 12, 31)),
        reading(value=80, statistic="top_quartile", region="MI"),
    ]
    ask = {"metric": "occupancy", "asset_class": "manufactured_housing", "region": "MI",
           "band": "100_299", "today": TODAY}  # fmt: skip
    assert bench.best_match(rows, statistics_=bench.TYPICAL, **ask)["value"] == 94
    assert bench.best_match(rows, statistics_=("top_quartile",), **ask)["value"] == 80
    # A figure for a size band the property is not in is never used.
    assert (
        bench.best_match(rows[3:4], statistics_=bench.TYPICAL, **{**ask, "band": "300_plus"})
        is None
    )
    # Stale (period ended over two years ago) is left out entirely.
    assert bench.best_match(rows[4:5], statistics_=bench.TYPICAL, **ask) is None


def test_gaps_are_priced_from_the_propertys_own_figures():
    base = {"units": 200, "occupied": 180, "rent": Decimal(600), "revenue": Decimal(1_200_000),
            "monthly_charges": Decimal(120_000)}  # fmt: skip
    occ = bench.dollar_impact(M.BY_KEY["occupancy"], Decimal(90), Decimal(95), base)
    assert occ["amount"] == Decimal("72000") and occ["kind"] == "annual"  # 10 units x 600 x 12
    rent = bench.dollar_impact(M.BY_KEY["avg_rent"], Decimal(600), Decimal(625), base)
    assert rent["amount"] == 25 * 180 * 12
    opex = bench.dollar_impact(M.BY_KEY["opex_utilities"], Decimal(500), Decimal(400), base)
    assert opex["amount"] == 100 * 200
    cash = bench.dollar_impact(M.BY_KEY["delinquency"], Decimal(12), Decimal(9), base)
    assert cash["amount"] == Decimal("3600") and cash["kind"] == "cash"
    assert bench.dollar_impact(M.BY_KEY["turnover"], Decimal(40), Decimal(30), base) is None
    assert bench.dollar_impact(M.BY_KEY["review_rating"], Decimal(4), Decimal(4.5), base) is None


def test_expense_accounts_fall_on_benchmark_lines():
    assert M.opex_line("Payroll Taxes") == "payroll"
    assert M.opex_line("Water & Sewer") == "utilities"
    assert M.opex_line("Property Insurance") == "insurance"
    assert M.opex_line("Real Estate Taxes") == "taxes"
    assert M.opex_line("Management Fees") == "management"
    assert M.opex_line("Snow Removal") == "contract"
    assert M.opex_line("Miscellaneous") == "other"
    assert M.size_band(233) == "100_299" and M.size_band(None) == "any"


def test_figures_parse_all_or_nothing():
    ok = bench.parse(
        HEAD + "manual_report,occupancy,manufactured_housing,MI,any,median,94%,2025-01-01,"
        "2025-12-31,2026-03-01,confirmed,Report table 2",
        TODAY,
    )
    assert ok[0].value == Decimal("94") and ok[0].region == "MI"
    good = "manual_report,occupancy,manufactured_housing,US,any,median,90,2025-01-01,2025-12-31,2026-03-01,confirmed,T1"  # noqa: E501
    for change, why in [
        (("occupancy", "vibes"), "Row 2: vibes is not a metric"),
        (("manufactured_housing", "office"), "Row 2: office is not an asset class"),
        (("occupancy,manufactured_housing", "adr,manufactured_housing"), "not measured for"),
        ((",90,", ",140,"), "Row 2: Occupancy is a percentage"),
        ((",T1", ","), "Row 2: Every figure needs its citation"),
        (("2026-03-01", "2027-03-01"), "Row 2: A figure cannot be published in the future"),
        ((",median,", ",mode,"), "Row 2: Statistic is one of"),
        ((",US,", ",Michigan,"), "Row 2: Region is US"),
        ((",confirmed,", ",derived,"), "Row 2: Confidence is"),
    ]:
        with pytest.raises(bench.BenchmarkRefused, match=why):
            bench.parse(HEAD + good.replace(*change), TODAY)
    with pytest.raises(bench.BenchmarkRefused, match="missing citation"):
        bench.parse(HEAD.replace(",citation", "") + good.rsplit(",", 1)[0], TODAY)


# The record -----------------------------------------------------------------------------------


def test_sources_from_the_research_memo_are_on_file_and_licensed_ones_start_not_held(world):
    with Session(world["plain"]) as s:
        rows = {r.key: r for r in s.execute(text("SELECT * FROM benchmark.source"))}
    assert {"sec_edgar", "hud_fmr", "census_rhfs", "irem_ieiq_2024", "datacomp_jlt",
            "str_benchmark", "ncreif_npi"} <= set(rows)  # fmt: skip
    assert rows["ncreif_npi"].cost_note.startswith("$10,815")
    assert all(not r.license_held for r in rows.values() if r.kind == "licensed")


def test_a_licensed_figure_is_refused_until_the_licence_is_held(world):
    with Session(world["plain"]) as s:
        r = bench.Reading("datacomp_jlt", "occupancy", "manufactured_housing", "MI", "any",
                          "median", Decimal(95), date(2025, 1, 1), date(2025, 12, 31),
                          date(2026, 2, 1), "confirmed", "JLT Michigan, Kent County")  # fmt: skip
        with pytest.raises(bench.BenchmarkRefused, match="licence for JLT Market Reports"):
            bench.record(s.connection(), r, today=TODAY)
        with pytest.raises(DBAPIError, match="licence"):  # the database refuses it too
            s.execute(
                text(
                    "INSERT INTO benchmark.reading (source_id, metric, asset_class, statistic, "
                    "value, period_start, period_end, published_on, confidence, citation) "
                    "SELECT id, 'occupancy', 'manufactured_housing', 'median', 95, "
                    "'2025-01-01', '2025-12-31', '2026-02-01', 'confirmed', 'x' "
                    "FROM benchmark.source WHERE key = 'datacomp_jlt'"
                )
            )
        s.rollback()
        sid = s.execute(text("SELECT id FROM benchmark.source WHERE key = 'datacomp_jlt'")).scalar()
        bench.set_license(s.connection(), sid, True)
        assert bench.record(s.connection(), r, today=TODAY)
        s.rollback()


def test_actions_cite_only_canon_the_platform_holds(world):
    with Session(world["plain"]) as s:
        held = bench.canon_on_file(s.connection())
    assert held[("D02", "§06")]["version"] == "v157"
    cited = {a.canon for m in M.METRICS for a in m.actions if a.canon}
    assert cited <= set(held)


def test_figures_and_decisions_are_never_changed(world):
    with Session(world["plain"]) as s:
        rid = s.execute(text("SELECT id FROM benchmark.reading LIMIT 1")).scalar_one()
        with pytest.raises(DBAPIError):
            s.execute(text("UPDATE benchmark.reading SET value = 1 WHERE id = :r"), {"r": rid})
        s.rollback()
        with pytest.raises(DBAPIError):
            s.execute(text("DELETE FROM benchmark.reading WHERE id = :r"), {"r": rid})
        s.rollback()


# The screens -----------------------------------------------------------------------------------


def test_the_benchmarks_tab_shows_variance_sources_and_ranked_suggestions(world):
    c = client(world)
    assert '<a href="/team/community/benchmarks">Benchmarks</a>' in c.get("/team/community").text
    page = c.get("/team/community/benchmarks").text
    assert '<h1 class="serif">Benchmarks</h1>' in page
    assert "Variance by Metric" in page and "Suggested Improvements" in page
    assert "Synthetic" in page  # demonstration figures say so wherever they appear
    assert "Report Loaded by Hand" in page
    # Kingsbrook trails the occupancy benchmark: priced, and its first action is offered.
    assert "Give Every Open Site an Owner, a Plan and a Date" in page
    # The demo's vendor invoices (decision 0050) post operating expense, so the twelve-month
    # expense measures are taken from the books rather than shown as waiting.
    assert "No operating expense posted in the last twelve months" not in page
    assert ", accrual" in page


def test_a_person_decides_each_suggestion_and_the_decision_is_kept(world):
    c = client(world)
    page = c.get("/team/community/benchmarks").text
    r = c.post(
        "/team/community/benchmarks/decide",
        data={
            "csrf": csrf(page),
            "metric": "occupancy",
            "action_key": "occupancy.lead_follow_up",
            "decision": "accept",
            "note": "Starting Monday",
            "back": "/team/community/benchmarks",
        },  # fmt: skip
        follow_redirects=False,
    )
    assert r.status_code == 303 and "bench_decided" in r.headers["location"]
    page = c.get("/team/community/benchmarks").text
    assert "Accepted" in page and "Starting Monday" in page
    refused = c.post(
        "/team/community/benchmarks/decide",
        data={
            "csrf": csrf(page),
            "metric": "occupancy",
            "action_key": "made.up",
            "decision": "accept",
        },  # fmt: skip
    )
    assert refused.status_code == 422 and "not one the platform offers" in refused.text


def test_the_portfolio_page_ranks_gaps_and_loads_figures(world):
    c = client(world, MANAGER)
    page = c.get("/team/benchmarks").text
    assert "Gap to Benchmark by Property" in page and "Largest Gaps Across the Portfolio" in page
    assert "Cedar Hollow" in page and "Willow Bend" in page
    assert "Not licensed" in page  # licensed sources wait for the owner's decision
    rows = HEAD + (
        "manual_report,review_rating,manufactured_housing,IN,any,median,4.6,2025-01-01,"
        "2025-12-31,2026-05-01,reported,Trade press summary of a 2025 survey"
    )
    r = c.post("/team/benchmarks/import", data={"csrf": csrf(page), "rows": rows},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303 and "bench_loaded" in r.headers["location"]
    page = c.get("/team/benchmarks").text
    assert "Trade press summary of a 2025 survey" in page and "Reported" in page
    bad = c.post("/team/benchmarks/import",
                 data={"csrf": csrf(page), "rows": rows.replace("4.6", "6.1")})  # fmt: skip
    assert bad.status_code == 422 and "Row 2: Review Rating is a rating from 0 to 5" in bad.text
    lic = c.post(
        "/team/benchmarks/import",
        data={"csrf": csrf(page), "rows": rows.replace("manual_report", "datacomp_jlt")},
    )
    assert lic.status_code == 422 and "licence for JLT Market Reports is not held" in lic.text


def test_the_portfolio_and_reports_show_benchmark_gaps_and_the_csv_names_its_file(world):
    c = client(world, MANAGER)
    assert "Largest Gaps to Benchmark" in c.get("/team/portfolio").text
    rep = c.get("/team/reports?r=benchmark-variance").text
    assert "Benchmark Variance" in rep and "Occupancy" in rep
    csv = c.get("/team/community/benchmarks.csv")
    assert csv.status_code == 200
    assert re.search(r"[A-Z0-9]{1,4}_BenchmarkVariance_\d{4}-\d{2}-\d{2}_v01\.csv",
                     csv.headers["content-disposition"])  # fmt: skip
    assert "Industry citation" in csv.text and "Invented for the demonstration" in csv.text


def test_only_those_who_hold_sources_may_load_figures_or_mark_a_licence(world):
    c = client(world)  # a property manager: sees benchmarks and decides, loads nothing
    page = c.get("/team/benchmarks").text
    assert "Gap to Benchmark by Property" in page
    r = c.post("/team/benchmarks/import", data={"csrf": csrf(page), "rows": HEAD})
    assert r.status_code == 403


def test_the_asset_managers_dashboard_shows_the_largest_gaps(world):
    page = client(world, MANAGER).get("/team/dashboard").text
    assert 'id="w-c-benchmarks"' in page and "Largest Gaps To Benchmark" in page
    assert "Give Every Open Site an Owner, a Plan and a Date" in page
