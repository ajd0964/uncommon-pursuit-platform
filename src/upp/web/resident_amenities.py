"""Amenities in the resident portal (decision 0042): what the community offers, with photos,
hours and house rules; each bookable amenity's availability for a chosen day; booking in a
few taps with the waiver, if one is needed, read and accepted; and the household's own
bookings, which it can cancel. A resident sees when an amenity is taken, never by whom."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from upp.amenity import service as am
from upp.notify import events
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, resident_door

router = APIRouter()

FLASHES.update(
    {
        "amenity_thanks": ("ok", "You're booked. It's on your account and in My Bookings."),
        "amenity_cancelled": ("ok", "Your booking is cancelled."),
    }
)


def _list(request: Request, d, problem: str | None = None, code: int = 200):
    ctx = _ctx(d, "amenities")
    home = ctx["home"]
    if home is None:
        return go("/")
    tz = ZoneInfo(home["time_zone"])
    now = datetime.now(UTC).astimezone(tz)
    conn = d.session.connection()
    items = am.register(conn, home["property_id"], now)
    for a in items:
        a["hours_lines"] = am.hours_lines(am.hours(conn, a["id"]))
    response = page(
        request,
        "resident/amenities.html",
        d,
        **ctx,
        items=items,
        mine=_mine(request, home["agreement_id"], tz, now),
        problem=problem,
    )
    response.status_code = code
    return response


def _mine(request: Request, agreement_id, tz, now) -> list[dict]:
    """The household's own bookings. Its agreement was confirmed above under row-level
    security (my_homes); the unit codes live in the inventory, which residents cannot read,
    so the list is read on the platform's own connection, for that agreement only."""
    with request.app.state.ledger.connect() as c:
        return am.my_bookings(c, agreement_id, tz, now)


@router.get("/amenities")
def amenities_page(request: Request):
    with resident_door(request) as d:
        return _list(request, d)


def _detail(request, d, amenity_id, day_raw=None, problem=None, code=200, form=None):
    ctx = _ctx(d, "amenities")
    home = ctx["home"]
    if home is None:
        return go("/")
    tz = ZoneInfo(home["time_zone"])
    now = datetime.now(UTC).astimezone(tz)
    conn = d.session.connection()
    a = am.amenity(conn, amenity_id, home["property_id"])
    if a is None or a["retired_at"] is not None:
        raise HTTPException(404)
    today = now.date()
    try:
        day = date.fromisoformat(day_raw) if day_raw else today
    except ValueError:
        day = today
    day = min(max(day, today), today + timedelta(days=a["lead_days"]))
    response = page(
        request,
        "resident/amenity.html",
        d,
        **ctx,
        a=a,
        hours_lines=am.hours_lines(a["hours"]),
        view=am.day_view(conn, a, day, tz) if a["access"] == "reserve" else None,
        free_units=(
            a["unit_count"]
            - len({x["space_id"] for x in am.taken(conn, a["id"], now, now + timedelta(days=1))})
        )
        if a["access"] == "rent"
        else None,
        day=day,
        today=today,
        days=[today + timedelta(days=i) for i in range(14)],
        last=today + timedelta(days=a["lead_days"]),
        unit_plural=am.UNIT_PLURAL,
        problem=problem,
        form=form or {},
    )
    response.status_code = code
    return response


@router.get("/amenities/{amenity_id}")
def amenity_page(request: Request, amenity_id: uuid.UUID, day: str | None = None):
    with resident_door(request) as d:
        return _detail(request, d, amenity_id, day)


@router.post("/amenities/{amenity_id}/book")
async def book(request: Request, amenity_id: uuid.UUID):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = _ctx(d, "amenities")["home"]
        if home is None:
            return go("/")
        # The amenity must be one this resident's community offers (row-level security).
        if am.amenity(d.session.connection(), amenity_id, home["property_id"]) is None:
            raise HTTPException(404)
        party = d.party_id
        actor = f"{d.name} (resident portal)"
    try:
        try:
            day = date.fromisoformat(form.get("day") or "")
        except ValueError:
            raise am.AmenityRefused("Please choose the day.") from None
        booking_id = am.book(
            request.app.state.ledger,
            amenity_id=amenity_id,
            agreement_id=home["agreement_id"],
            party_id=party,
            day=day,
            start=form.get("start"),
            end=form.get("end"),
            last_day=form.get("last_day") or None,
            guests=form.get("guests"),
            purpose=form.get("purpose"),
            channel="portal",
            waiver_accepted=form.get("waiver") == "yes",
            actor=actor,
            now=datetime.now(UTC),
        )
    except am.AmenityRefused as why:
        with resident_door(request) as d:
            return _detail(
                request, d, amenity_id, form.get("day"), problem=str(why), code=422, form=form
            )
    events.after(
        request,
        lambda s: events.booking_confirmed(s, events.sender_of(request), booking_id),
    )
    return go("/amenities", "amenity_thanks")


@router.post("/amenities/bookings/{booking_id}/cancel")
async def cancel(request: Request, booking_id: uuid.UUID):
    with resident_door(request) as d:
        await form_of(request, d)
        home = _ctx(d, "amenities")["home"]
        if home is None:
            return go("/")
        actor = f"{d.name} (resident portal)"
    try:
        am.cancel(
            request.app.state.ledger,
            booking_id,
            why="Cancelled by the resident",
            actor=actor,
            now=datetime.now(UTC),
            by_resident=True,
            agreement_id=home["agreement_id"],
        )
    except am.AmenityRefused as why:
        with resident_door(request) as d:
            return _list(request, d, problem=str(why), code=422)
    return go("/amenities", "amenity_cancelled")
