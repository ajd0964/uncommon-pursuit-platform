"""Amenities in the team console (decision 0042): the register of every amenity at the
property, each amenity's record (photos, hours, rules, terms, units, a week's calendar and
its bookings), booking on a household's behalf, and each booking's record, where it is
cancelled, a rental ended or a deposit settled. Residents book in the portal
(resident_amenities)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.amenity import service as am
from upp.fairhousing import service as fh
from upp.web.core import FLASHES, Door, door, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_detail import _prop_or_404

router = APIRouter()

FLASHES.update(
    {
        "amenity_added": ("ok", "Amenity added to the register."),
        "amenity_saved": ("ok", "Amenity saved."),
        "amenity_retired": ("ok", "Amenity retired. It stays on record with its bookings."),
        "hours_saved": ("ok", "Hours saved."),
        "photo_added": ("ok", "Photo added."),
        "photo_removed": ("ok", "Photo taken down."),
        "units_added": ("ok", "Units added to the inventory."),
        "unit_retired": ("ok", "Unit retired."),
        "amenity_booked": ("ok", "Booked. The charges are on the household's account."),
        "booking_cancelled": ("ok", "Booking cancelled and the unit released."),
        "rental_ended": ("ok", "Rental ended. The unit is free from the next day."),
        "deposit_settled": ("ok", "Deposit settled on the household's account."),
    }
)


def _now_at(prop: dict) -> datetime:
    return datetime.now(UTC).astimezone(ZoneInfo(prop["time_zone"]))


def _actor(d: Door) -> str:
    return d.name


def households(d: Door, prop: dict) -> list[dict]:
    """Current households at the property, by home site, for the booking form."""
    return [
        dict(r)
        for r in d.rows(
            "SELECT a.id, sp.code AS site, coalesce((SELECT string_agg(concat_ws(' ', "
            "p.given_name, p.family_name), ' & ') FROM agreement.agreement_party ap JOIN "
            "identity.party p ON p.id = ap.party_id WHERE ap.agreement_id = a.id AND "
            "ap.role = 'lessee'), a.reference) AS names FROM agreement.agreement a "
            "JOIN agreement.agreement_space x ON x.agreement_id = a.id "
            "JOIN inventory.space sp ON sp.id = x.space_id AND sp.space_type = 'lot' "
            "WHERE a.property_id = :p AND a.status NOT IN ('ended', 'cancelled') "
            "ORDER BY sp.code",
            p=prop["id"],
        )
    ]


# The register ----------------------------------------------------------------------------------


@router.get("/team/amenities")
def register_page(request: Request, show: str = "upcoming", problem: str | None = None):
    with team_door(request) as d:
        return _register(request, d, show)


def _register(request, d, show="upcoming", problem=None, code=200, form=None):
    prop = _prop_or_404(d)
    now = _now_at(prop)
    conn = d.session.connection()
    items = am.register(conn, prop["id"], now)
    for a in items:
        h = am.hours(conn, a["id"])
        span = h.get(now.isoweekday()) if h else None
        a["today"] = (
            "Rented by the month"
            if a["access"] == "rent"
            else "Open at all hours"
            if not h
            else (f"{am._clock(span[0])} to {am._clock(span[1])}" if span else "Closed today")
        )
    show = show if show in dict(am.SHOWS) else "upcoming"
    response = page(
        request,
        "team/amenities.html",
        d,
        **_base(d, "amenities"),
        items=items,
        s=am.summary(conn, prop["id"], now),
        bookings=am.bookings(conn, prop["id"], now, show=show),
        show=show,
        shows=am.SHOWS,
        kinds=am.KINDS,
        access=am.ACCESS,
        units=am.UNITS,
        problem=problem,
        form=form or {},
        now=now,
    )
    response.status_code = code
    return response


def _wording(d, property_id, form) -> None:
    """Read and log the words before anything is saved (decision 0053). Held words are
    committed to the Fair Housing record on their own, because the refusal that follows
    rolls the rest of the request back."""
    texts = [form.get(k) for k in ("name", "description", "rules", "waiver_text")]
    try:
        fh.guard(d.session.connection(), property_id, "amenity", *texts)
    except fh.WordingHeld as why:
        d.session.commit()
        raise am.AmenityRefused(str(why)) from None


@router.post("/team/amenities")
async def add_amenity(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            _wording(d, prop["id"], form)
            amenity_id = am.create(d.session.connection(), prop["id"], form)
        except am.AmenityRefused as why:
            d.session.rollback()
            return _register(
                request, d, problem=f"The amenity was not added. {why}", code=422, form=form
            )
    return go(f"/team/amenities/{amenity_id}", "amenity_added")


# One amenity -----------------------------------------------------------------------------------


def _amenity_or_404(d, prop, amenity_id) -> dict:
    a = am.amenity(d.session.connection(), amenity_id, prop["id"])
    if a is None:
        raise HTTPException(404, "No such amenity at this property.")
    return a


def _week_start(raw: str | None, today: date) -> date:
    try:
        day = date.fromisoformat(raw) if raw else today
    except ValueError:
        day = today
    return day - timedelta(days=day.weekday())


@router.get("/team/amenities/{amenity_id}")
def amenity_page(request: Request, amenity_id: uuid.UUID, week: str | None = None):
    with team_door(request) as d:
        return _amenity(request, d, amenity_id, week)


def _amenity(request, d, amenity_id, week=None, problem=None, code=200, panel=None):
    prop = _prop_or_404(d)
    a = _amenity_or_404(d, prop, amenity_id)
    now = _now_at(prop)
    tz = now.tzinfo
    conn = d.session.connection()
    first = _week_start(week, now.date())
    response = page(
        request,
        "team/amenity.html",
        d,
        **_base(d, "amenities"),
        a=a,
        hours_lines=am.hours_lines(a["hours"]),
        weekdays=am.WEEKDAYS,
        unit_rows=am.units(conn, a, now),
        week=am.week(conn, a, first, tz) if a["category_id"] else [],
        days=[first + timedelta(days=i) for i in range(7)],
        first=first,
        prev_week=first - timedelta(days=7),
        next_week=first + timedelta(days=7),
        upcoming=am.bookings(conn, prop["id"], now, show="upcoming", amenity_id=a["id"]),
        rentals=am.bookings(conn, prop["id"], now, show="rentals", amenity_id=a["id"])
        if a["access"] == "rent"
        else [],
        recent=am.bookings(conn, prop["id"], now, show="past", amenity_id=a["id"], limit=12),
        homes=households(d, prop) if a["access"] != "open" else [],
        kinds=am.KINDS,
        access=am.ACCESS,
        units=am.UNITS,
        unit_words=am.UNIT_WORDS,
        unit_plural=am.UNIT_PLURAL,
        now=now,
        today=now.date(),
        problem=problem,
        panel=panel,
    )
    response.status_code = code
    return response


def _change(request, d, amenity_id, fn, done, panel):
    prop = _prop_or_404(d)
    try:
        fn(prop)
    except am.AmenityRefused as why:
        d.session.rollback()
        return _amenity(request, d, amenity_id, problem=str(why), code=422, panel=panel)
    return go(f"/team/amenities/{amenity_id}#{panel}", done)


@router.post("/team/amenities/{amenity_id}/edit")
async def edit_amenity(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        return _change(
            request,
            d,
            amenity_id,
            lambda prop: (
                _wording(d, prop["id"], form),
                am.update(d.session.connection(), amenity_id, prop["id"], form),
            ),
            "amenity_saved",
            "edit",
        )


@router.post("/team/amenities/{amenity_id}/hours")
async def save_hours(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        return _change(
            request,
            d,
            amenity_id,
            lambda prop: am.set_hours(d.session.connection(), amenity_id, prop["id"], form),
            "hours_saved",
            "hours",
        )


@router.post("/team/amenities/{amenity_id}/photos")
async def add_photo(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        upload = form.get("photo")

        async def _read():
            if upload is None or not hasattr(upload, "read"):
                return b"", ""
            return await upload.read(), (upload.content_type or "")

        content, media = await _read()
        return _change(
            request,
            d,
            amenity_id,
            lambda prop: am.add_photo(
                d.session.connection(), amenity_id, prop["id"], content, media, form.get("caption")
            ),
            "photo_added",
            "photos",
        )


@router.post("/team/amenities/{amenity_id}/photos/{photo_id}/remove")
async def remove_photo(request: Request, amenity_id: uuid.UUID, photo_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        return _change(
            request,
            d,
            amenity_id,
            lambda prop: am.remove_photo(d.session.connection(), amenity_id, prop["id"], photo_id),
            "photo_removed",
            "photos",
        )


@router.post("/team/amenities/{amenity_id}/units")
async def add_units(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)

        def _do(prop):
            n = am._int(form.get("count"), "number of units", 1, 200, 1)
            am.add_units(d.session.connection(), amenity_id, prop["id"], n, form.get("prefix"))

        return _change(request, d, amenity_id, _do, "units_added", "units")


@router.post("/team/amenities/{amenity_id}/units/{space_id}/retire")
async def retire_unit(request: Request, amenity_id: uuid.UUID, space_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        return _change(
            request,
            d,
            amenity_id,
            lambda prop: am.retire_unit(d.session.connection(), amenity_id, prop["id"], space_id),
            "unit_retired",
            "units",
        )


@router.post("/team/amenities/{amenity_id}/retire")
async def retire_amenity(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            am.retire(d.session.connection(), amenity_id, prop["id"])
        except am.AmenityRefused as why:
            d.session.rollback()
            return _amenity(request, d, amenity_id, problem=str(why), code=422, panel="edit")
    return go("/team/amenities", "amenity_retired")


@router.post("/team/amenities/{amenity_id}/book")
async def book_for_household(request: Request, amenity_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        a = _amenity_or_404(d, prop, amenity_id)
        homes = {str(h["id"]) for h in households(d, prop)}
        actor = _actor(d)
        now = datetime.now(UTC)
    agreement = form.get("agreement_id") or ""
    try:
        if agreement not in homes:
            raise am.AmenityRefused("Choose the household the booking is for.")
        try:
            day = date.fromisoformat(form.get("day") or "")
        except ValueError:
            raise am.AmenityRefused("Choose the day.") from None
        booking_id = am.book(
            request.app.state.ledger,
            amenity_id=a["id"],
            agreement_id=uuid.UUID(agreement),
            party_id=None,
            day=day,
            start=form.get("start"),
            end=form.get("end"),
            last_day=form.get("last_day") or None,
            guests=form.get("guests"),
            purpose=form.get("purpose"),
            channel="team",
            waiver_accepted=form.get("waiver") == "yes",
            actor=actor,
            now=now,
        )
    except am.AmenityRefused as why:
        with team_door(request) as d:
            return _amenity(
                request, d, amenity_id, problem=f"Not booked. {why}", code=422, panel="book"
            )
    return go(f"/team/amenities/bookings/{booking_id}", "amenity_booked")


# Photos (team and residents; row-level security decides who sees which) ------------------------


@router.get("/amenity-photos/{photo_id}")
def photo(request: Request, photo_id: uuid.UUID):
    with door(request) as d:
        row = d.row(
            "SELECT ph.media_type, ph.content FROM amenity.photo ph JOIN amenity.amenity a "
            "ON a.id = ph.amenity_id WHERE ph.id = :ph AND ph.removed_at IS NULL",
            ph=photo_id,
        )
        if row is None:
            raise HTTPException(404)
        return Response(
            bytes(row["content"]),
            media_type=row["media_type"],
            headers={"Cache-Control": "private, max-age=3600"},
        )


# One booking -------------------------------------------------------------------------------------


@router.get("/team/amenities/bookings/{booking_id}")
def booking_page(request: Request, booking_id: uuid.UUID):
    with team_door(request) as d:
        return _booking(request, d, booking_id)


def _booking(request, d, booking_id, problem=None, code=200):
    prop = _prop_or_404(d)
    now = _now_at(prop)
    conn = d.session.connection()
    b = d.row(am.BOOKING_SQL + "WHERE b.id = :b AND b.property_id = :p", b=booking_id, p=prop["id"])
    if b is None:
        raise HTTPException(404, "No such booking at this property.")
    b = dict(b)
    b.update(am.describe(b, now.tzinfo))
    charges = d.rows(
        "SELECT c.id, c.description, c.amount, c.due_on, oc.open_amount, "
        "coalesce((SELECT sum(x.amount) FROM ledger.charge_credit x WHERE x.charge_id = c.id), "
        "0) AS credited FROM ledger.charge c JOIN ledger.open_charge oc ON oc.id = c.id "
        "WHERE c.id = ANY(CAST(:ids AS uuid[])) OR (CAST(:cs AS uuid) IS NOT NULL "
        "AND c.charge_schedule_id = :cs) ORDER BY c.due_on, c.created_at",
        ids=[x for x in (b["fee_charge_id"], b["deposit_charge_id"]) if x],
        cs=b["charge_schedule_id"],
    )
    a = am.amenity(conn, b["amenity_id"])
    response = page(
        request,
        "team/amenity_booking.html",
        d,
        **_base(d, "amenities"),
        b=b,
        a=a,
        charges=charges,
        now=now,
        today=now.date(),
        started=b["during"].lower <= now,
        over=b["during"].upper is not None and b["during"].upper <= now,
        in_time=now <= b["during"].lower - timedelta(hours=b["cancel_hours"]),
        problem=problem,
    )
    response.status_code = code
    return response


async def _booking_action(request, booking_id, fn, done):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        owned = d.value(
            "SELECT 1 FROM amenity.booking WHERE id = :b AND property_id = :p",
            b=booking_id,
            p=prop["id"],
        )
        if not owned:
            raise HTTPException(404, "No such booking at this property.")
        actor = _actor(d)
    try:
        fn(form, actor, prop)
    except am.AmenityRefused as why:
        with team_door(request) as d:
            return _booking(request, d, booking_id, problem=str(why), code=422)
    return go(f"/team/amenities/bookings/{booking_id}", done)


@router.post("/team/amenities/bookings/{booking_id}/cancel")
async def cancel_booking(request: Request, booking_id: uuid.UUID):
    def _do(form, actor, prop):
        am.cancel(
            request.app.state.ledger,
            booking_id,
            why=form.get("why"),
            actor=actor,
            now=datetime.now(UTC),
            credit_fee=form.get("credit_fee") == "yes",
        )

    return await _booking_action(request, booking_id, _do, "booking_cancelled")


@router.post("/team/amenities/bookings/{booking_id}/end")
async def end_rental(request: Request, booking_id: uuid.UUID):
    def _do(form, actor, prop):
        try:
            last = date.fromisoformat(form.get("last_day") or "")
        except ValueError:
            raise am.AmenityRefused("Give the rental's last day.") from None
        am.end_rental(
            request.app.state.ledger, booking_id, last_day=last, actor=actor, now=datetime.now(UTC)
        )

    return await _booking_action(request, booking_id, _do, "rental_ended")


@router.post("/team/amenities/bookings/{booking_id}/deposit")
async def settle_deposit(request: Request, booking_id: uuid.UUID):
    def _do(form, actor, prop):
        try:
            keep = Decimal((form.get("keep") or "0").replace("$", "").replace(",", "").strip())
        except InvalidOperation:
            raise am.AmenityRefused("The amount kept must be in dollars.") from None
        am.settle_deposit(
            request.app.state.ledger,
            booking_id,
            keep=keep,
            note=form.get("note"),
            actor=actor,
            now=datetime.now(UTC),
        )

    return await _booking_action(request, booking_id, _do, "deposit_settled")
