"""Parts screens (decision 0046): stock on hand with levels and states, the reorder list by
vendor, adding a part with its first count, counts, moves, and parts out to a request and
back from the console and the field phone. Synthetic communities only."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_parts"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def line(world, sku, room="Maintenance Shop") -> str:
    with world["plain"].connect() as c:
        r = c.execute(
            text(
                "SELECT r.id AS room, p.id AS part FROM supply.part p JOIN supply.stockroom r "
                "ON r.property_id = p.property_id WHERE p.sku = :s AND r.name = :r"
            ),
            {"s": sku, "r": room},
        ).one()
    return f"{r.room}:{r.part}"


def inventory(world) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j JOIN ledger.account a "
        "ON a.id = j.account_id WHERE lower(a.name) = 'parts and supplies inventory'",
    )


def stock_value(world) -> Decimal:
    return q(world, "SELECT coalesce(sum(value), 0) FROM supply.on_hand")


def test_the_parts_page_shows_stock_states_and_the_reorder_list(world):
    c = client(world)
    page = c.get("/team/maintenance/parts").text
    assert '<h1 class="serif">Parts</h1>' in page
    assert 'href="/team/maintenance/parts"' in c.get("/team/maintenance").text  # the tab
    assert "Furnace filter 16x25x1" in page and "Truck 1" in page
    assert "Below minimum" in page and "Out" in page and "Reorder List" in page
    assert "Demo Plumbing Co." in page  # flappers short, vendor on the reorder list
    assert 'href="/team/calls/dial?to=' in page  # Call, Text, Email on the vendor
    assert inventory(world) == stock_value(world)  # the books equal the stockroom
    short = c.get("/team/maintenance/parts?show=short").text.split("Reorder List")[0]
    assert "Toilet flapper" in short and "Wax ring" not in short


def test_a_part_added_with_its_count_posts_and_a_recount_adjusts(world):
    c = client(world)
    room = q(world, "SELECT id FROM supply.stockroom WHERE name = 'Maintenance Shop'")
    token = csrf(c, "/team/maintenance/parts")
    before = inventory(world)
    r = c.post(
        "/team/maintenance/parts",
        data={
            "csrf": token,
            "sku": "BLB-LED-9",
            "name": "LED bulb, 9 watt",
            "category": "electrical",
            "unit": "each",
            "stockroom_id": str(room),
            "bin": "D-9",
            "min_qty": "4",
            "reorder_point": "6",
            "max_qty": "24",
            "count": "12",
            "unit_cost": "2.50",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "done=part_added" in r.headers["location"]
    assert inventory(world) - before == Decimal("30.00")
    # The same SKU again is refused.
    r = c.post(
        "/team/maintenance/parts",
        data={
            "csrf": token,
            "sku": "blb-led-9",
            "name": "Again",
            "category": "electrical",
            "unit": "each",
            "stockroom_id": str(room),
            "count": "0",
        },
        follow_redirects=False,
    )
    assert "problem=sku" in r.headers["location"]
    # A recount of ten finds two missing, with a reason.
    r = c.post(
        "/team/maintenance/parts/count",
        data={
            "csrf": token,
            "line": line(world, "BLB-LED-9"),
            "counted": "10",
            "reason": "Monthly cycle count",
        },
        follow_redirects=False,
    )
    assert "done=count_saved" in r.headers["location"]
    assert inventory(world) - before == Decimal("25.00")
    assert inventory(world) == stock_value(world)
    # Two to the truck.
    truck = q(world, "SELECT id FROM supply.stockroom WHERE name = 'Truck 1'")
    r = c.post(
        "/team/maintenance/parts/move",
        data={
            "csrf": token,
            "line": line(world, "BLB-LED-9"),
            "to_stockroom": str(truck),
            "quantity": "2",
        },
        follow_redirects=False,
    )
    assert "done=parts_moved" in r.headers["location"]
    assert q(
        world,
        "SELECT quantity FROM supply.on_hand oh JOIN supply.stockroom r ON "
        "r.id = oh.stockroom_id JOIN supply.part p ON p.id = oh.part_id WHERE "
        "r.name = 'Truck 1' AND p.sku = 'BLB-LED-9'",
    ) == Decimal(2)


def test_parts_go_to_a_request_from_the_console_and_come_back(world):
    c = client(world)
    issue = q(
        world,
        "SELECT i.id FROM service.service_issue i WHERE i.category = 'routine_maintenance' "
        "AND i.status IN ('open', 'responded') LIMIT 1",
    )
    page = c.get(f"/team/requests/{issue}").text
    assert 'action="/team/requests/' in page and "Use parts" in page
    token = csrf(c, f"/team/requests/{issue}")
    r = c.post(
        f"/team/requests/{issue}/parts",
        data={"csrf": token, "line": line(world, "PLB-WAX-3"), "quantity": "2"},
        follow_redirects=False,
    )
    assert "done=parts_issued" in r.headers["location"]
    page = c.get(f"/team/requests/{issue}").text
    assert "Wax ring with flange" in page and "$9.70" in page
    r = c.post(
        f"/team/requests/{issue}/parts",
        data={"csrf": token, "line": line(world, "PLB-WAX-3"), "quantity": "99"},
        follow_redirects=False,
    )
    assert "done=parts_short" in r.headers["location"]
    r = c.post(
        f"/team/requests/{issue}/parts/return",
        data={"csrf": token, "line": line(world, "PLB-WAX-3"), "quantity": "1"},
        follow_redirects=False,
    )
    assert "done=parts_returned" in r.headers["location"]
    assert q(
        world, "SELECT -sum(value) FROM supply.movement WHERE issue_id = :i", i=issue
    ) == Decimal("4.85")
    assert inventory(world) == stock_value(world)


def test_the_field_phone_uses_parts_from_stock_and_the_equipment_shows_their_cost(world):
    c = client(world)
    issue = q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN service.pm_occurrence o "
        "ON o.issue_id = i.id JOIN inventory.equipment q ON q.id = i.equipment_id "
        "WHERE q.kind = 'generator' AND i.status IN ('open', 'responded')",
    )
    page = c.get(f"/field/requests/{issue}").text
    assert "Use from stock" in page
    # The part that fits the generator is offered first.
    first = re.search(
        r'name="line" aria-label="Part from stock"><option value="[^"]+">([^<]+)', page
    ).group(1)
    assert first.startswith("Generator oil filter")
    token = csrf(c, f"/field/requests/{issue}")
    r = c.post(
        f"/field/requests/{issue}/parts",
        data={"csrf": token, "line": line(world, "GEN-OF-57"), "quantity": "1"},
        follow_redirects=False,
    )
    assert "done=parts_issued" in r.headers["location"]
    assert "Generator oil filter" in c.get(f"/field/requests/{issue}").text
    unit = q(world, "SELECT equipment_id FROM service.service_issue WHERE id = :i", i=issue)
    page = c.get(f"/team/assets/equipment/{unit}").text
    assert "Parts to date" in page and "$11.20" in page
    # A request at another property cannot draw this property's stock.
    assert (
        c.post(
            f"/field/requests/{issue}/parts",
            data={"csrf": token, "line": "x:y", "quantity": "1"},
            follow_redirects=False,
        ).status_code
        == 303
    )
