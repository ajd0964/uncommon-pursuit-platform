"""Purchase orders (decision 0049, migration 0044): approval from the authority figures,
placing, receiving into stock, the three-way match of order, receipt and invoice, and the
postings each step makes. Synthetic communities only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine, unit_of_work
from upp.supply import orders
from upp.web.demo import build

DB = "upp_test_orders"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    built = build(plain, ledger)
    with plain.connect() as c:
        ids = c.execute(
            text(
                "SELECT (SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = "
                "v.party_id WHERE p.organization_name = 'Demo Plumbing Co.') AS vendor, "
                "(SELECT id FROM supply.part WHERE sku = 'PLB-FLP-2') AS flapper, "
                "(SELECT id FROM supply.stockroom WHERE name = 'Maintenance Shop') AS shop, "
                "(SELECT id FROM identity.party WHERE given_name = 'Jordan' AND family_name = "
                "'Reyes') AS jordan, "
                "(SELECT id FROM identity.party WHERE given_name = 'Casey' AND family_name = "
                "'Lund') AS casey"
            )
        ).one()
    yield {"plain": plain, "ledger": ledger, "property": built["property"], **ids._asdict()}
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


def draft(world, lines, emergency=False):
    with Session(world["plain"]) as s:
        po = orders.create(
            s,
            property_id=world["property"],
            vendor_id=world["vendor"],
            requested_by=world["casey"],
            emergency=emergency,
        )
        for qty, cost, stocked in lines:
            if stocked:
                orders.add_line(
                    s,
                    po,
                    part_id=world["flapper"],
                    stockroom_id=world["shop"],
                    quantity=Decimal(qty),
                    unit_cost=Decimal(cost),
                )
            else:
                orders.add_line(
                    s,
                    po,
                    description="Shut-off valve rebuild kit",
                    quantity=Decimal(qty),
                    unit_cost=Decimal(cost),
                )
        level = orders.submit(s, po)
        s.commit()
    return po, level


def test_the_approval_level_follows_the_authority_figures(world):
    with Session(world["plain"]) as s:
        a = orders.authority(s)
    assert (a.technician, a.general_manager, a.emergency) == (250, 500, 1000)
    assert orders.level_for(Decimal("250"), False, a)[0] == "within_authority"
    assert orders.level_for(Decimal("480"), False, a)[0] == "general_manager"
    assert orders.level_for(Decimal("800"), False, a)[0] == "principal"
    assert orders.level_for(Decimal("800"), True, a)[0] == "general_manager"
    assert "D17 v94 §14" in orders.level_for(Decimal("1200"), True, a)[1]

    small, level = draft(world, [(10, "6.25", True)])
    assert level == "within_authority"
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=small) == "approved"
    assert q(world, "SELECT number FROM supply.purchase_order WHERE id = :o", o=small).startswith(
        "PO-KBX-"
    )


def test_an_order_above_the_managers_authority_waits_for_the_principal(world):
    big, level = draft(world, [(1, "900.00", False)])
    assert level == "principal"
    with Session(world["plain"]) as s:
        with pytest.raises(orders.Refused, match="Principal"):
            orders.decide(
                s, big, by_party=world["jordan"], level_held="general_manager", approve=True
            )
        with pytest.raises(orders.Refused, match="requested"):
            orders.decide(s, big, by_party=world["casey"], level_held="principal", approve=True)
        with pytest.raises(orders.Refused, match="approved"):
            orders.place(s, big)
        orders.decide(
            s,
            big,
            by_party=world["jordan"],
            level_held="principal",
            approve=False,
            note="Rebuild in house",
        )
        s.commit()
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=big) == "declined"
    # Lines are frozen once the order is submitted.
    with pytest.raises(DBAPIError, match="draft"), world["plain"].begin() as c:
        c.execute(text("UPDATE supply.po_line SET quantity = 2 WHERE po_id = :o"), {"o": big})


def test_receiving_stocks_and_posts_and_the_invoice_matches_three_ways(world):
    po, level = draft(world, [(10, "6.25", True), (1, "320.00", False)])
    assert level == "general_manager"
    with Session(world["plain"]) as s:
        orders.decide(s, po, by_party=world["jordan"], level_held="general_manager", approve=True)
        orders.place(s, po)
        ls = orders.lines(s, po)
        s.commit()
    inv0, rm0, rni0 = (
        balance(world, n)
        for n in (
            "Parts and supplies inventory",
            "Repairs and maintenance",
            "Received not invoiced",
        )
    )
    stocked = next(r for r in ls if r["part_id"])
    other = next(r for r in ls if not r["part_id"])
    orders.receive(
        world["ledger"],
        po,
        {stocked["id"]: Decimal(6)},
        packing_slip="PS-1",
        by_party=world["casey"],
        actor="test",
    )
    assert balance(world, "Parts and supplies inventory") - inv0 == Decimal("37.50")
    assert balance(world, "Received not invoiced") - rni0 == Decimal("-37.50")
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=po) == "ordered"
    with pytest.raises(DBAPIError, match="more received than ordered"):
        orders.receive(world["ledger"], po, {stocked["id"]: Decimal(5)})
    orders.receive(
        world["ledger"], po, {stocked["id"]: Decimal(4), other["id"]: Decimal(1)}, actor="test"
    )
    assert balance(world, "Repairs and maintenance") - rm0 == Decimal("320.00")
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=po) == "received"

    # An invoice $4.00 over what was received waits; accepted, it closes the order.
    r = orders.record_invoice(
        world["ledger"],
        po,
        invoice_number="INV-881",
        invoice_date=date(2026, 12, 8),
        amount=Decimal("386.50"),
    )
    assert r["match"] == "variance" and r["variance"] == Decimal("4.00")
    vip0 = balance(world, "Vendor payables")
    # Entry waits for the difference to be accepted.
    with pytest.raises(orders.Refused), unit_of_work(world["ledger"]) as s:
        orders.enter_invoice(s, r["id"])
    orders.accept_variance(
        world["ledger"], r["id"], by_party=world["jordan"], why="Freight not on the quote"
    )
    # Receipt and match post nothing; accounts payable enters the invoice once approved.
    assert balance(world, "Vendor payables") == vip0
    with unit_of_work(world["ledger"]) as s:
        orders.enter_invoice(s, r["id"])
    assert balance(world, "Vendor payables") - vip0 == Decimal("-386.50")
    assert balance(world, "Received not invoiced") == rni0
    with pytest.raises(orders.Refused), unit_of_work(world["ledger"]) as s:  # entered once
        orders.enter_invoice(s, r["id"])
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=po) == "closed"
    assert q(
        world,
        "SELECT sent_to_accounting_at IS NOT NULL FROM supply.vendor_invoice WHERE id = :i",
        i=r["id"],
    )


def test_a_matching_invoice_waits_for_payables_to_enter_it(world):
    po, _ = draft(world, [(4, "6.25", True)])
    with Session(world["plain"]) as s:
        orders.place(s, po)
        line = orders.lines(s, po)[0]
        s.commit()
    orders.receive(world["ledger"], po, {line["id"]: Decimal(4)})
    before = balance(world, "Vendor payables")
    r = orders.record_invoice(
        world["ledger"],
        po,
        invoice_number="INV-900",
        invoice_date=date(2026, 12, 8),
        amount=Decimal("25.00"),
    )
    assert r["match"] == "matched"
    assert balance(world, "Vendor payables") == before
    with unit_of_work(world["ledger"]) as s:
        orders.enter_invoice(s, r["id"])
    assert balance(world, "Vendor payables") - before == Decimal("-25.00")
    assert q(world, "SELECT status FROM supply.purchase_order WHERE id = :o", o=po) == "closed"


def test_a_matched_invoice_is_received_in_payables_and_entered_there(world):
    """Decision 0050: the matched invoice becomes stage 1 of accounts payable; approval and
    entry there post through enter_invoice, once."""
    from upp.payables import service as ap

    po, _ = draft(world, [(2, "6.25", True)])
    with Session(world["plain"]) as s:
        orders.place(s, po)
        line = orders.lines(s, po)[0]
        s.commit()
    orders.receive(world["ledger"], po, {line["id"]: Decimal(2)})
    before = balance(world, "Vendor payables")
    r = orders.record_invoice(
        world["ledger"],
        po,
        invoice_number="INV-950",
        invoice_date=date(2026, 12, 8),
        amount=Decimal("12.50"),
    )
    bill = r["bill_id"]
    assert bill is not None
    assert q(world, "SELECT status::text FROM payables.bill WHERE id = :b", b=bill) == "received"
    assert q(world, "SELECT po_invoice_id FROM payables.bill WHERE id = :b", b=bill) == r["id"]
    assert (
        q(world, "SELECT received_by_party FROM payables.bill WHERE id = :b", b=bill)
        == (world["casey"])
    )
    ap.approve_invoice(
        world["ledger"], bill, by_party=world["jordan"], is_principal=False, today=date.today()
    )
    ap.enter_invoice(world["ledger"], bill, lines=[], by_party=world["jordan"])
    assert balance(world, "Vendor payables") - before == Decimal("-12.50")
    assert q(world, "SELECT status::text FROM payables.bill WHERE id = :b", b=bill) == "entered"
    assert q(
        world,
        "SELECT transaction_id IS NOT NULL FROM supply.vendor_invoice WHERE id = :i",
        i=r["id"],
    )
    with pytest.raises(DBAPIError, match="unique|duplicate"), world["plain"].begin() as c:
        c.execute(
            text(
                "INSERT INTO payables.bill (property_id, vendor_id, number, bill_date, "
                "received_on, due_on, amount, po_invoice_id, received_by_party) SELECT "
                "property_id, vendor_id, number || '-B', bill_date, received_on, due_on, amount, "
                "po_invoice_id, received_by_party FROM payables.bill WHERE id = :b"
            ),
            {"b": bill},
        )
