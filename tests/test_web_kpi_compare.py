"""Review pass PR C (decision 0027): the comparison selector on the portfolio's KPI tiles,
vs Budget, vs LY and vs Market, each saying what it waits for until its data exists, and
remembered between visits. Synthetic communities only."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.compare import APPLIES, basis_of, comparisons, year_later
from upp.web.demo import PASSWORD, build

DB = "upp_test_kpi_compare"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger)}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def test_bases_and_their_waiting_words():
    assert basis_of("nonsense") == "budget" and basis_of("ly") == "ly"
    assert year_later(date(2028, 2, 29)) == date(2029, 2, 28)
    ly = comparisons("ly", first_month_end=date(2026, 11, 30), year=2026)
    assert ly["occupancy"]["words"] == "From Nov 30, 2027"
    market = comparisons("market", first_month_end=None, year=2026)
    assert market["cash"]["state"] == "not_compared"
    assert market["occupancy"]["words"] == "No comps recorded yet"
    assert market["owed"]["state"] == "not_compared"
    assert comparisons("budget", first_month_end=None, year=2026)["income"]["words"] == (
        "No 2026 budget loaded yet"
    )
    assert APPLIES["market"] <= APPLIES["ly"]


def test_every_tile_carries_the_chosen_comparison_and_it_is_remembered(world):
    c = client(world)
    page = c.get("/team/portfolio").text
    assert 'aria-current="true">vs Budget<' in page
    assert page.count('class="cmp ') == 8
    r = c.get("/team/portfolio?vs=ly")
    assert 'aria-current="true">vs LY<' in r.text and "From Nov 30, 2027" in r.text
    assert "upp_vs=ly" in r.headers.get("set-cookie", "")
    again = c.get("/team/portfolio").text  # the cookie keeps the choice
    assert 'aria-current="true">vs LY<' in again
    market = c.get("/team/portfolio?vs=market").text
    assert market.count("Not compared on this basis") == 6
