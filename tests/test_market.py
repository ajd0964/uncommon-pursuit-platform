"""Review pass PR H (decision 0035): market comparables for every property. Each property
keeps its own comp set and dated readings; market figures use fresh readings only, from
three comps; the Market tab records and loads readings; the portfolio's vs Market basis
reads from them. Synthetic communities only."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.market import service as market
from upp.web.app import create_app
from upp.web.compare import market_lines
from upp.web.demo import PASSWORD, build, build_companions


def _local_today() -> date:
    """The demonstration community's own day (America/Detroit): the platform dates entries
    by the property's local day, not the machine's UTC date."""
    return datetime.now(ZoneInfo("America/Detroit")).date()


DB = "upp_test_market"
TEAM = "jordan@kingsbrook.example"
MANAGER = "avery@portfolio.example"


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


def row(rent=None, occ=None, ago=10, today=date(2026, 12, 8)):
    return {
        "rent": Decimal(rent) if rent is not None else None,
        "rent_fresh": rent is not None and ago <= market.FRESH_DAYS,
        "occupancy_pct": Decimal(occ) if occ is not None else None,
        "occupancy_fresh": occ is not None and ago <= market.FRESH_DAYS,
        "stale": ago > market.FRESH_DAYS,
        "age_days": ago,
    }


def test_market_needs_three_fresh_readings_and_leaves_stale_ones_out():
    two = market.market_of([row(600, 90), row(620, 95), row(900, 50, ago=120)])
    assert two["rent"] is None and two["occupancy"] is None and two["stale"] == 1
    three = market.market_of([row(600, 90), row(620, 95), row(640), row(900, 50, ago=120)])
    assert three["rent"] == Decimal("620.00") and three["rent_n"] == 3
    assert three["rent_low"] == 600 and three["rent_high"] == 640
    assert three["occupancy"] is None and three["occupancy_n"] == 2  # only two fresh
    pos = market.position({"rent": Decimal("651"), "occupancy": None}, three)
    assert pos["rent_gap"] == Decimal("31.00") and round(pos["rent_index"], 1) == 105


def test_portfolio_lines_weight_by_units_and_say_how_many_assets():
    m = market.market_of([row(500, 90), row(500, 90), row(500, 90)])
    none = market.market_of([])
    lines = market_lines(
        [
            {"units": 100, "occupied": 95, "subject": {"rent": Decimal(550)}, "market": m},
            {"units": 50, "occupied": 40, "subject": {"rent": Decimal(600)}, "market": none},
        ]
    )
    assert lines["occupancy"]["words"] == "Market 90.0%, +5.0 pts · 1 of 2 assets"
    assert lines["charges"]["words"] == "Avg rent $550 vs $500, +10.0% · 1 of 2 assets"
    assert market_lines([])["charges"]["state"] == "waiting"


def test_readings_parse_all_or_nothing():
    today = date(2026, 12, 8)
    head = "comp_name,observed_on,rent,occupancy,source,source_note\n"
    ok = market.parse_readings(
        head + "A,2026-12-01,$610,94%,call,\nB,2026-11-30,,90,visit,x", today
    )
    assert ok[0].rent == Decimal("610") and ok[1].rent is None and ok[1].occupancy == 90
    for bad, why in [
        ("A,2026-12-01,610,,psychic,", "Row 2: Please say where"),
        ("A,2026-12-01,,,call,", "Row 2: A reading needs"),
        ("A,2027-01-01,610,,call,", "Row 2: A reading cannot be dated in the future"),
        ("A,12/01/2026,610,,call,", "Row 2: The date must be written"),
        ("A,2026-12-01,610,140,call,", "Row 2: Occupancy is a percentage"),
    ]:
        with pytest.raises(market.MarketRefused, match=why):
            market.parse_readings(head + bad, today)
    with pytest.raises(market.MarketRefused, match="missing source"):
        market.parse_readings("comp_name,observed_on,rent,occupancy\nA,2026-12-01,1,1", today)


def test_readings_are_never_changed_and_comps_stay_with_their_property(world):
    with Session(world["plain"]) as s:
        obs = s.execute(text("SELECT id FROM market.observation LIMIT 1")).scalar_one()
        with pytest.raises(DBAPIError):
            s.execute(text("UPDATE market.observation SET rent = 1 WHERE id = :o"), {"o": obs})
        s.rollback()
        with pytest.raises(DBAPIError):
            s.execute(text("DELETE FROM market.observation WHERE id = :o"), {"o": obs})
        s.rollback()
        with pytest.raises(DBAPIError):  # never dated ahead
            s.execute(
                text(
                    "INSERT INTO market.observation (comp_id, property_id, observed_on, rent, "
                    "source) SELECT id, property_id, current_date + 2, 500, 'call' "
                    "FROM market.comp LIMIT 1"
                )
            )
        s.rollback()


def test_market_tab_shows_position_comp_set_and_stale_readings(world):
    c = client(world)
    community = c.get("/team/community").text
    assert '<a href="/team/community/market">Market <span>5</span></a>' in community
    page = c.get("/team/community/market").text
    assert '<h1 class="serif">Market Comparables</h1>' in page
    assert "Demo Lakeview Estates" in page and "Demo Oak Hollow" in page
    assert page.count('<span class="pill urgent">Stale</span>') == 1  # Oak Hollow only
    assert "1 stale" in page
    # Maple Ridge's newer reading stands; the 150-day-old one is history, not the latest.
    assert "$598.00" in page
    # Four fresh rents: 598, 640, 575, 655 average 617.00.
    assert "$617.00 average" in page
    # Four fresh occupancies: 94.5, 97, 88, 96 average 93.9.
    assert "93.9% average" in page


def test_add_comp_record_reading_and_refusals(world):
    c = client(world)
    token = csrf(c.get("/team/community/market").text)
    r = c.post(
        "/team/community/market/comps",
        data={"csrf": token, "name": "Demo Willow Run", "units": "80", "distance_mi": "3.2"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    again = c.post("/team/community/market/comps", data={"csrf": token, "name": "demo willow run"})
    assert again.status_code == 422 and "already a comp" in again.text
    with Session(world["plain"]) as s:
        comp = s.execute(
            text("SELECT id FROM market.comp WHERE name = 'Demo Willow Run'")
        ).scalar_one()
    late = (_local_today() + timedelta(days=3)).isoformat()
    bad = c.post(
        "/team/community/market/readings",
        data={
            "csrf": token,
            "comp_id": str(comp),
            "observed_on": late,
            "rent": "600",
            "source": "call",
        },  # fmt: skip
    )
    assert bad.status_code == 422 and "cannot be dated in the future" in bad.text
    ok = c.post(
        "/team/community/market/readings",
        data={
            "csrf": token,
            "comp_id": str(comp),
            "observed_on": _local_today().isoformat(),
            "rent": "$615",
            "occupancy": "91",
            "source": "call",
            "source_note": "Office",
        },  # fmt: skip
        follow_redirects=False,
    )
    assert ok.status_code == 303
    page = c.get("/team/community/market?done=reading_recorded").text
    assert "Reading recorded." in page and "$615.00" in page
    gone = c.post(
        f"/team/community/market/comps/{comp}/remove", data={"csrf": token}, follow_redirects=False
    )
    assert gone.status_code == 303
    assert "Demo Willow Run" not in c.get("/team/community/market").text.split("Recent")[0]


def test_market_report_loads_whole_or_not_at_all(world):
    c = client(world)
    token = csrf(c.get("/team/community/market").text)
    d = (_local_today() - timedelta(days=2)).isoformat()
    head = "comp_name,observed_on,rent,occupancy,source,source_note\n"
    refused = c.post(
        "/team/community/market/import",
        data={
            "csrf": token,
            "rows": head + f"Demo Aspen Court,{d},630,95,report,\n"
            f"Demo Aspen Court,{d},630,95,rumour,",
        },  # fmt: skip
    )
    assert refused.status_code == 422 and "Nothing was loaded. Row 3" in refused.text
    with Session(world["plain"]) as s:
        assert not s.execute(
            text("SELECT count(*) FROM market.comp WHERE name = 'Demo Aspen Court'")
        ).scalar()
    ok = c.post(
        "/team/community/market/import",
        data={
            "csrf": token,
            "rows": head + f"Demo Aspen Court,{d},630,95,report,Q4 report\n"
            f"Demo Briarwood,{d},660,,report,",
        },  # fmt: skip
        follow_redirects=False,
    )
    assert ok.status_code == 303
    page = c.get("/team/community/market").text
    assert "Demo Aspen Court" in page and "$660.00" in page
    csv = c.get("/team/community/market.csv")
    assert 'filename="KBX_MarketComps_' in csv.headers["content-disposition"]
    assert "Demo Aspen Court" in csv.text and csv.text.startswith("Comp,Operator")


def test_portfolio_vs_market_reads_the_comps(world):
    c = client(world, MANAGER)
    c.cookies.set("upp_scope", "portfolio")
    page = c.get("/team/portfolio?vs=market").text
    # Kingsbrook and Cedar Hollow have three fresh comps; Willow Bend has two.
    assert "2 of 3 assets" in page
    assert re.search(r"Market \d+\.\d%, [+-]\d+\.\d pts · 2 of 3 assets", page)
    assert re.search(r"Avg rent \$[\d,]+ vs \$[\d,]+, [+-]\d+\.\d% · 2 of 3 assets", page)
