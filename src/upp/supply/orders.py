"""Purchase orders (decision 0049; F05.11; D02 v157 §16, §22; D17 v94 §14).

An order goes to a vendor from the register. When it is submitted its approval level is set
from the authority figures the platform holds as standards (D02 v157 §06 and §22):

- at or under the maintenance technician's figure it is within authority and approved;
- at or under the General Manager's figure, or the on-call emergency figure for an emergency
  order, it waits for the General Manager;
- above that it waits for the Principal, before it is placed: "Spending above the General
  Manager's authority requires the Principal's approval before purchase is made, not after"
  (D17 v94 §14).

Receiving puts stocked lines into their stockroom as receipt movements and expenses the
others, crediting Received not invoiced. The vendor's invoice is matched three ways, order,
receipt and invoice: this is the receipt of the invoice, and nothing posts. A variance
waits until someone with the authority accepts it with a reason. The invoice then follows
the owner's payables sequence (2026-12-08) in accounts payable: approval of the invoice,
entry (enter_invoice posts Received not invoiced to Vendor payables), request for payment,
approval of payment, payment issued, invoice marked paid. Every
invoice is recorded as sent to accounting the moment it is entered (D17 v94 §14: "All
invoices route to the central accounting lead the same day received").

Rulings held for the owner's veto (decision 0049):
- The approval figures are the per-incident authority figures already held as standards.
- No one approves an order they requested.
- An invoice matches when it equals the value received to the cent.
- An accepted variance posts to Inventory adjustments.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.governance.standards import standard_at
from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, record_context, use_books
from upp.supply.stock import ADJUST, EXPENSE, INVENTORY, _begin, _insert, _row, _rows, _value, money

RECEIVED = "Received not invoiced"
PAYABLE = "Vendor payables"
LEVELS = ("within_authority", "general_manager", "principal")
LEVEL_WORDS = {
    "within_authority": "Within the technician's authority",
    "general_manager": "General Manager",
    "principal": "Principal",
}
STATUS_WORDS = {
    "draft": "Draft",
    "pending": "Waiting for approval",
    "approved": "Approved",
    "ordered": "Ordered",
    "received": "Received",
    "closed": "Closed",
    "declined": "Declined",
    "cancelled": "Cancelled",
}


class Refused(ValueError):
    """An order cannot take this step."""


@dataclass(frozen=True)
class Authority:
    technician: Decimal
    general_manager: Decimal
    emergency: Decimal
    citation: str


def authority(session: Session, on=None) -> Authority:
    tech = standard_at(session, "authority.maintenance_technician", on)
    gm = standard_at(session, "authority.general_manager", on)
    em = standard_at(session, "authority.on_call_emergency", on)
    return Authority(tech.amount, gm.amount, em.amount, gm.citation)


def level_for(total: Decimal, emergency: bool, a: Authority) -> tuple[str, str]:
    """The approval an order of this total needs, and the basis in words."""
    if total <= a.technician:
        return "within_authority", f"At or under ${a.technician:,.0f} ({a.citation})"
    ceiling = a.emergency if emergency else a.general_manager
    if total <= ceiling:
        kind = "emergency " if emergency else ""
        return (
            "general_manager",
            f"Within the General Manager's {kind}${ceiling:,.0f} ({a.citation})",
        )
    return (
        "principal",
        f"Above the General Manager's ${ceiling:,.0f}: the Principal approves before purchase "
        "(D17 v94 §14)",
    )


def holds(level_held: str, needed: str) -> bool:
    return LEVELS.index(level_held) >= LEVELS.index(needed)


# Building and approving --------------------------------------------------------------------


def create(
    session: Session,
    *,
    property_id,
    vendor_id,
    requested_by,
    issue_id=None,
    emergency: bool = False,
    needed_by=None,
    note: str | None = None,
) -> uuid.UUID:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('po-number:' || :p))"), {"p": str(property_id)}
    )
    code = _value(session, "SELECT shortcode FROM entity.entity WHERE id = :p", p=property_id)
    n = _value(
        session,
        "SELECT coalesce(max(split_part(number, '-', 3)::int), 0) + 1 FROM supply.purchase_order "
        "WHERE property_id = :p",
        p=property_id,
    )
    return _value(
        session,
        "INSERT INTO supply.purchase_order (property_id, number, vendor_id, issue_id, emergency, "
        "needed_by, note, requested_by) VALUES (:p, :n, :v, :i, :e, :nb, :note, :r) RETURNING id",
        p=property_id,
        n=f"PO-{code}-{n:04d}",
        v=vendor_id,
        i=issue_id,
        e=emergency,
        nb=needed_by,
        note=(note or "").strip() or None,
        r=requested_by,
    )


def add_line(
    session: Session,
    po_id,
    *,
    quantity: Decimal,
    unit_cost: Decimal,
    part_id=None,
    stockroom_id=None,
    description: str | None = None,
) -> uuid.UUID:
    if part_id and not description:
        description = _value(session, "SELECT name FROM supply.part WHERE id = :p", p=part_id)
    pos = _value(
        session,
        "SELECT coalesce(max(position), 0) + 1 FROM supply.po_line WHERE po_id = :o",
        o=po_id,
    )
    return _value(
        session,
        "INSERT INTO supply.po_line (po_id, position, part_id, stockroom_id, description, "
        "quantity, unit_cost) VALUES (:o, :pos, :p, :r, :d, :q, :c) RETURNING id",
        o=po_id,
        pos=pos,
        p=part_id,
        r=stockroom_id,
        d=(description or "").strip(),
        q=quantity,
        c=unit_cost,
    )


def order(session: Session, po_id) -> dict:
    o = _row(
        session,
        "SELECT o.*, e.shortcode, e.display_name AS property, vp.organization_name AS vendor, "
        "v.phone AS vendor_phone, v.email AS vendor_email, "
        "concat_ws(' ', rp.given_name, rp.family_name) AS requester, i.summary AS request "
        "FROM supply.purchase_order o JOIN entity.entity e ON e.id = o.property_id "
        "JOIN service.vendor v ON v.id = o.vendor_id JOIN identity.party vp ON vp.id = v.party_id "
        "LEFT JOIN identity.party rp ON rp.id = o.requested_by "
        "LEFT JOIN service.service_issue i ON i.id = o.issue_id WHERE o.id = :o",
        o=po_id,
    )
    if o is None:
        raise Refused("No such order.")
    return o


def lines(session, po_id) -> list[dict]:
    rows = _rows(
        session,
        "SELECT l.*, p.sku, p.unit, r.name AS stockroom, coalesce((SELECT sum(rl.quantity) "
        "FROM supply.receipt_line rl WHERE rl.po_line_id = l.id), 0) AS received "
        "FROM supply.po_line l LEFT JOIN supply.part p ON p.id = l.part_id "
        "LEFT JOIN supply.stockroom r ON r.id = l.stockroom_id WHERE l.po_id = :o "
        "ORDER BY l.position",
        o=po_id,
    )
    for r in rows:
        r["amount"] = money(r["quantity"] * r["unit_cost"])
        r["open"] = r["quantity"] - r["received"]
    return rows


def submit(session: Session, po_id) -> str:
    """Total the order and set the approval it needs. Returns the level."""
    o = order(session, po_id)
    if o["status"] != "draft":
        raise Refused("Only a draft is submitted.")
    ls = lines(session, po_id)
    if not ls:
        raise Refused("An order needs at least one line.")
    total = sum((r["amount"] for r in ls), Decimal(0))
    level, basis = level_for(total, o["emergency"], authority(session))
    approved = level == "within_authority"
    session.execute(
        text(
            "UPDATE supply.purchase_order SET total = :t, approval_level = :l, approval_basis = "
            ":b, status = :s, submitted_at = clock_timestamp(), approved_at = CASE WHEN :a "
            "THEN clock_timestamp() END WHERE id = :o"
        ),
        {
            "t": total,
            "l": level,
            "b": basis,
            "s": "approved" if approved else "pending",
            "a": approved,
            "o": po_id,
        },
    )
    return level


def decide(
    session: Session, po_id, *, by_party, level_held: str, approve: bool, note: str | None = None
) -> None:
    """Approve or decline an order waiting for approval. The approver holds at least the
    level it needs and did not request it."""
    o = order(session, po_id)
    if o["status"] != "pending":
        raise Refused("This order is not waiting for approval.")
    if o["requested_by"] == by_party:
        raise Refused("No one approves an order they requested.")
    if not holds(level_held, o["approval_level"]):
        raise Refused(f"This order needs the {LEVEL_WORDS[o['approval_level']]}.")
    if not approve and len((note or "").strip()) < 3:
        raise Refused("Say why it is declined.")
    session.execute(
        text(
            "INSERT INTO supply.po_approval (po_id, level, decision, by_party, note) "
            "VALUES (:o, :l, :d, :b, :n)"
        ),
        {
            "o": po_id,
            "l": o["approval_level"],
            "d": "approved" if approve else "declined",
            "b": by_party,
            "n": (note or "").strip() or None,
        },
    )
    session.execute(
        text(
            "UPDATE supply.purchase_order SET status = :s, approved_at = CASE WHEN :a THEN "
            "clock_timestamp() END WHERE id = :o"
        ),
        {"s": "approved" if approve else "declined", "a": approve, "o": po_id},
    )


def place(session: Session, po_id) -> None:
    """The order is sent to the vendor."""
    if order(session, po_id)["status"] != "approved":
        raise Refused("Only an approved order is placed.")
    session.execute(
        text(
            "UPDATE supply.purchase_order SET status = 'ordered', ordered_at = clock_timestamp() "
            "WHERE id = :o"
        ),
        {"o": po_id},
    )


def cancel(session: Session, po_id, why: str) -> None:
    o = order(session, po_id)
    if o["status"] not in ("draft", "pending", "approved", "ordered"):
        raise Refused("This order can no longer be cancelled.")
    if len((why or "").strip()) < 3:
        raise Refused("Say why it is cancelled.")
    if _value(session, "SELECT 1 FROM supply.receipt WHERE po_id = :o LIMIT 1", o=po_id):
        raise Refused("Parts have arrived on this order; close it instead.")
    session.execute(
        text(
            "UPDATE supply.purchase_order SET status = 'cancelled', cancelled_at = "
            "clock_timestamp(), cancelled_why = :w WHERE id = :o"
        ),
        {"w": why.strip(), "o": po_id},
    )


# Receiving and invoices (post to the ledger) -----------------------------------------------


def _post(s, property_id, credit: str, debits: list[tuple[str, Decimal]], narration: str) -> int:
    books = use_books(s, property_id)
    for label in [credit] + [d for d, _ in debits]:
        if label in (INVENTORY, EXPENSE, ADJUST, RECEIVED, PAYABLE):
            ensure_account(s, books, label)
    t = draft(
        s,
        JournalEntry,
        books[credit],
        [(books[d], v) for d, v in debits if v > 0],
        narration=narration,
        credited=True,
    )
    record_context(s, t.id, "payables", property_id=property_id)
    t.post(s)
    return t.id


def receive(
    engine: Engine,
    po_id,
    received: dict,
    *,
    packing_slip: str | None = None,
    by_party=None,
    actor: str | None = None,
) -> uuid.UUID:
    """What arrived, by order line: {po_line_id: quantity}. Stocked lines enter their
    stockroom at the order's cost; described lines are expensed to repairs and maintenance.
    One posting credits Received not invoiced."""
    received = {k: Decimal(v) for k, v in received.items() if Decimal(v) > 0}
    if not received:
        raise Refused("Say what arrived.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        o = order(conn, po_id)
        if o["status"] != "ordered":
            raise Refused("Only an order that was placed is received.")
        by_line = {r["id"]: r for r in lines(conn, po_id)}
        rid = _value(
            conn,
            "INSERT INTO supply.receipt (po_id, packing_slip, by_party) VALUES (:o, :s, :b) "
            "RETURNING id",
            o=po_id,
            s=(packing_slip or "").strip() or None,
            b=by_party,
        )
        stocked = expensed = Decimal(0)
        for line_id, qty in received.items():
            ln = by_line.get(line_id) or by_line.get(uuid.UUID(str(line_id)))
            if ln is None:
                raise Refused("That line is not on this order.")
            value = money(qty * ln["unit_cost"])
            mid = None
            if ln["part_id"]:
                mid = _insert(
                    conn,
                    stockroom_id=ln["stockroom_id"],
                    part_id=ln["part_id"],
                    kind="receipt",
                    quantity=qty,
                    unit_cost=ln["unit_cost"],
                    value=value,
                    reason=f"{o['number']}",
                    by_party=by_party,
                )
                stocked += value
            else:
                expensed += value
            conn.execute(
                text(
                    "INSERT INTO supply.receipt_line (receipt_id, po_line_id, quantity, value, "
                    "movement_id) VALUES (:r, :l, :q, :v, :m)"
                ),
                {"r": rid, "l": ln["id"], "q": qty, "v": value, "m": mid},
            )
        total = stocked + expensed
        tx = None
        if total > 0:
            tx = _post(
                s,
                o["property_id"],
                RECEIVED,
                [(INVENTORY, stocked), (EXPENSE, expensed)],
                f"Received on {o['number']} from {o['vendor']}",
            )
        conn.execute(
            text("UPDATE supply.receipt SET value = :v, transaction_id = :t WHERE id = :r"),
            {"v": total, "t": tx, "r": rid},
        )
        remaining = _value(
            conn,
            "SELECT count(*) FROM supply.po_line l WHERE l.po_id = :o AND l.quantity > "
            "coalesce((SELECT sum(rl.quantity) FROM supply.receipt_line rl "
            "WHERE rl.po_line_id = l.id), 0)",
            o=po_id,
        )
        if not remaining:
            conn.execute(
                text("UPDATE supply.purchase_order SET status = 'received' WHERE id = :o"),
                {"o": po_id},
            )
        return rid


def received_value(conn, po_id) -> Decimal:
    return Decimal(
        _value(conn, "SELECT coalesce(sum(value), 0) FROM supply.receipt WHERE po_id = :o", o=po_id)
    )


def invoiced_value(conn, po_id) -> Decimal:
    return Decimal(
        _value(
            conn,
            "SELECT coalesce(sum(amount), 0) FROM supply.vendor_invoice WHERE po_id = :o "
            "AND (match = 'matched' OR accepted_at IS NOT NULL)",
            o=po_id,
        )
    )


def _settle(s, o: dict, amount: Decimal, against: Decimal, number: str) -> int | None:
    """Move `against` out of Received not invoiced and `amount` into Vendor payables, any
    difference to inventory adjustments."""
    tx = None
    if amount > 0:
        debits = [(RECEIVED, min(amount, against))]
        if amount > against:
            debits.append((ADJUST, amount - against))
        tx = _post(
            s,
            o["property_id"],
            PAYABLE,
            debits,
            f"Invoice {number} from {o['vendor']} on {o['number']}",
        )
    if against > amount:
        _post(
            s,
            o["property_id"],
            ADJUST,
            [(RECEIVED, against - amount)],
            f"Invoice {number} under the value received on {o['number']}",
        )
    return tx


def record_invoice(
    engine: Engine,
    po_id,
    *,
    invoice_number: str,
    invoice_date,
    amount: Decimal,
    actor: str | None = None,
    by_party=None,
) -> dict:
    """Receipt of the invoice and the three-way match. The invoice is set against what has
    been received and not yet invoiced; it matches when the two are equal to the cent.
    Nothing posts here: the invoice goes on to approval and entry in accounts payable (the
    owner's payables sequence, 2026-12-08), whose entry step calls enter_invoice."""
    if amount < 0 or not (invoice_number or "").strip():
        raise Refused("An invoice has a number and an amount.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        o = order(conn, po_id)
        if o["status"] not in ("ordered", "received"):
            raise Refused("Invoices are matched to orders that were placed.")
        open_value = received_value(conn, po_id) - invoiced_value(conn, po_id)
        variance = money(amount - open_value)
        match = "matched" if variance == 0 else "variance"
        iid = _value(
            conn,
            "INSERT INTO supply.vendor_invoice (po_id, invoice_number, invoice_date, amount, "
            "ordered_value, received_value, variance, match) VALUES (:o, :n, "
            ":d, :a, :ov, :rv, :v, :m) RETURNING id",
            o=po_id,
            n=invoice_number.strip(),
            d=invoice_date,
            a=amount,
            ov=o["total"],
            rv=open_value,
            v=variance,
            m=match,
        )
        bill_id = None
        if match == "matched":
            # Stage 1 of accounts payable: the matched invoice is received there at once.
            from upp.payables.service import bill_from_po_invoice

            bill_id = bill_from_po_invoice(conn, iid, received_by=by_party)
        _close_if_done(conn, po_id)
        return {"id": iid, "match": match, "variance": variance, "bill_id": bill_id}


def accept_variance(
    engine: Engine, invoice_id, *, by_party, why: str, actor: str | None = None
) -> None:
    if len((why or "").strip()) < 3:
        raise Refused("Say why the difference is accepted.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        inv = _row(
            conn, "SELECT * FROM supply.vendor_invoice WHERE id = :i FOR UPDATE", i=invoice_id
        )
        if inv is None or inv["match"] != "variance" or inv["accepted_at"]:
            raise Refused("This invoice is not waiting on a difference.")
        conn.execute(
            text(
                "UPDATE supply.vendor_invoice SET accepted_at = clock_timestamp(), accepted_by "
                "= :b, accepted_why = :w WHERE id = :i"
            ),
            {"b": by_party, "w": why.strip(), "i": invoice_id},
        )
        # Accepted, the invoice is received in accounts payable (stage 1).
        from upp.payables.service import bill_from_po_invoice

        bill_from_po_invoice(conn, invoice_id, received_by=by_party)
        _close_if_done(conn, inv["po_id"])


def enter_invoice(s: Session, invoice_id) -> int | None:
    """The entry of a purchase order's invoice, called by accounts payable inside its own unit
    of work once the invoice is approved: Received not invoiced is relieved by the value the
    invoice was matched against, Vendor payables credited with the invoice, any accepted
    difference to Inventory adjustments. Entered once; returns the transaction."""
    conn = s.connection()
    inv = _row(conn, "SELECT * FROM supply.vendor_invoice WHERE id = :i FOR UPDATE", i=invoice_id)
    if inv is None:
        raise Refused("No such vendor invoice.")
    if inv["match"] == "variance" and not inv["accepted_at"]:
        raise Refused("The difference on this invoice has not been accepted.")
    if inv["transaction_id"] is not None:
        raise Refused("This invoice is already entered.")
    o = order(conn, inv["po_id"])
    tx = _settle(s, o, inv["amount"], inv["received_value"], inv["invoice_number"])
    conn.execute(
        text("UPDATE supply.vendor_invoice SET transaction_id = :t WHERE id = :i"),
        {"t": tx, "i": invoice_id},
    )
    return tx


def _close_if_done(conn, po_id) -> None:
    """A fully received order whose receipts are all invoiced is closed."""
    o = order(conn, po_id)
    if o["status"] == "received" and invoiced_value(conn, po_id) >= received_value(conn, po_id):
        pending = _value(
            conn,
            "SELECT count(*) FROM supply.vendor_invoice WHERE po_id = :o AND match = 'variance' "
            "AND accepted_at IS NULL",
            o=po_id,
        )
        if not pending:
            conn.execute(
                text(
                    "UPDATE supply.purchase_order SET status = 'closed', closed_at = "
                    "clock_timestamp() WHERE id = :o"
                ),
                {"o": po_id},
            )


def orders(session: Session, property_ids: list, statuses: tuple | None = None) -> list[dict]:
    sql = (
        "SELECT o.id, o.number, o.status, o.total, o.emergency, o.approval_level, o.needed_by, "
        "o.created_at, o.submitted_at, o.ordered_at, e.shortcode, vp.organization_name AS vendor, "
        "concat_ws(' ', rp.given_name, rp.family_name) AS requester, "
        "(SELECT count(*) FROM supply.po_line l WHERE l.po_id = o.id) AS lines, "
        "(SELECT coalesce(sum(value), 0) FROM supply.receipt r WHERE r.po_id = o.id) AS received, "
        "(SELECT count(*) FROM supply.vendor_invoice vi WHERE vi.po_id = o.id AND vi.match = "
        "'variance' AND vi.accepted_at IS NULL) AS variances "
        "FROM supply.purchase_order o JOIN entity.entity e ON e.id = o.property_id "
        "JOIN service.vendor v ON v.id = o.vendor_id JOIN identity.party vp ON vp.id = v.party_id "
        "LEFT JOIN identity.party rp ON rp.id = o.requested_by WHERE o.property_id = ANY(:p)"
    )
    params: dict = {"p": property_ids}
    if statuses:
        sql += " AND o.status = ANY(:s)"
        params["s"] = list(statuses)
    rows = _rows(session, sql + " ORDER BY o.created_at DESC", **params)
    for r in rows:
        r["status_words"] = STATUS_WORDS[r["status"]]
    return rows
