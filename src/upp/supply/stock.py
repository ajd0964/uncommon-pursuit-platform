"""Parts inventory (decision 0046; F05.11; D02 v157 §04, §16).

Stock is kept by stockroom and part, at the weighted average cost of what is on hand. Every
change is one append-only movement. A movement that changes the books posts in the same
database transaction, through the ledger's unit of work:

- opening count: Dr Parts and supplies inventory, Cr Retained earnings adjustments
  (decision 0083);
- issue to a service request: Dr Repairs and maintenance, Cr Parts and supplies inventory;
- return from a request: the reverse, at the cost it left at;
- count adjustment: Parts and supplies inventory against Inventory adjustments;
- transfer between stockrooms of one property: no posting; the value moves with the parts.

Receipts arrive with purchase orders (the next decision).

Rulings held for the owner's veto (decision 0046):
- Weighted average cost per stockroom and part.
- The opening count is credited to retained earnings adjustments (decision 0083, replacing
  owner equity): stock bought before the platform was expensed in earlier periods, so
  finding it corrects those periods' earnings; it is not a contribution by the owners.
- A part issued to a request that names a piece of equipment is costed to that piece.
- A reorder suggestion fills the bin back to its maximum.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, record_context, use_books

CATEGORIES = (
    ("hvac", "Heating and Cooling"),
    ("filters", "Filters"),
    ("plumbing", "Plumbing"),
    ("electrical", "Electrical"),
    ("appliance", "Appliance"),
    ("hardware", "Hardware"),
    ("paint", "Paint"),
    ("grounds", "Grounds"),
    ("pool", "Pool"),
    ("safety", "Safety"),
    ("janitorial", "Janitorial"),
    ("other", "Other"),
)
UNITS = ("each", "pair", "box", "case", "foot", "gallon", "pound", "roll", "set")
STOCKROOM_KINDS = (
    ("shop", "Shop"),
    ("warehouse", "Warehouse"),
    ("truck", "Truck"),
    ("closet", "Closet"),
)
CENT = Decimal("0.01")
INVENTORY = "Parts and supplies inventory"
EXPENSE = "Repairs and maintenance"
ADJUST = "Inventory adjustments"


class NotEnough(ValueError):
    """More asked of a stock line than it holds."""


def _rows(conn, sql: str, **params) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _row(conn, sql: str, **params) -> dict | None:
    r = conn.execute(text(sql), params).mappings().one_or_none()
    return dict(r) if r else None


def _value(conn, sql: str, **params):
    return conn.execute(text(sql), params).scalar()


def money(v: Decimal) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


# The catalog -------------------------------------------------------------------------------


def add_stockroom(session: Session, *, property_id, name: str, kind: str = "shop") -> uuid.UUID:
    return _value(
        session,
        "INSERT INTO supply.stockroom (property_id, name, kind) VALUES (:p, :n, :k) RETURNING id",
        p=property_id,
        n=name.strip(),
        k=kind,
    )


def add_part(
    session: Session,
    *,
    property_id,
    sku: str,
    name: str,
    category: str,
    unit: str = "each",
    make: str | None = None,
    part_number: str | None = None,
    preferred_vendor_id=None,
    fits_kind: str | None = None,
) -> uuid.UUID:
    return _value(
        session,
        "INSERT INTO supply.part (property_id, sku, name, unit, category, make, part_number, "
        "preferred_vendor_id, fits_kind) VALUES (:p, :s, :n, :u, :c, :mk, :pn, :v, :fk) "
        "RETURNING id",
        p=property_id,
        s=sku.strip(),
        n=name.strip(),
        u=unit,
        c=category,
        mk=(make or "").strip() or None,
        pn=(part_number or "").strip() or None,
        v=preferred_vendor_id,
        fk=fits_kind or None,
    )


def set_bin(
    session: Session,
    *,
    stockroom_id,
    part_id,
    label: str | None = None,
    min_qty: Decimal = Decimal(0),
    reorder_point: Decimal = Decimal(0),
    max_qty: Decimal = Decimal(0),
) -> uuid.UUID:
    return _value(
        session,
        "INSERT INTO supply.bin (stockroom_id, part_id, label, min_qty, reorder_point, max_qty) "
        "VALUES (:r, :p, :l, :mn, :rp, :mx) ON CONFLICT (stockroom_id, part_id) DO UPDATE SET "
        "label = EXCLUDED.label, min_qty = EXCLUDED.min_qty, reorder_point = "
        "EXCLUDED.reorder_point, max_qty = EXCLUDED.max_qty RETURNING id",
        r=stockroom_id,
        p=part_id,
        l=(label or "").strip() or None,
        mn=min_qty,
        rp=reorder_point,
        mx=max_qty,
    )


# Reading stock -----------------------------------------------------------------------------

STOCK_SQL = """
SELECT p.id AS part_id, p.sku, p.name, p.unit, p.category, p.make, p.part_number,
       p.fits_kind, p.property_id, e.shortcode, r.id AS stockroom_id, r.name AS stockroom,
       b.label AS bin, b.min_qty, b.reorder_point, b.max_qty,
       coalesce(oh.quantity, 0) AS on_hand, coalesce(oh.value, 0) AS value,
       coalesce(oh.average_cost, 0) AS average_cost, oh.last_moved,
       (SELECT m.unit_cost FROM supply.movement m WHERE m.stockroom_id = r.id
           AND m.part_id = p.id ORDER BY m.at DESC LIMIT 1) AS last_cost,
       v.id AS vendor_id, vp.organization_name AS vendor, v.phone AS vendor_phone,
       v.email AS vendor_email
  FROM supply.part p
  JOIN entity.entity e ON e.id = p.property_id
  JOIN supply.stockroom r ON r.property_id = p.property_id AND r.retired_at IS NULL
  LEFT JOIN supply.bin b ON b.stockroom_id = r.id AND b.part_id = p.id
  LEFT JOIN supply.on_hand oh ON oh.stockroom_id = r.id AND oh.part_id = p.id
  LEFT JOIN service.vendor v ON v.id = p.preferred_vendor_id
  LEFT JOIN identity.party vp ON vp.id = v.party_id
 WHERE p.property_id = ANY(:p) AND p.retired_at IS NULL
   AND (b.id IS NOT NULL OR oh.quantity IS NOT NULL)
"""


def state(r: dict) -> str:
    """out (none on hand), short (below the minimum), reorder (at or below the reorder
    point), over (above the maximum) or ok."""
    q = r["on_hand"]
    if q <= 0:
        return "out"
    if r["min_qty"] is not None and r["min_qty"] > 0 and q < r["min_qty"]:
        return "short"
    if r["reorder_point"] is not None and r["reorder_point"] > 0 and q <= r["reorder_point"]:
        return "reorder"
    if r["max_qty"] is not None and r["max_qty"] > 0 and q > r["max_qty"]:
        return "over"
    return "ok"


def suggest(r: dict) -> Decimal:
    """How many to order: back up to the maximum, in whole units."""
    if state(r) not in ("out", "short", "reorder") or not r["max_qty"]:
        return Decimal(0)
    return Decimal(math.ceil(r["max_qty"] - r["on_hand"]))


def stock(session: Session, property_ids: list) -> list[dict]:
    rows = _rows(session, STOCK_SQL + " ORDER BY p.category, p.name, r.name", p=property_ids)
    for r in rows:
        r["state"] = state(r)
        r["suggest"] = suggest(r)
    return rows


def line(conn, stockroom_id, part_id) -> dict:
    return _row(
        conn,
        "SELECT coalesce(sum(quantity), 0) AS quantity, coalesce(sum(value), 0) AS value "
        "FROM supply.movement WHERE stockroom_id = :r AND part_id = :p",
        r=stockroom_id,
        p=part_id,
    )


def issued_to(session: Session, issue_id) -> list[dict]:
    """Parts on a request: what went out, what came back, at what cost."""
    return _rows(
        session,
        "SELECT m.id, m.kind, -m.quantity AS quantity, -m.value AS cost, m.unit_cost, m.at, "
        "p.sku, p.name, p.unit, r.name AS stockroom, m.stockroom_id, m.part_id "
        "FROM supply.movement m JOIN supply.part p ON p.id = m.part_id "
        "JOIN supply.stockroom r ON r.id = m.stockroom_id "
        "WHERE m.issue_id = :i ORDER BY m.at",
        i=issue_id,
    )


# Movements that post -----------------------------------------------------------------------


@dataclass(frozen=True)
class Moved:
    movement_id: uuid.UUID
    value: Decimal
    transaction_id: int | None


def _context(conn, stockroom_id, part_id) -> dict:
    c = _row(
        conn,
        "SELECT r.property_id, p.name, p.sku FROM supply.stockroom r JOIN supply.part p "
        "ON p.id = :p WHERE r.id = :r",
        r=stockroom_id,
        p=part_id,
    )
    if c is None:
        raise ValueError("No such stockroom or part.")
    return c


def _insert(conn, **m) -> uuid.UUID:
    return _value(
        conn,
        "INSERT INTO supply.movement (stockroom_id, part_id, kind, quantity, unit_cost, value, "
        "issue_id, equipment_id, transfer_id, reason, transaction_id, by_party, at) VALUES "
        "(:stockroom_id, :part_id, :kind, :quantity, :unit_cost, :value, :issue_id, "
        ":equipment_id, :transfer_id, :reason, :transaction_id, :by_party, "
        "coalesce(:at, clock_timestamp())) RETURNING id",
        **{
            "issue_id": None,
            "equipment_id": None,
            "transfer_id": None,
            "reason": None,
            "transaction_id": None,
            "by_party": None,
            "at": None,
        }
        | m,
    )


def _post(
    s,
    property_id,
    *,
    credit: str,
    debit: str,
    value: Decimal,
    narration: str,
    space_id=None,
    when: datetime | None = None,
) -> int:
    books = use_books(s, property_id)
    for label in (credit, debit):
        if label in (INVENTORY, EXPENSE, ADJUST, "Retained earnings adjustments"):
            ensure_account(s, books, label)
    t = draft(
        s,
        JournalEntry,
        books[credit],
        [(books[debit], value)],
        narration=narration,
        when=when,
        credited=True,
    )
    record_context(s, t.id, "inventory", property_id=property_id, space_id=space_id)
    t.post(s)
    return t.id


def _begin(s, actor: str | None):
    conn = s.connection()
    set_context(conn, actor=actor)
    return conn


def opening(
    engine: Engine,
    *,
    stockroom_id,
    part_id,
    quantity: Decimal,
    unit_cost: Decimal,
    by_party=None,
    actor: str | None = None,
) -> Moved:
    """The first count of a stock line, at what it cost."""
    if quantity <= 0 or unit_cost < 0:
        raise ValueError("An opening count is a positive quantity at a cost of zero or more.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        c = _context(conn, stockroom_id, part_id)
        if _value(
            conn,
            "SELECT 1 FROM supply.movement WHERE stockroom_id = :r AND part_id = :p LIMIT 1",
            r=stockroom_id,
            p=part_id,
        ):
            raise ValueError("This stock line already has its opening count.")
        value = money(quantity * unit_cost)
        tx = None
        if value > 0:
            tx = _post(
                s,
                c["property_id"],
                credit="Retained earnings adjustments",
                debit=INVENTORY,
                value=value,
                narration=f"Opening count: {c['name']}",
            )
        mid = _insert(
            conn,
            stockroom_id=stockroom_id,
            part_id=part_id,
            kind="opening",
            quantity=quantity,
            unit_cost=unit_cost,
            value=value,
            transaction_id=tx,
            by_party=by_party,
        )
        return Moved(mid, value, tx)


def issue(
    engine: Engine,
    *,
    stockroom_id,
    part_id,
    quantity: Decimal,
    issue_id,
    by_party=None,
    actor: str | None = None,
    at: datetime | None = None,
) -> Moved:
    """Parts out to a service request, at the stock line's average cost, expensed to repairs
    and maintenance. Costed to the request's equipment when it names one."""
    if quantity <= 0:
        raise ValueError("Issue a positive quantity.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        c = _context(conn, stockroom_id, part_id)
        req = _row(
            conn,
            "SELECT id, space_id, equipment_id, summary FROM service.service_issue "
            "WHERE id = :i AND property_id = :p",
            i=issue_id,
            p=c["property_id"],
        )
        if req is None:
            raise ValueError("No such request at this property.")
        have = line(conn, stockroom_id, part_id)
        if have["quantity"] < quantity:
            raise NotEnough(f"{have['quantity']:f} on hand")
        if have["quantity"] == quantity:
            value = money(have["value"])
        else:
            value = money(have["value"] / have["quantity"] * quantity)
        unit_cost = (value / quantity).quantize(Decimal("0.0001")) if quantity else Decimal(0)
        tx = None
        if value > 0:
            tx = _post(
                s,
                c["property_id"],
                credit=INVENTORY,
                debit=EXPENSE,
                value=value,
                narration=f"Parts to request: {quantity.normalize():f} {c['name']}",
                space_id=req["space_id"],
                when=at,
            )
        mid = _insert(
            conn,
            stockroom_id=stockroom_id,
            part_id=part_id,
            kind="issue",
            quantity=-quantity,
            unit_cost=unit_cost,
            value=-value,
            issue_id=issue_id,
            equipment_id=req["equipment_id"],
            transaction_id=tx,
            by_party=by_party,
            at=at,
        )
        return Moved(mid, value, tx)


def return_unused(
    engine: Engine,
    *,
    stockroom_id,
    part_id,
    quantity: Decimal,
    issue_id,
    by_party=None,
    actor: str | None = None,
) -> Moved:
    """Unused parts back from a request, at the cost they left at. No more comes back than
    went out to that request."""
    if quantity <= 0:
        raise ValueError("Return a positive quantity.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        c = _context(conn, stockroom_id, part_id)
        out = _row(
            conn,
            "SELECT -sum(quantity) AS quantity, -sum(value) AS value FROM supply.movement "
            "WHERE issue_id = :i AND stockroom_id = :r AND part_id = :p",
            i=issue_id,
            r=stockroom_id,
            p=part_id,
        )
        if not out or not out["quantity"] or out["quantity"] < quantity:
            raise NotEnough("No more comes back than went out to this request.")
        value = money(out["value"] / out["quantity"] * quantity)
        req = _row(
            conn,
            "SELECT space_id, equipment_id FROM service.service_issue WHERE id = :i",
            i=issue_id,
        )
        tx = None
        if value > 0:
            tx = _post(
                s,
                c["property_id"],
                credit=EXPENSE,
                debit=INVENTORY,
                value=value,
                narration=f"Parts returned from request: {c['name']}",
                space_id=req["space_id"],
            )
        mid = _insert(
            conn,
            stockroom_id=stockroom_id,
            part_id=part_id,
            kind="return",
            quantity=quantity,
            unit_cost=(value / quantity).quantize(Decimal("0.0001")),
            value=value,
            issue_id=issue_id,
            equipment_id=req["equipment_id"],
            transaction_id=tx,
            by_party=by_party,
        )
        return Moved(mid, value, tx)


def adjust(
    engine: Engine,
    *,
    stockroom_id,
    part_id,
    counted: Decimal,
    reason: str,
    by_party=None,
    actor: str | None = None,
) -> Moved | None:
    """Set a stock line to what was counted. The difference posts to inventory adjustments
    at the average cost. Returns None when the count matches."""
    if counted < 0 or len((reason or "").strip()) < 3:
        raise ValueError("A count is zero or more, with a reason.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        c = _context(conn, stockroom_id, part_id)
        have = line(conn, stockroom_id, part_id)
        delta = counted - have["quantity"]
        if delta == 0:
            return None
        if have["quantity"] > 0:
            avg = have["value"] / have["quantity"]
        else:
            avg = Decimal(
                _value(
                    conn,
                    "SELECT coalesce((SELECT unit_cost FROM supply.movement "
                    "WHERE stockroom_id = :r AND part_id = :p ORDER BY at DESC LIMIT 1), 0)",
                    r=stockroom_id,
                    p=part_id,
                )
            )
        value = money(-have["value"]) if counted == 0 else money(avg * delta)
        tx = None
        if value != 0:
            up = value > 0
            tx = _post(
                s,
                c["property_id"],
                credit=ADJUST if up else INVENTORY,
                debit=INVENTORY if up else ADJUST,
                value=abs(value),
                narration=f"Count adjustment: {c['name']} ({reason.strip()})",
            )
        mid = _insert(
            conn,
            stockroom_id=stockroom_id,
            part_id=part_id,
            kind="adjust",
            quantity=delta,
            unit_cost=money(avg) if avg else Decimal(0),
            value=value,
            reason=reason.strip(),
            transaction_id=tx,
            by_party=by_party,
        )
        return Moved(mid, value, tx)


def transfer(
    engine: Engine,
    *,
    from_stockroom,
    to_stockroom,
    part_id,
    quantity: Decimal,
    by_party=None,
    actor: str | None = None,
) -> uuid.UUID:
    """Move parts between two stockrooms of one property, at the average cost. Nothing
    posts: the books hold one inventory account per property."""
    if quantity <= 0 or from_stockroom == to_stockroom:
        raise ValueError("Move a positive quantity to another stockroom.")
    with unit_of_work(engine) as s:
        conn = _begin(s, actor)
        a = _context(conn, from_stockroom, part_id)
        b = _context(conn, to_stockroom, part_id)
        if a["property_id"] != b["property_id"]:
            raise ValueError("Both stockrooms are at the part's property.")
        have = line(conn, from_stockroom, part_id)
        if have["quantity"] < quantity:
            raise NotEnough(f"{have['quantity']:f} on hand")
        value = (
            money(have["value"])
            if have["quantity"] == quantity
            else money(have["value"] / have["quantity"] * quantity)
        )
        unit = (value / quantity).quantize(Decimal("0.0001"))
        tid = uuid.uuid4()
        _insert(
            conn,
            stockroom_id=from_stockroom,
            part_id=part_id,
            kind="transfer_out",
            quantity=-quantity,
            unit_cost=unit,
            value=-value,
            transfer_id=tid,
            by_party=by_party,
        )
        _insert(
            conn,
            stockroom_id=to_stockroom,
            part_id=part_id,
            kind="transfer_in",
            quantity=quantity,
            unit_cost=unit,
            value=value,
            transfer_id=tid,
            by_party=by_party,
        )
        return tid
