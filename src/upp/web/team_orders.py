"""Purchase orders (decision 0049): orders to vendors from the register, approved by the
authority the canon sets, placed, received into stock and matched to the vendor's invoice.

- /team/maintenance/orders: every order by state, with what waits on the caller.
- POST /team/maintenance/orders: a new draft (or one started from a vendor's reorder list).
- /team/maintenance/orders/{id}: the order, its lines, approvals, receipts and invoices, and
  the step it is on.

The approval a caller can give comes from their roles: the Principal's role holds the
Principal's approval; the property, district and asset manager roles hold the General
Manager's. Receipts and invoices post through the ledger, so each handler proves the order
is at a property the caller can see before it posts.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import DBAPIError

from upp.supply import orders as po
from upp.supply import stock
from upp.web.core import form_of, go, page
from upp.web.team import _base, properties, team_door
from upp.web.team_parts import _uuid, money_in, quantity

router = APIRouter(prefix="/team")

# Which approval each role holds (ruling, decision 0049).
ROLE_LEVEL = {
    "principal": "principal",
    "asset_manager": "general_manager",
    "district_manager": "general_manager",
    "property_manager": "general_manager",
}
SHOWS = ("open", "pending", "ordered", "closed", "all")
LINES_OFFERED = 6


def level_held(d) -> str | None:
    keys = {r["key"] for r in d.rows("SELECT key FROM access.my_roles()")}
    held = [ROLE_LEVEL[k] for k in keys if k in ROLE_LEVEL]
    if not held:
        return None
    return max(held, key=po.LEVELS.index)


def _order_or_404(d, po_id) -> dict:
    if not d.value(
        "SELECT 1 FROM supply.purchase_order WHERE id = :o AND property_id = ANY(:p)",
        o=po_id,
        p=d.team_properties,
    ):
        raise HTTPException(404, "No such order at your community.")
    return po.order(d.session, po_id)


def _vendors(d, prop) -> list:
    return d.rows(
        "SELECT v.id, p.organization_name AS name FROM service.vendor v JOIN identity.party p "
        "ON p.id = v.party_id WHERE v.retired_at IS NULL AND (v.home_property_id = :pr "
        "OR EXISTS (SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = v.id "
        "AND vp.property_id = :pr)) ORDER BY 2",
        pr=prop,
    )


@router.get("/maintenance/orders")
def orders_page(request: Request, show: str = "open", vendor: str = ""):
    show = show if show in SHOWS else "open"
    with team_door(request) as d:
        ctx = _base(d, "maintenance")
        rows = po.orders(d.session, d.team_properties)
        held = level_held(d)
        for r in rows:
            r["mine"] = (
                r["status"] == "pending"
                and held is not None
                and po.holds(held, r["approval_level"])
            )
        groups = {
            "open": [
                r
                for r in rows
                if r["status"] in ("draft", "pending", "approved", "ordered", "received")
            ],
            "pending": [r for r in rows if r["status"] == "pending"],
            "ordered": [r for r in rows if r["status"] in ("ordered", "received")],
            "closed": [r for r in rows if r["status"] in ("closed", "declined", "cancelled")],
            "all": rows,
        }
        props = properties(d)
        prop = props[0]["id"] if props else None
        vend = _uuid(vendor)
        return page(
            request,
            "team/maintenance_orders.html",
            d,
            **ctx,
            tab="orders",
            rows=groups[show],
            counts={k: len(v) for k, v in groups.items()},
            show=show,
            waiting=sum(1 for r in rows if r["mine"]),
            committed=sum(
                (r["total"] for r in rows if r["status"] in ("approved", "ordered")), Decimal(0)
            ),
            to_invoice=sum((r["received"] for r in rows if r["status"] == "received"), Decimal(0)),
            vendors=_vendors(d, prop) if prop else [],
            vendor=vend,
            catalog=[r for r in stock.stock(d.session, [prop])] if prop else [],
            rooms=d.rows(
                "SELECT id, name FROM supply.stockroom WHERE property_id = :p AND retired_at "
                "IS NULL ORDER BY name",
                p=prop,
            )
            if prop
            else [],
            authority=po.authority(d.session),
            lines_offered=LINES_OFFERED,
            problem=request.query_params.get("problem"),
        )


@router.post("/maintenance/orders")
async def new_order(request: Request):
    """A draft order: the vendor, whether it is an emergency, and up to six lines, each a
    stock line ("stockroom:part") or a described item, with quantity and cost."""
    back = "/team/maintenance/orders?problem=order#new"
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]["id"]
        vendor = _uuid(form.get("vendor_id"))
        if not vendor or vendor not in {v["id"] for v in _vendors(d, prop)}:
            return go(back)
        lines = []
        for n in range(1, LINES_OFFERED + 1):
            what = (form.get(f"line{n}") or "").strip()
            desc = (form.get(f"desc{n}") or "").strip()
            qty = quantity(form.get(f"qty{n}") or "")
            cost = money_in(form.get(f"cost{n}") or "")
            if not what and not desc:
                continue
            if not qty or cost is None:
                return go(back)
            if what:
                room, _, part = what.partition(":")
                room_id, part_id = _uuid(room), _uuid(part)
                if (
                    not room_id
                    or not part_id
                    or not d.value(
                        "SELECT 1 FROM supply.stockroom r JOIN supply.part p ON p.id = :pt AND "
                        "p.property_id = r.property_id WHERE r.id = :r AND r.property_id = :pr",
                        r=room_id,
                        pt=part_id,
                        pr=prop,
                    )
                ):
                    return go(back)
                lines.append(
                    {
                        "part_id": part_id,
                        "stockroom_id": room_id,
                        "quantity": qty,
                        "unit_cost": cost,
                    }
                )
            else:
                lines.append({"description": desc, "quantity": qty, "unit_cost": cost})
        if not lines:
            return go(back)
        needed = None
        if (form.get("needed_by") or "").strip():
            try:
                needed = date.fromisoformat(form["needed_by"].strip())
            except ValueError:
                return go(back)
        try:
            with d.session.begin_nested():
                oid = po.create(
                    d.session,
                    property_id=prop,
                    vendor_id=vendor,
                    requested_by=d.party_id,
                    emergency=form.get("emergency") == "yes",
                    needed_by=needed,
                    note=form.get("note"),
                )
                for ln in lines:
                    po.add_line(d.session, oid, **ln)
        except DBAPIError:
            return go(back)
    return go(f"/team/maintenance/orders/{oid}", "order_drafted")


@router.get("/maintenance/orders/{po_id}")
def order_page(request: Request, po_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "maintenance")
        o = _order_or_404(d, po_id)
        held = level_held(d)
        return page(
            request,
            "team/maintenance_order.html",
            d,
            **ctx,
            tab="orders",
            o=o,
            lines=po.lines(d.session, po_id),
            approvals=d.rows(
                "SELECT a.*, concat_ws(' ', p.given_name, p.family_name) AS who FROM "
                "supply.po_approval a JOIN identity.party p ON p.id = a.by_party "
                "WHERE a.po_id = :o ORDER BY a.at",
                o=po_id,
            ),
            receipts=d.rows(
                "SELECT r.*, concat_ws(' ', p.given_name, p.family_name) AS who FROM "
                "supply.receipt r LEFT JOIN identity.party p ON p.id = r.by_party "
                "WHERE r.po_id = :o ORDER BY r.received_at",
                o=po_id,
            ),
            invoices=d.rows(
                "SELECT * FROM supply.vendor_invoice WHERE po_id = :o ORDER BY "
                "sent_to_accounting_at",
                o=po_id,
            ),
            can_approve=o["status"] == "pending"
            and held is not None
            and po.holds(held, o["approval_level"])
            and o["requested_by"] != d.party_id,
            can_accept=held is not None,
            status_words=po.STATUS_WORDS,
            level_words=po.LEVEL_WORDS,
            today=date.today(),
            problem=request.query_params.get("problem"),
        )


@router.post("/maintenance/orders/{po_id}/{act}")
async def order_act(request: Request, po_id: uuid.UUID, act: str):
    if act not in (
        "submit",
        "approve",
        "decline",
        "place",
        "cancel",
        "receive",
        "invoice",
        "accept",
    ):
        raise HTTPException(404)
    back = f"/team/maintenance/orders/{po_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        o = _order_or_404(d, po_id)
        held = level_held(d)
        try:
            if act == "submit":
                level = po.submit(d.session, po_id)
                return go(
                    back, "order_approved" if level == "within_authority" else "order_submitted"
                )
            if act in ("approve", "decline"):
                if held is None:
                    raise po.Refused("approval")
                po.decide(
                    d.session,
                    po_id,
                    by_party=d.party_id,
                    level_held=held,
                    approve=act == "approve",
                    note=form.get("note"),
                )
                return go(back, "order_approved" if act == "approve" else "order_declined")
            if act == "place":
                po.place(d.session, po_id)
                return go(back, "order_placed")
            if act == "cancel":
                po.cancel(d.session, po_id, form.get("why") or "")
                return go(back, "order_cancelled")
        except po.Refused:
            return go(back + f"?problem={act}")
        if act == "receive":
            got = {}
            for ln in po.lines(d.session, po_id):
                qty = quantity(form.get(f"got_{ln['id']}") or "0")
                if qty is None or qty > ln["open"]:
                    return go(back + "?problem=receive#receive")
                if qty:
                    got[ln["id"]] = qty
            if not got or o["status"] != "ordered":
                return go(back + "?problem=receive#receive")
            slip = form.get("packing_slip")
        elif act == "invoice":
            amount = money_in(form.get("amount"))
            number = (form.get("invoice_number") or "").strip()
            try:
                when = date.fromisoformat((form.get("invoice_date") or "").strip())
            except ValueError:
                when = None
            if amount is None or not number or when is None:
                return go(back + "?problem=invoice#invoice")
        else:  # accept
            iid = _uuid(form.get("invoice_id"))
            why = (form.get("why") or "").strip()
            if (
                held is None
                or not iid
                or len(why) < 3
                or not d.value(
                    "SELECT 1 FROM supply.vendor_invoice WHERE id = :i AND po_id = :o",
                    i=iid,
                    o=po_id,
                )
            ):
                return go(back + "?problem=accept#invoice")
    ledger = request.app.state.ledger
    actor = f"party:{d.party_id}"
    try:
        if act == "receive":
            po.receive(ledger, po_id, got, packing_slip=slip, by_party=d.party_id, actor=actor)
            return go(back, "order_received")
        if act == "invoice":
            r = po.record_invoice(
                ledger,
                po_id,
                invoice_number=number,
                invoice_date=when,
                amount=amount,
                actor=actor,
                by_party=d.party_id,
            )
            return go(
                back + "#invoice",
                "invoice_matched" if r["match"] == "matched" else "invoice_variance",
            )
        po.accept_variance(ledger, iid, by_party=d.party_id, why=why, actor=actor)
        return go(back + "#invoice", "invoice_accepted")
    except (po.Refused, DBAPIError):
        return go(back + f"?problem={act}")


@router.post("/maintenance/orders-from-reorder")
async def from_reorder(request: Request):
    """A draft to one vendor holding every line of its reorder list, at last cost."""
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        vendor = _uuid(form.get("vendor_id"))
        if not props or not vendor:
            return go("/team/maintenance/parts#reorder")
        prop = props[0]["id"]
        if vendor not in {v["id"] for v in _vendors(d, prop)}:
            return go("/team/maintenance/parts#reorder")
        rows = [
            r
            for r in stock.stock(d.session, [prop])
            if r["suggest"] > 0 and r["vendor_id"] == vendor
        ]
        if not rows:
            return go("/team/maintenance/parts#reorder")
        oid = po.create(
            d.session,
            property_id=prop,
            vendor_id=vendor,
            requested_by=d.party_id,
            note="From the reorder list",
        )
        for r in rows:
            po.add_line(
                d.session,
                oid,
                part_id=r["part_id"],
                stockroom_id=r["stockroom_id"],
                quantity=r["suggest"],
                unit_cost=r["average_cost"] or r["last_cost"] or Decimal(0),
            )
    return go(f"/team/maintenance/orders/{oid}", "order_drafted")
