"""Review comment (decision 0037): room dimensions on the unit type screen. Synthetic
communities only."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build
from upp.web.team_unit_types import PlanRefused, dimension, feet

DB = "upp_test_unit_types"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    result = build(plain, ledger)
    with Session(plain) as s:
        ids = dict(
            s.execute(
                text("SELECT code, id FROM inventory.space_category WHERE property_id = :p"),
                {"p": result["property"]},
            ).all()
        )
    yield {"app": create_app(plain, ledger), "plain": plain, "types": ids}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def csrf(page: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_lengths_read_as_typed_and_shown_in_feet_and_inches():
    assert feet("13.5", "length") == Decimal("13.50")
    assert feet("13' 6\"", "length") == Decimal("13.50")
    assert feet("13ft 6in", "length") == Decimal("13.50")
    assert feet("12'", "width") == Decimal("12.00")
    assert dimension(Decimal("13.5")) == "13′ 6″" and dimension(Decimal("12")) == "12′"
    for bad in ("", "wide", "13' 14\"", "0", "500"):
        with pytest.raises(PlanRefused):
            feet(bad, "length")


def test_unit_type_screen_lists_rooms_with_dimensions_and_area(world):
    c = client(world)
    tid = world["types"]["UT-1"]
    page = c.get(f"/team/unit-types/{tid}").text
    assert '<h1 class="serif">Single Section</h1>' in page
    assert "Rooms and Dimensions" in page and "Primary bedroom" in page
    assert "15′ 6″" in page and "13′ 6″" in page and "15.5 × 13.5 ft" in page
    # 209.25 + 148.5 + 162 + 99.75 + 44 + 30 = 693.5, shown whole.
    assert '694 <span class="of">sq ft</span>' in page
    assert "<b>2</b> beds" in page and "<b>1</b> bath<" in page
    site = c.get("/team/sites").text
    assert f'href="/team/unit-types/{tid}"' in site


def test_add_and_remove_a_room_and_save_the_plan(world):
    c = client(world)
    tid = world["types"]["UT-2"]
    token = csrf(c.get(f"/team/unit-types/{tid}").text)
    r = c.post(
        f"/team/unit-types/{tid}/rooms",
        data={
            "csrf": token,
            "name": "Covered porch",
            "kind": "porch",
            "length": "20'",
            "width": "8' 6\"",
        },  # fmt: skip
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = c.get(f"/team/unit-types/{tid}").text
    assert "Covered porch" in page and "8′ 6″" in page and "170 sq ft" in page
    bad = c.post(
        f"/team/unit-types/{tid}/rooms",
        data={"csrf": token, "kind": "bedroom", "length": "12' 15\"", "width": "10"},
    )
    assert bad.status_code == 422 and "an inch count runs to 11" in bad.text
    with Session(world["plain"]) as s:
        room = s.execute(
            text("SELECT id FROM inventory.category_room WHERE name = 'Covered porch'")
        ).scalar_one()
    gone = c.post(
        f"/team/unit-types/{tid}/rooms/{room}/remove",
        data={"csrf": token},
        follow_redirects=False,
    )
    assert gone.status_code == 303
    assert "Covered porch" not in c.get(f"/team/unit-types/{tid}").text
    saved = c.post(
        f"/team/unit-types/{tid}",
        data={"csrf": token, "bedrooms": "3", "bathrooms": "2.5", "description": "Corner lot"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert "<b>2.5</b> baths" in c.get(f"/team/unit-types/{tid}").text
    half = c.post(f"/team/unit-types/{tid}", data={"csrf": token, "bathrooms": "1.3"})
    assert half.status_code == 422 and "halves" in half.text
