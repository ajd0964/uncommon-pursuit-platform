"""The unit type record (decision 0037): the floor plan a unit type's units share, with
bedrooms, bathrooms and every room's dimensions, the plan's area, and the units of that
type with who lives there and what they pay."""

from __future__ import annotations

import re
import uuid
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Request

from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import STATUS_WORDS, _base, team_door
from upp.web.team_detail import SITES_SQL, _site_key

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "room_added": ("ok", "Room added to the plan."),
        "room_removed": ("ok", "Room taken out of the plan."),
        "plan_saved": ("ok", "Unit type saved."),
    }
)

ROOM_KINDS = (
    ("bedroom", "Bedroom"),
    ("bathroom", "Bathroom"),
    ("kitchen", "Kitchen"),
    ("living", "Living room"),
    ("dining", "Dining room"),
    ("laundry", "Laundry"),
    ("utility", "Utility"),
    ("storage", "Storage"),
    ("porch", "Porch or deck"),
    ("other", "Other"),
)
ROOM_WORDS = dict(ROOM_KINDS)
FEET_INCHES = re.compile(
    r"^\s*(\d{1,3})\s*(?:'|ft|′)\s*(?:(\d{1,2}(?:\.\d+)?)\s*(?:\"|in|″)?)?\s*$"
)


class PlanRefused(ValueError):
    pass


def feet(raw: str | None, what: str) -> Decimal:
    """A length as typed: 13.5, 13' 6", 13ft 6in or 13'. Returned in feet."""
    raw = (raw or "").strip().lower()
    if not raw:
        raise PlanRefused(f"Please give the {what}.")
    m = FEET_INCHES.match(raw)
    try:
        if m:
            inches = Decimal(m.group(2) or 0)
            if inches >= 12:
                raise PlanRefused(f"The {what} has {inches} inches; an inch count runs to 11.")
            value = Decimal(m.group(1)) + inches / 12
        else:
            value = Decimal(raw.replace("ft", "").strip())
    except InvalidOperation:
        raise PlanRefused(f"Write the {what} in feet, like 13.5 or 13' 6\".") from None
    if not Decimal(0) < value <= Decimal(200):
        raise PlanRefused(f"The {what} must be more than 0 and at most 200 feet.")
    return value.quantize(Decimal("0.01"))


def dimension(value: Decimal | None) -> str:
    """Feet as the trade writes them: 13′ 6″."""
    if value is None:
        return ""
    total = int((value * 12).to_integral_value())
    ft, inch = divmod(total, 12)
    return f"{ft}′ {inch}″" if inch else f"{ft}′"


def _type_or_404(d, type_id: uuid.UUID) -> dict:
    row = d.row(
        "SELECT c.*, coalesce(e.display_name, e.legal_name) AS property_name, e.shortcode "
        "FROM inventory.space_category c JOIN entity.entity e ON e.id = c.property_id "
        "WHERE c.id = :c AND c.property_id = ANY(:p)",
        c=type_id,
        p=d.team_properties,
    )
    if row is None:
        raise HTTPException(404, "No such unit type at your properties.")
    return dict(row)


def rooms(d, type_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT * FROM inventory.category_room WHERE category_id = :c "
            "AND removed_at IS NULL ORDER BY position, added_at",
            c=type_id,
        )
    ]


def _render(request: Request, d, type_id: uuid.UUID, problem: str | None = None, code=200):
    t = _type_or_404(d, type_id)
    plan = rooms(d, type_id)
    units = sorted(
        (dict(r) for r in d.rows(SITES_SQL + " AND c.id = :c", props=d.team_properties, c=type_id)),
        key=lambda r: _site_key(r["code"]),
    )
    occupied = [u for u in units if u["agreement_id"]]
    monthly = [u["monthly"] for u in occupied if u["monthly"]]
    others = d.rows(
        "SELECT id, name, code FROM inventory.space_category c WHERE property_id = :p "
        "AND retired_at IS NULL AND NOT EXISTS (SELECT 1 FROM amenity.amenity am "
        "WHERE am.category_id = c.id) ORDER BY name",
        p=t["property_id"],
    )
    response = page(
        request,
        "team/unit_type.html",
        d,
        **_base(d, "sites"),
        t=t,
        plan=plan,
        area=sum((r["area_sqft"] for r in plan), Decimal(0)),
        units=units,
        occupied=len(occupied),
        avg_monthly=(sum(monthly) / len(monthly)) if monthly else None,
        others=others,
        room_kinds=ROOM_KINDS,
        room_words=ROOM_WORDS,
        dimension=dimension,
        status_words=STATUS_WORDS,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/unit-types/{type_id}")
def unit_type(request: Request, type_id: uuid.UUID):
    with team_door(request) as d:
        return _render(request, d, type_id)


@router.post("/unit-types/{type_id}/rooms")
async def add_room(request: Request, type_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        t = _type_or_404(d, type_id)
        try:
            name = (form.get("name") or "").strip()[:60]
            kind = form.get("kind", "")
            if kind not in ROOM_WORDS:
                raise PlanRefused("Please choose what kind of room it is.")
            name = name or ROOM_WORDS[kind]
            length, width = feet(form.get("length"), "length"), feet(form.get("width"), "width")
        except PlanRefused as why:
            return _render(request, d, type_id, f"The room was not added. {why}", 422)
        d.value(
            "INSERT INTO inventory.category_room (category_id, property_id, name, kind, "
            "length_ft, width_ft, position) VALUES (:c, :p, :n, :k, :l, :w, "
            "(SELECT coalesce(max(position), 0) + 1 FROM inventory.category_room "
            " WHERE category_id = :c)) RETURNING id",
            c=type_id,
            p=t["property_id"],
            n=name,
            k=kind,
            l=length,
            w=width,
        )
    return go(f"/team/unit-types/{type_id}#plan", "room_added")


@router.post("/unit-types/{type_id}/rooms/{room_id}/remove")
async def remove_room(request: Request, type_id: uuid.UUID, room_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _type_or_404(d, type_id)
        done = d.value(
            "UPDATE inventory.category_room SET removed_at = clock_timestamp() "
            "WHERE id = :r AND category_id = :c AND removed_at IS NULL RETURNING id",
            r=room_id,
            c=type_id,
        )
        if done is None:
            return _render(request, d, type_id, "That room is not in this plan.", 422)
    return go(f"/team/unit-types/{type_id}#plan", "room_removed")


@router.post("/unit-types/{type_id}")
async def save_type(request: Request, type_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        _type_or_404(d, type_id)
        try:
            beds = (form.get("bedrooms") or "").strip()
            baths = (form.get("bathrooms") or "").strip()
            beds_n = int(beds) if beds else None
            baths_n = Decimal(baths) if baths else None
            if beds_n is not None and not 0 <= beds_n <= 20:
                raise PlanRefused("Bedrooms run from 0 to 20.")
            if baths_n is not None and (not 0 <= baths_n <= 20 or (baths_n * 2) % 1):
                raise PlanRefused("Bathrooms go in halves, like 1 or 1.5.")
        except PlanRefused as why:
            return _render(request, d, type_id, str(why), 422)
        except (ValueError, InvalidOperation):
            return _render(request, d, type_id, "Bedrooms and bathrooms must be numbers.", 422)
        d.value(
            "UPDATE inventory.space_category SET bedrooms = :b, bathrooms = :ba, "
            "description = :ds, name = coalesce(:n, name) WHERE id = :c RETURNING id",
            n=(form.get("name") or "").strip()[:80] or None,
            b=beds_n,
            ba=baths_n,
            ds=(form.get("description") or "").strip()[:600] or None,
            c=type_id,
        )
    return go(f"/team/unit-types/{type_id}", "plan_saved")
