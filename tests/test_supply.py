"""Parts inventory (decision 0046, migration 0041): stockrooms, the catalog, bins with their
levels, the append-only movement record at weighted average cost, and the postings each
movement makes. Synthetic communities only."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.supply import stock
from upp.web.demo import build

DB = "upp_test_supply"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    built = build(plain, ledger)
    with Session(plain) as s:
        prop = built["property"]
        shop = stock.add_stockroom(s, property_id=prop, name="Test Shop")
        truck = stock.add_stockroom(s, property_id=prop, name="Test Truck", kind="truck")
        part = stock.add_part(
            s,
            property_id=prop,
            sku="T-FLT-1625",
            name="Test filter 16x25x1",
            category="filters",
            unit="each",
            fits_kind="furnace",
        )
        stock.set_bin(
            s,
            stockroom_id=shop,
            part_id=part,
            label="A-1",
            min_qty=Decimal(2),
            reorder_point=Decimal(4),
            max_qty=Decimal(12),
        )
        request = s.execute(
            text(
                "SELECT i.id FROM service.service_issue i JOIN service.pm_occurrence o "
                "ON o.issue_id = i.id WHERE i.property_id = :p AND i.equipment_id IS NOT NULL "
                "LIMIT 1"
            ),
            {"p": prop},
        ).scalar_one()
        s.commit()
    yield {
        "plain": plain,
        "ledger": ledger,
        "property": prop,
        "shop": shop,
        "truck": truck,
        "part": part,
        "request": request,
    }
    plain.dispose()
    ledger.dispose()


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def balance(world, account: str) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.account a ON a.id = j.account_id WHERE j.entity_id = :p "
        "AND lower(a.name) = lower(:n)",
        p=world["property"],
        n=account,
    )


def on_hand(world, room) -> tuple[Decimal, Decimal]:
    with world["plain"].connect() as c:
        r = c.execute(
            text(
                "SELECT quantity, value FROM supply.on_hand WHERE stockroom_id = :r "
                "AND part_id = :p"
            ),
            {"r": room, "p": world["part"]},
        ).one_or_none()
    return (r.quantity, r.value) if r else (Decimal(0), Decimal(0))


def test_stock_moves_at_weighted_average_cost_and_every_move_posts(world):
    w = world
    inv0, rm0 = balance(w, stock.INVENTORY), balance(w, stock.EXPENSE)

    m = stock.opening(
        w["ledger"],
        stockroom_id=w["shop"],
        part_id=w["part"],
        quantity=Decimal(10),
        unit_cost=Decimal("4.25"),
        actor="test",
    )
    assert m.value == Decimal("42.50") and m.transaction_id
    assert balance(w, stock.INVENTORY) - inv0 == Decimal("42.50")
    with pytest.raises(ValueError, match="already has its opening"):
        stock.opening(
            w["ledger"],
            stockroom_id=w["shop"],
            part_id=w["part"],
            quantity=Decimal(1),
            unit_cost=Decimal(1),
        )

    # Three filters to the request, at average cost, expensed to repairs and costed to the
    # request's equipment.
    out = stock.issue(
        w["ledger"],
        stockroom_id=w["shop"],
        part_id=w["part"],
        quantity=Decimal(3),
        issue_id=w["request"],
        actor="test",
    )
    assert out.value == Decimal("12.75")
    assert balance(w, stock.EXPENSE) - rm0 == Decimal("12.75")
    assert q(
        w, "SELECT equipment_id IS NOT NULL FROM supply.movement WHERE id = :m", m=out.movement_id
    )
    assert on_hand(w, w["shop"]) == (Decimal(7), Decimal("29.75"))

    # One comes back unused, at the cost it left at.
    stock.return_unused(
        w["ledger"],
        stockroom_id=w["shop"],
        part_id=w["part"],
        quantity=Decimal(1),
        issue_id=w["request"],
        actor="test",
    )
    with Session(w["plain"]) as s:
        parts = stock.issued_to(s, w["request"])
    assert [p["kind"] for p in parts] == ["issue", "return"]
    assert sum(p["cost"] for p in parts) == Decimal("8.50")
    with pytest.raises(stock.NotEnough):
        stock.return_unused(
            w["ledger"],
            stockroom_id=w["shop"],
            part_id=w["part"],
            quantity=Decimal(5),
            issue_id=w["request"],
        )

    # Never more out than is on hand, in code and in the database.
    with pytest.raises(stock.NotEnough):
        stock.issue(
            w["ledger"],
            stockroom_id=w["shop"],
            part_id=w["part"],
            quantity=Decimal(99),
            issue_id=w["request"],
        )
    with pytest.raises(DBAPIError, match="not enough on hand"), w["plain"].begin() as c:
        c.execute(
            text(
                "INSERT INTO supply.movement (stockroom_id, part_id, kind, quantity, "
                "unit_cost, value, transfer_id) VALUES (:r, :p, 'transfer_out', -99, 0, 0, "
                "gen_random_uuid())"
            ),
            {"r": w["shop"], "p": w["part"]},
        )

    # Two go to the truck: nothing posts, the value moves with them.
    inv1 = balance(w, stock.INVENTORY)
    stock.transfer(
        w["ledger"],
        from_stockroom=w["shop"],
        to_stockroom=w["truck"],
        part_id=w["part"],
        quantity=Decimal(2),
        actor="test",
    )
    assert balance(w, stock.INVENTORY) == inv1
    assert on_hand(w, w["truck"]) == (Decimal(2), Decimal("8.50"))

    # A count of five in the shop finds one missing: the difference posts to adjustments.
    adj0 = balance(w, stock.ADJUST)
    a = stock.adjust(
        w["ledger"],
        stockroom_id=w["shop"],
        part_id=w["part"],
        counted=Decimal(5),
        reason="Cycle count",
        actor="test",
    )
    assert a.value == Decimal("-4.25")
    assert balance(w, stock.ADJUST) - adj0 == Decimal("4.25")
    assert (
        stock.adjust(
            w["ledger"],
            stockroom_id=w["shop"],
            part_id=w["part"],
            counted=Decimal(5),
            reason="Recount",
        )
        is None
    )

    # The subledger equals the inventory account's movement since the first count.
    assert balance(w, stock.INVENTORY) - inv0 == q(
        w, "SELECT sum(value) FROM supply.movement WHERE part_id = :p", p=w["part"]
    )


def test_movements_are_append_only(world):
    with pytest.raises(DBAPIError), world["plain"].begin() as c:
        c.execute(
            text("UPDATE supply.movement SET quantity = 1 WHERE part_id = :p"), {"p": world["part"]}
        )


def test_levels_set_the_state_and_the_reorder_suggestion(world):
    with Session(world["plain"]) as s:
        rows = [r for r in stock.stock(s, [world["property"]]) if r["part_id"] == world["part"]]
    shop = next(r for r in rows if r["stockroom_id"] == world["shop"])
    assert shop["on_hand"] == Decimal(5) and shop["state"] == "ok"
    low = shop | {"on_hand": Decimal(3)}
    assert stock.state(low) == "reorder" and stock.suggest(low) == Decimal(9)
    assert stock.state(shop | {"on_hand": Decimal(1)}) == "short"
    assert stock.state(shop | {"on_hand": Decimal(13)}) == "over"
    with pytest.raises(DBAPIError, match="bin_check"), Session(world["plain"]) as s:
        stock.set_bin(
            s,
            stockroom_id=world["shop"],
            part_id=world["part"],
            min_qty=Decimal(5),
            reorder_point=Decimal(2),
            max_qty=Decimal(1),
        )


def test_parts_is_in_the_catalog_and_the_technician_role(world):
    assert q(world, "SELECT status FROM access.feature WHERE key = 'service.parts'") == "live"
    assert q(
        world,
        "SELECT g.can_add FROM access.grant g JOIN access.role r ON r.id = g.role_id "
        "WHERE r.key = 'maintenance_tech' AND g.feature_key = 'service.parts'",
    )
