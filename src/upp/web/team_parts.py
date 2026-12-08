"""Parts (decision 0044): the stock the maintenance team keeps, by stockroom and bin, what it
is worth, what to reorder, and the parts that went out to each request.

- /team/maintenance/parts: stock on hand with its levels and state, the reorder list by
  vendor, recent movements, and the forms to add a part (with its first count), add a
  stockroom, set a bin's levels, record a count and move parts between stockrooms.
- POST /team/requests/{id}/parts and /parts/return: parts out to a request and back, from
  the console. The field phone posts to /field/requests/{id}/parts (upp.web.field).

Every movement that changes the books posts through the ledger, whose engine is not bound
by row-level security; so each handler first proves, inside the caller's own door, that the
stockroom, the part and the request are at a property the caller can see.
"""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import DBAPIError

from upp.supply import stock
from upp.web.core import form_of, go, page
from upp.web.team import _base, properties, team_door

router = APIRouter(prefix="/team")

SHOWS = ("all", "reorder", "short", "out", "over")
STATE_WORDS = {
    "short": "Below minimum",
    "reorder": "Reorder",
    "over": "Over maximum",
    "out": "Out",
    "ok": "In stock",
}
STATE_PILL = {"short": "attn", "reorder": "attn", "over": "", "out": "urgent", "ok": "ok"}
KIND_WORDS = {
    "opening": "Opening count",
    "receipt": "Received",
    "issue": "To a request",
    "return": "Returned",
    "adjust": "Count adjustment",
    "transfer_out": "Moved out",
    "transfer_in": "Moved in",
}
CATEGORY_WORDS = dict(stock.CATEGORIES)


def quantity(raw) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return v if v.is_finite() and v >= 0 and v == v.quantize(Decimal("0.001")) else None


def money_in(raw) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return v if v.is_finite() and v >= 0 else None


def _uuid(raw) -> uuid.UUID | None:
    try:
        return uuid.UUID((raw or "").strip())
    except ValueError:
        return None


def stock_line(d, raw: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
    """A posted "stockroom:part" choice, if both are live at a property the caller can see.
    Returns (stockroom, part, property)."""
    room, _, part = (raw or "").partition(":")
    room_id, part_id = _uuid(room), _uuid(part)
    if not room_id or not part_id:
        return None
    prop = d.value(
        "SELECT r.property_id FROM supply.stockroom r JOIN supply.part p ON p.id = :pt "
        "AND p.property_id = r.property_id AND p.retired_at IS NULL WHERE r.id = :r "
        "AND r.retired_at IS NULL AND r.property_id = ANY(:p)",
        r=room_id,
        pt=part_id,
        p=d.team_properties,
    )
    return (room_id, part_id, prop) if prop else None


def choices(d, property_id, prefer_kind: str | None = None) -> list[dict]:
    """Stock lines with something on hand at one property, the parts that fit the request's
    equipment first."""
    rows = [r for r in stock.stock(d.session, [property_id]) if r["on_hand"] > 0]
    rows.sort(key=lambda r: (r["fits_kind"] != prefer_kind if prefer_kind else 0, r["name"]))
    return rows


def request_parts(d, issue_id) -> dict:
    """The parts card on a request: what went out and came back, the net cost, and what can
    still be returned per stock line."""
    moved = stock.issued_to(d.session, issue_id)
    net: dict[tuple, dict] = {}
    for m in moved:
        k = (m["stockroom_id"], m["part_id"])
        n = net.setdefault(
            k,
            {
                "stockroom_id": k[0],
                "part_id": k[1],
                "name": m["name"],
                "sku": m["sku"],
                "unit": m["unit"],
                "stockroom": m["stockroom"],
                "quantity": Decimal(0),
                "cost": Decimal(0),
            },
        )
        n["quantity"] += m["quantity"]
        n["cost"] += m["cost"]
    lines = [n for n in net.values() if n["quantity"] > 0]
    return {"moved": moved, "lines": lines, "cost": sum((m["cost"] for m in moved), Decimal(0))}


def issue_target(d, issue_id) -> dict:
    i = d.row(
        "SELECT i.id, i.property_id, i.status::text AS status, q.kind::text AS kind "
        "FROM service.service_issue i LEFT JOIN inventory.equipment q ON q.id = i.equipment_id "
        "WHERE i.id = :i AND i.property_id = ANY(:p)",
        i=issue_id,
        p=d.team_properties,
    )
    if i is None:
        raise HTTPException(404, "No such request at your community.")
    return dict(i)


def post_issue(request: Request, *, line, qty, issue_id, party_id) -> str:
    """Send parts out to a request. Returns the flash key."""
    try:
        stock.issue(
            request.app.state.ledger,
            stockroom_id=line[0],
            part_id=line[1],
            quantity=qty,
            issue_id=issue_id,
            by_party=party_id,
            actor=f"party:{party_id}" if party_id else None,
        )
    except stock.NotEnough:
        return "parts_short"
    return "parts_issued"


# The parts page ----------------------------------------------------------------------------

MOVES_SQL = """
SELECT m.at, m.kind, m.quantity, m.value, m.unit_cost, m.reason, m.issue_id, p.sku, p.name,
       p.unit, r.name AS stockroom, i.summary
  FROM supply.movement m JOIN supply.part p ON p.id = m.part_id
  JOIN supply.stockroom r ON r.id = m.stockroom_id
  LEFT JOIN service.service_issue i ON i.id = m.issue_id
 WHERE r.property_id = ANY(:p)
 ORDER BY m.at DESC LIMIT 25
"""


@router.get("/maintenance/parts")
def parts(request: Request, show: str = "all", category: str = "", q: str = ""):
    show = show if show in SHOWS else "all"
    category = category if category in CATEGORY_WORDS else ""
    with team_door(request) as d:
        ctx = _base(d, "maintenance")
        rows = stock.stock(d.session, d.team_properties)
        for r in rows:
            r["state_words"] = STATE_WORDS[r["state"]]
            r["pill"] = STATE_PILL[r["state"]]
            r["category_words"] = CATEGORY_WORDS.get(r["category"], r["category"])
        counts = {s: sum(1 for r in rows if r["state"] == s) for s in SHOWS[1:]}
        counts["all"] = len(rows)
        shown = [r for r in rows if show == "all" or r["state"] == show]
        if category:
            shown = [r for r in shown if r["category"] == category]
        needle = q.strip().lower()
        if needle:
            shown = [
                r
                for r in shown
                if needle in r["name"].lower()
                or needle in r["sku"].lower()
                or needle in (r["part_number"] or "").lower()
            ]
        reorder: dict[str, dict] = {}
        for r in rows:
            if r["suggest"] > 0:
                v = reorder.setdefault(
                    str(r["vendor_id"] or ""),
                    {
                        "vendor": r["vendor"],
                        "vendor_id": r["vendor_id"],
                        "phone": r["vendor_phone"],
                        "email": r["vendor_email"],
                        "lines": [],
                        "value": Decimal(0),
                    },
                )
                v["lines"].append(r)
                v["value"] += r["suggest"] * (r["average_cost"] or r["last_cost"] or 0)
        moves = [dict(m) for m in d.rows(MOVES_SQL, p=d.team_properties)]
        for m in moves:
            m["kind_words"] = KIND_WORDS[m["kind"]]
        rooms = d.rows(
            "SELECT r.id, r.name, r.kind, e.shortcode, (SELECT count(*) FROM supply.on_hand oh "
            "WHERE oh.stockroom_id = r.id AND oh.quantity > 0) AS lines, (SELECT coalesce(sum("
            "oh.value), 0) FROM supply.on_hand oh WHERE oh.stockroom_id = r.id) AS value "
            "FROM supply.stockroom r JOIN entity.entity e ON e.id = r.property_id "
            "WHERE r.retired_at IS NULL AND r.property_id = ANY(:p) ORDER BY e.shortcode, r.name",
            p=d.team_properties,
        )
        catalog = d.rows(
            "SELECT p.id, p.sku, p.name, p.unit FROM supply.part p WHERE p.retired_at IS NULL "
            "AND p.property_id = ANY(:p) ORDER BY p.name",
            p=d.team_properties,
        )
        props = properties(d)
        vendors = d.rows(
            "SELECT v.id, p.organization_name AS name FROM service.vendor v JOIN identity.party p "
            "ON p.id = v.party_id WHERE v.retired_at IS NULL AND (v.home_property_id = ANY(:pr) "
            "OR EXISTS (SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = v.id "
            "AND vp.property_id = ANY(:pr))) ORDER BY 2",
            pr=[p["id"] for p in props[:1]],
        )
        from upp.web.team_assets import KINDS

        return page(
            request,
            "team/maintenance_parts.html",
            d,
            **ctx,
            tab="parts",
            rows=shown,
            all_rows=rows,
            counts=counts,
            show=show,
            category=category,
            q=q,
            categories=stock.CATEGORIES,
            units=stock.UNITS,
            room_kinds=stock.STOCKROOM_KINDS,
            reorder=sorted(
                reorder.values(), key=lambda v: (v["vendor"] is None, v["vendor"] or "")
            ),
            value=sum((r["value"] for r in rows), Decimal(0)),
            moves=moves,
            rooms=rooms,
            catalog=catalog,
            vendors=vendors,
            kinds=KINDS,
            problem=request.query_params.get("problem"),
        )


@router.post("/maintenance/stockrooms")
async def add_stockroom(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        name = (form.get("name") or "").strip()
        kind = form.get("kind", "shop")
        if not props or not name or kind not in dict(stock.STOCKROOM_KINDS):
            return go("/team/maintenance/parts?problem=stockroom#rooms")
        try:
            with d.session.begin_nested():
                stock.add_stockroom(d.session, property_id=props[0]["id"], name=name, kind=kind)
        except DBAPIError:
            return go("/team/maintenance/parts?problem=stockroom_exists#rooms")
    return go("/team/maintenance/parts#rooms", "stockroom_added")


@router.post("/maintenance/parts")
async def add_part(request: Request):
    """A new part in the catalog, with its bin and levels in one stockroom and, if counted,
    its first count at what it cost."""
    back = "/team/maintenance/parts?problem=part#add"
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]["id"]
        room = _uuid(form.get("stockroom_id"))
        if not room or not d.value(
            "SELECT 1 FROM supply.stockroom WHERE id = :r AND property_id = :p "
            "AND retired_at IS NULL",
            r=room,
            p=prop,
        ):
            return go(back)
        sku, name = (form.get("sku") or "").strip(), (form.get("name") or "").strip()
        lv = [quantity(form.get(k) or "0") for k in ("min_qty", "reorder_point", "max_qty")]
        count = quantity(form.get("count") or "0")
        cost = money_in(form.get("unit_cost") or "0")
        vendor = _uuid(form.get("preferred_vendor_id")) if form.get("preferred_vendor_id") else None
        if (
            not sku
            or not name
            or form.get("category") not in CATEGORY_WORDS
            or form.get("unit") not in stock.UNITS
            or None in lv
            or count is None
            or cost is None
            or not (lv[0] <= lv[1] <= lv[2])
            or (count > 0 and cost <= 0)
        ):
            return go(back)
        if vendor and not d.value(
            "SELECT 1 FROM service.vendor v WHERE v.id = :v AND v.retired_at IS NULL AND "
            "(v.home_property_id = :p OR EXISTS (SELECT 1 FROM service.vendor_property vp "
            "WHERE vp.vendor_id = v.id AND vp.property_id = :p))",
            v=vendor,
            p=prop,
        ):
            return go(back)
        try:
            with d.session.begin_nested():
                part = stock.add_part(
                    d.session,
                    property_id=prop,
                    sku=sku,
                    name=name,
                    category=form["category"],
                    unit=form["unit"],
                    make=form.get("make"),
                    part_number=form.get("part_number"),
                    preferred_vendor_id=vendor,
                    fits_kind=form.get("fits_kind") or None,
                )
                stock.set_bin(
                    d.session,
                    stockroom_id=room,
                    part_id=part,
                    label=form.get("bin"),
                    min_qty=lv[0],
                    reorder_point=lv[1],
                    max_qty=lv[2],
                )
        except DBAPIError:
            return go("/team/maintenance/parts?problem=sku#add")
    if count > 0:
        stock.opening(
            request.app.state.ledger,
            stockroom_id=room,
            part_id=part,
            quantity=count,
            unit_cost=cost,
            by_party=d.party_id,
            actor=f"party:{d.party_id}",
        )
    return go("/team/maintenance/parts", "part_added")


@router.post("/maintenance/parts/levels")
async def set_levels(request: Request):
    back = "/team/maintenance/parts?problem=levels#levels"
    with team_door(request) as d:
        form = await form_of(request, d)
        line = stock_line(d, form.get("line"))
        lv = [quantity(form.get(k) or "0") for k in ("min_qty", "reorder_point", "max_qty")]
        if not line or None in lv or not (lv[0] <= lv[1] <= lv[2]):
            return go(back)
        stock.set_bin(
            d.session,
            stockroom_id=line[0],
            part_id=line[1],
            label=form.get("bin"),
            min_qty=lv[0],
            reorder_point=lv[1],
            max_qty=lv[2],
        )
    return go("/team/maintenance/parts", "levels_saved")


@router.post("/maintenance/parts/count")
async def count(request: Request):
    """A physical count of one stock line; the first count of a line opens it at a cost."""
    back = "/team/maintenance/parts?problem=count#count"
    with team_door(request) as d:
        form = await form_of(request, d)
        line = stock_line(d, form.get("line"))
        counted = quantity(form.get("counted"))
        reason = (form.get("reason") or "").strip()
        if not line or counted is None:
            return go(back)
        first = not d.value(
            "SELECT 1 FROM supply.movement WHERE stockroom_id = :r AND part_id = :p LIMIT 1",
            r=line[0],
            p=line[1],
        )
        cost = money_in(form.get("unit_cost") or "")
        if first and (counted <= 0 or cost is None or cost <= 0):
            return go(back)
        if not first and len(reason) < 3:
            return go(back)
    ledger = request.app.state.ledger
    if first:
        stock.opening(
            ledger,
            stockroom_id=line[0],
            part_id=line[1],
            quantity=counted,
            unit_cost=cost,
            by_party=d.party_id,
            actor=f"party:{d.party_id}",
        )
        return go("/team/maintenance/parts", "count_saved")
    moved = stock.adjust(
        ledger,
        stockroom_id=line[0],
        part_id=line[1],
        counted=counted,
        reason=reason,
        by_party=d.party_id,
        actor=f"party:{d.party_id}",
    )
    return go("/team/maintenance/parts", "count_saved" if moved else "count_matches")


@router.post("/maintenance/parts/move")
async def move(request: Request):
    back = "/team/maintenance/parts?problem=move#move"
    with team_door(request) as d:
        form = await form_of(request, d)
        line = stock_line(d, form.get("line"))
        to = _uuid(form.get("to_stockroom"))
        qty = quantity(form.get("quantity"))
        if (
            not line
            or not to
            or not qty
            or to == line[0]
            or not d.value(
                "SELECT 1 FROM supply.stockroom WHERE id = :r AND property_id = :p "
                "AND retired_at IS NULL",
                r=to,
                p=line[2],
            )
        ):
            return go(back)
    try:
        stock.transfer(
            request.app.state.ledger,
            from_stockroom=line[0],
            to_stockroom=to,
            part_id=line[1],
            quantity=qty,
            by_party=d.party_id,
            actor=f"party:{d.party_id}",
        )
    except stock.NotEnough:
        return go("/team/maintenance/parts#move", "parts_short")
    return go("/team/maintenance/parts", "parts_moved")


# On a request ------------------------------------------------------------------------------


@router.post("/requests/{issue_id}/parts")
async def issue_parts(request: Request, issue_id: uuid.UUID):
    back = f"/team/requests/{issue_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        i = issue_target(d, issue_id)
        line = stock_line(d, form.get("line"))
        qty = quantity(form.get("quantity"))
        if not line or not qty or line[2] != i["property_id"]:
            return go(back + "?problem=parts#parts")
        if i["status"] not in ("open", "responded"):
            return go(back + "#parts")
    return go(
        back + "#parts",
        post_issue(request, line=line, qty=qty, issue_id=issue_id, party_id=d.party_id),
    )


@router.post("/requests/{issue_id}/parts/return")
async def return_parts(request: Request, issue_id: uuid.UUID):
    back = f"/team/requests/{issue_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        i = issue_target(d, issue_id)
        line = stock_line(d, form.get("line"))
        qty = quantity(form.get("quantity"))
        if not line or not qty or line[2] != i["property_id"]:
            return go(back + "?problem=parts#parts")
    try:
        stock.return_unused(
            request.app.state.ledger,
            stockroom_id=line[0],
            part_id=line[1],
            quantity=qty,
            issue_id=issue_id,
            by_party=d.party_id,
            actor=f"party:{d.party_id}",
        )
    except stock.NotEnough:
        return go(back + "#parts", "parts_return_refused")
    return go(back + "#parts", "parts_returned")
