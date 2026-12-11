"""Amenities and rentable amenities (decision 0042).

The register: every amenity a property offers, with its photos, hours, rules and capacity.
An amenity is open (used without booking), reserved (by the hour, day or night) or rented
(by the month). A reservable or rentable amenity holds its units in the inventory, one
category with one space per unit, so a booking is an occupancy claim on the one calendar
and two bookings of the same unit can never overlap; the database refuses the second.

The booking engine: a booking bills its fee and refundable deposit to the household's
account as it is made, in the same unit of work as the claim. A monthly rental adds a line
to the household's lease, so the rent run bills it each month, and its first, part month is
billed at once. Cancelling credits the charges (ledger.charge_credit); nothing is deleted.
Residents book in the portal and the team books on their behalf; guests will use the same
engine once the guest door is built.

Rulings held for the owner's veto (decision 0042):
- A booking's fee and deposit are due the day it is booked.
- Cancelling at least `cancel_hours` before the start (48 by default) credits the fee; later,
  the fee stands unless the team credits it, which is recorded with its reason. The deposit
  is always credited on cancellation.
- A deposit is returned as a credit on the household's account once the team has checked
  the amenity after use; any part kept is recorded with its reason as a damage recovery.
- Nightly stays run from 3 PM to 11 AM. Day bookings hold whole calendar days.
- Residents book from `notice_hours` (24 by default) to `lead_days` (90 by default) ahead;
  the team may book inside the notice window.
- Only a current household can book (residents for now; guests later).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text

from upp.db import set_context

CENT = Decimal("0.01")
ZERO = Decimal("0")

KINDS = (
    ("clubhouse", "Clubhouse"),
    ("pool", "Pool"),
    ("fitness", "Fitness Room"),
    ("playground", "Playground"),
    ("dog_park", "Dog Park"),
    ("sport_court", "Sport Court"),
    ("laundry", "Laundry"),
    ("storage", "Storage"),
    ("rv_boat", "RV and Boat Storage"),
    ("garage", "Garage"),
    ("parking", "Parking"),
    ("guest_suite", "Guest Suite"),
    ("event_space", "Event Space"),
    ("business_center", "Business Center"),
    ("trail", "Trail"),
    ("shelter", "Storm Shelter"),
    ("other", "Other"),
)
KIND_WORDS = dict(KINDS)
ACCESS = (
    ("open", "Open to Residents"),
    ("reserve", "Reserved by Time"),
    ("rent", "Rented Monthly"),
)
ACCESS_WORDS = dict(ACCESS)
UNITS = (("hour", "Hour"), ("day", "Day"), ("night", "Night"), ("month", "Month"))
UNIT_WORDS = dict(UNITS)
UNIT_PLURAL = {"hour": "hours", "day": "days", "night": "nights", "month": "months"}
WEEKDAYS = (
    (1, "Monday"),
    (2, "Tuesday"),
    (3, "Wednesday"),
    (4, "Thursday"),
    (5, "Friday"),
    (6, "Saturday"),
    (7, "Sunday"),
)
CHECK_IN = time(15)
CHECK_OUT = time(11)
# The space each kind of amenity unit is in the inventory.
SPACE_TYPE = {"event_space": "event_space", "clubhouse": "event_space"}

REVENUE = "Amenity revenue"
DEPOSITS = "Amenity deposits held"


def _fair_housing(values: dict) -> None:
    """Amenity rules and descriptions are written for every resident (decision 0053): an
    age, sex or household rule is held, with the reason. The console reads and logs the
    words first (upp.fairhousing.service.guard)."""
    from upp.fairhousing.service import WordingHeld, floor

    try:
        floor(values.get("name"), values.get("description"), values.get("rules"),
              values.get("waiver_text"))  # fmt: skip
    except WordingHeld as held:
        raise AmenityRefused(str(held)) from None


class AmenityRefused(ValueError):
    """A change or booking the platform will not make, with the reason in plain words."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def _rows(conn, sql: str, **params) -> list[dict]:
    return [dict(r) for r in _q(conn, sql, **params).mappings().all()]


def _row(conn, sql: str, **params) -> dict | None:
    r = _q(conn, sql, **params).mappings().one_or_none()
    return dict(r) if r else None


def _clean(v, limit: int) -> str | None:
    v = (v or "").strip()
    return v[:limit] if v else None


def _money(v, what: str) -> Decimal:
    raw = str(v if v is not None else "").replace("$", "").replace(",", "").strip() or "0"
    try:
        m = Decimal(raw).quantize(CENT, ROUND_HALF_UP)
    except ArithmeticError:
        raise AmenityRefused(f"The {what} must be an amount in dollars.") from None
    if m < 0:
        raise AmenityRefused(f"The {what} cannot be below zero.")
    return m


def _int(v, what: str, lo: int, hi: int, default: int | None = None) -> int | None:
    raw = str(v if v is not None else "").strip()
    if not raw:
        return default
    try:
        n = int(raw)
    except ValueError:
        raise AmenityRefused(f"The {what} must be a whole number.") from None
    if not lo <= n <= hi:
        raise AmenityRefused(f"The {what} must be from {lo} to {hi}.")
    return n


def money_words(m: Decimal) -> str:
    return f"${m:,.2f}".replace(".00", "")


def price_words(a: dict) -> str:
    if a["access"] == "open":
        return "Included"
    if not a["fee"]:
        return "No charge"
    return f"{money_words(a['fee'])} per {UNIT_WORDS[a['unit']].lower()}"


# The register: reading -----------------------------------------------------------------------


AMENITY_SQL = """
SELECT a.*,
  CASE WHEN a.category_id IS NULL THEN 0 ELSE amenity.unit_count(a.category_id) END
     AS unit_count,
  (SELECT count(*) FROM amenity.photo ph WHERE ph.amenity_id = a.id
     AND ph.removed_at IS NULL) AS photo_count,
  (SELECT ph.id FROM amenity.photo ph WHERE ph.amenity_id = a.id AND ph.removed_at IS NULL
     ORDER BY ph.added_at LIMIT 1) AS cover_id
FROM amenity.amenity a
"""


def register(conn, property_id: uuid.UUID, now: datetime) -> list[dict]:
    """Every amenity in service at the property, with its units and what is booked now."""
    rows = _rows(
        conn,
        AMENITY_SQL + "WHERE a.property_id = :p AND a.retired_at IS NULL "
        "ORDER BY a.position, a.name",
        p=property_id,
    )
    for a in rows:
        a["kind_words"] = KIND_WORDS[a["kind"]]
        a["access_words"] = ACCESS_WORDS[a["access"]]
        a["price"] = price_words(a)
        a["in_use"] = 0
        a["upcoming"] = 0
        if a["access"] != "open":
            u = _row(
                conn,
                "SELECT count(DISTINCT c.space_id) FILTER (WHERE c.during @> CAST(:now AS "
                "timestamptz)) AS in_use, count(*) FILTER (WHERE lower(c.during) > :now) "
                "AS upcoming FROM inventory.occupancy_claim c JOIN inventory.space s "
                "ON s.id = c.space_id WHERE s.category_id = :c AND c.released_at IS NULL "
                "AND (upper_inf(c.during) OR upper(c.during) > :now)",
                c=a["category_id"],
                now=now,
            )
            a["in_use"], a["upcoming"] = u["in_use"], u["upcoming"]
    return rows


def amenity(conn, amenity_id: uuid.UUID, property_id: uuid.UUID | None = None) -> dict | None:
    a = _row(
        conn,
        AMENITY_SQL + "WHERE a.id = :a AND (CAST(:p AS uuid) IS NULL OR a.property_id = :p)",
        a=amenity_id,
        p=property_id,
    )
    if a is None:
        return None
    a["kind_words"] = KIND_WORDS[a["kind"]]
    a["access_words"] = ACCESS_WORDS[a["access"]]
    a["price"] = price_words(a)
    a["hours"] = hours(conn, amenity_id)
    a["photos"] = _rows(
        conn,
        "SELECT id, caption, added_at FROM amenity.photo WHERE amenity_id = :a "
        "AND removed_at IS NULL ORDER BY added_at",
        a=amenity_id,
    )
    return a


def hours(conn, amenity_id: uuid.UUID) -> dict[int, tuple[time, time]]:
    return {
        r["weekday"]: (r["opens"], r["closes"])
        for r in _rows(
            conn,
            "SELECT weekday, opens, closes FROM amenity.opening WHERE amenity_id = :a",
            a=amenity_id,
        )
    }


def _clock(t: time) -> str:
    if t == time(0):
        return "Midnight"
    if t == time(12):
        return "Noon"
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}".replace(":00 ", " ")


def hours_lines(h: dict[int, tuple[time, time]]) -> list[tuple[str, str]]:
    """Opening hours as lines, with runs of days that share hours folded together."""
    if not h:
        return [("Every day", "Open at all hours")]
    out: list[tuple[str, str]] = []
    run: list[int] = []
    for day, _ in WEEKDAYS:
        same = run and h.get(day) == h.get(run[0])
        if run and not same:
            out.append(_hours_run(run, h))
            run = []
        run.append(day)
    out.append(_hours_run(run, h))
    return out


def _hours_run(run: list[int], h) -> tuple[str, str]:
    names = dict(WEEKDAYS)
    label = names[run[0]] if len(run) == 1 else f"{names[run[0]][:3]} to {names[run[-1]][:3]}"
    if len(run) == 7:
        label = "Every day"
    span = h.get(run[0])
    return (label, f"{_clock(span[0])} to {_clock(span[1])}" if span else "Closed")


def units(conn, amenity_row: dict, now: datetime) -> list[dict]:
    """The amenity's units with whoever holds each one now (a rental or a booking)."""
    if not amenity_row["category_id"]:
        return []
    return _rows(
        conn,
        "SELECT s.id, s.code, s.name, b.id AS booking_id, b.reference, b.kind, b.during, "
        "  b.rate, b.agreement_id, concat_ws(' ', p.given_name, p.family_name) AS holder, "
        "  (SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp "
        "    ON sp.id = x.space_id WHERE x.agreement_id = b.agreement_id "
        "    AND sp.space_type = 'lot' ORDER BY x.id LIMIT 1) AS home_site "
        "FROM inventory.space s "
        "LEFT JOIN inventory.occupancy_claim c ON c.space_id = s.id AND c.released_at IS NULL "
        "  AND c.during @> CAST(:now AS timestamptz) "
        "LEFT JOIN amenity.booking b ON b.claim_id = c.id "
        "LEFT JOIN identity.party p ON p.id = b.party_id "
        "WHERE s.category_id = :c AND s.retired_at IS NULL ORDER BY s.code",
        c=amenity_row["category_id"],
        now=now,
    )


BOOKING_SQL = """
SELECT b.*, a.name AS amenity, a.code AS amenity_code, a.kind AS amenity_kind, a.unit,
  a.cancel_hours, s.code AS unit_code, s.name AS unit_name,
  concat_ws(' ', p.given_name, p.family_name) AS holder,
  (SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp ON sp.id = x.space_id
    WHERE x.agreement_id = b.agreement_id AND sp.space_type = 'lot' ORDER BY x.id LIMIT 1)
    AS home_site,
  (SELECT cp.value FROM identity.contact_point cp WHERE cp.party_id = b.party_id
    AND cp.retired_at IS NULL AND cp.channel IN ('sms', 'voice')
    ORDER BY cp.channel = 'sms' DESC LIMIT 1) AS phone,
  (SELECT cp.value FROM identity.contact_point cp WHERE cp.party_id = b.party_id
    AND cp.retired_at IS NULL AND cp.channel = 'email' LIMIT 1) AS email
FROM amenity.booking b
JOIN amenity.amenity a ON a.id = b.amenity_id
JOIN inventory.space s ON s.id = b.space_id
JOIN identity.party p ON p.id = b.party_id
"""

SHOWS = (
    ("upcoming", "Upcoming"),
    ("today", "Today"),
    ("rentals", "Rentals"),
    ("deposits", "Deposits to Settle"),
    ("past", "Past"),
    ("cancelled", "Cancelled"),
)


def bookings(
    conn,
    property_id: uuid.UUID,
    now: datetime,
    *,
    show: str = "upcoming",
    amenity_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    limit: int = 200,
) -> list[dict]:
    tz = now.tzinfo
    day0 = datetime.combine(now.astimezone(tz).date(), time(0), tz)
    where = {
        "upcoming": "b.status = 'confirmed' AND b.kind = 'booking' "
        "AND upper(b.during) > CAST(:now AS timestamptz)",
        "today": "b.status = 'confirmed' AND b.during && tstzrange(:d0, :d1)",
        "rentals": "b.kind = 'rental' AND b.status = 'confirmed'",
        "deposits": "b.status = 'confirmed' AND b.deposit_status = 'held' "
        "AND NOT upper_inf(b.during) AND upper(b.during) <= CAST(:now AS timestamptz)",
        "past": "b.status IN ('confirmed', 'ended') AND NOT upper_inf(b.during) "
        "AND upper(b.during) <= CAST(:now AS timestamptz)",
        "cancelled": "b.status = 'cancelled'",
        "all": "true",
    }.get(show, "true")
    order = "lower(b.during) DESC" if show in ("past", "cancelled", "all") else "lower(b.during)"
    rows = _rows(
        conn,
        BOOKING_SQL + f"WHERE b.property_id = :p AND {where} "
        "AND (CAST(:am AS uuid) IS NULL OR b.amenity_id = :am) "
        "AND (CAST(:ag AS uuid) IS NULL OR b.agreement_id = :ag) "
        f"ORDER BY {order} LIMIT :n",
        p=property_id,
        now=now,
        d0=day0,
        d1=day0 + timedelta(days=1),
        am=amenity_id,
        ag=agreement_id,
        n=limit,
    )
    for b in rows:
        b.update(describe(b, tz))
    return rows


def my_bookings(conn, agreement_id: uuid.UUID, tz: ZoneInfo, now: datetime) -> list[dict]:
    rows = _rows(
        conn,
        BOOKING_SQL + "WHERE b.agreement_id = :a AND (b.status = 'confirmed' AND "
        "(upper_inf(b.during) OR upper(b.during) > :now) OR b.booked_at > :recent) "
        "ORDER BY b.status <> 'confirmed', lower(b.during)",
        a=agreement_id,
        now=now,
        recent=now - timedelta(days=30),
    )
    for b in rows:
        b.update(describe(b, tz))
        b["can_cancel"] = (
            b["status"] == "confirmed" and b["kind"] == "booking" and b["during"].lower > now
        )
        b["free_cancel"] = b["can_cancel"] and now <= b["during"].lower - timedelta(
            hours=b["cancel_hours"]
        )
    return rows


def describe(b: dict, tz: ZoneInfo) -> dict:
    """When a booking runs, in words, in the property's time."""
    start = b["during"].lower.astimezone(tz)
    end = b["during"].upper.astimezone(tz) if b["during"].upper else None
    unit = b["unit"]
    if b["kind"] == "rental":
        when = f"From {start:%b} {start.day}, {start.year}"
        if end:
            last = end - timedelta(days=1)
            when = f"{start:%b} {start.day} to {last:%b} {last.day}, {last.year}"
    elif unit == "hour":
        when = f"{start:%a, %b} {start.day} · {_clock(start.time())} to {_clock(end.time())}"
    elif unit == "night":
        when = f"{start:%a, %b} {start.day} to {end:%a, %b} {end.day} · check-in 3 PM"
    else:
        last = end - timedelta(days=1)
        when = (
            f"{start:%a, %b} {start.day}"
            if last.date() == start.date()
            else f"{start:%a, %b} {start.day} to {last:%a, %b} {last.day}"
        )
    n = b["units"].normalize() if isinstance(b["units"], Decimal) else b["units"]
    qty = f"{n:f}".rstrip("0").rstrip(".") if isinstance(n, Decimal) else str(n)
    word = UNIT_WORDS.get(unit, "").lower()
    length = (
        "Monthly"
        if b["kind"] == "rental"
        else f"{qty} {word if qty == '1' else UNIT_PLURAL.get(unit, '')}"
    )
    return {"when": when, "length": length, "start": start, "end": end}


def taken(conn, amenity_id: uuid.UUID, frm: datetime, to: datetime) -> list[dict]:
    """Busy times of an amenity's units, without who holds them (portal and team)."""
    return _rows(
        conn,
        "SELECT space_id, during, mine FROM amenity.taken(:a, tstzrange(:f, :t)) "
        "ORDER BY lower(during)",
        a=amenity_id,
        f=frm,
        t=to,
    )


def day_view(conn, a: dict, day: date, tz: ZoneInfo) -> dict:
    """One day of an amenity for the portal and the team: hours, units free all day, and
    the busy stretches across its units."""
    d0 = datetime.combine(day, time(0), tz)
    d1 = d0 + timedelta(days=1)
    busy = taken(conn, a["id"], d0, d1)
    span = a["hours"].get(day.isoweekday()) if a["hours"] else (time(0), time(0))
    stretches = []
    for x in busy:
        lo = x["during"].lower.astimezone(tz)
        hi = x["during"].upper.astimezone(tz) if x["during"].upper else None
        stretches.append(
            {
                "from": "Before" if lo <= d0 else _clock(lo.time()),
                "to": "Late" if hi is None or hi >= d1 else _clock(hi.time()),
                "mine": x["mine"],
                "whole": lo <= d0 and (hi is None or hi >= d1),
            }
        )
    busy_units = {x["space_id"] for x in busy}
    return {
        "day": day,
        "open": span is not None or not a["hours"],
        "span": span,
        "span_words": (f"{_clock(span[0])} to {_clock(span[1])}" if span else "Closed"),
        "units": a["unit_count"],
        "free_all_day": a["unit_count"] - len(busy_units),
        "busy": stretches,
    }


def week(conn, a: dict, first: date, tz: ZoneInfo) -> list[dict]:
    """Seven days of an amenity, unit by unit, for the team's calendar view."""
    d0 = datetime.combine(first, time(0), tz)
    d7 = d0 + timedelta(days=7)
    unit_rows = _rows(
        conn,
        "SELECT id, code, name FROM inventory.space WHERE category_id = :c "
        "AND retired_at IS NULL ORDER BY code",
        c=a["category_id"],
    )
    claims = _rows(
        conn,
        "SELECT c.space_id, c.during, c.reason::text AS reason, b.id AS booking_id, "
        "  b.reference, concat_ws(' ', p.given_name, p.family_name) AS holder "
        "FROM inventory.occupancy_claim c JOIN inventory.space s ON s.id = c.space_id "
        "LEFT JOIN amenity.booking b ON b.claim_id = c.id "
        "LEFT JOIN identity.party p ON p.id = b.party_id "
        "WHERE s.category_id = :c AND c.released_at IS NULL AND c.during && tstzrange(:f, :t) "
        "ORDER BY lower(c.during)",
        c=a["category_id"],
        f=d0,
        t=d7,
    )
    days = [first + timedelta(days=i) for i in range(7)]
    out = []
    for u in unit_rows:
        cells = []
        for day in days:
            c0 = datetime.combine(day, time(0), tz)
            c1 = c0 + timedelta(days=1)
            items = []
            for c in claims:
                if c["space_id"] != u["id"]:
                    continue
                lo, hi = c["during"].lower, c["during"].upper
                if lo >= c1 or (hi is not None and hi <= c0):
                    continue
                lo_l = lo.astimezone(tz)
                hi_l = hi.astimezone(tz) if hi else None
                whole = lo_l <= c0 and (hi_l is None or hi_l >= c1)
                items.append(
                    {
                        "booking_id": c["booking_id"],
                        "reference": c["reference"],
                        "holder": c["holder"] or c["reason"].replace("_", " ").capitalize(),
                        "span": "All day"
                        if whole
                        else f"{_clock(max(lo_l, c0).time())} to "
                        + ("Late" if hi_l is None or hi_l >= c1 else _clock(hi_l.time())),
                    }
                )
            cells.append(items)
        out.append({"unit": u, "cells": cells})
    return out


def summary(conn, property_id: uuid.UUID, now: datetime) -> dict:
    """The property's amenity figures, for the register, the record and the dashboards."""
    tz = now.tzinfo
    day0 = datetime.combine(now.astimezone(tz).date(), time(0), tz)
    r = _row(
        conn,
        "SELECT "
        " (SELECT count(*) FROM amenity.amenity WHERE property_id = :p AND retired_at IS NULL)"
        "   AS amenities, "
        " (SELECT count(*) FROM amenity.amenity WHERE property_id = :p AND retired_at IS NULL "
        "   AND access <> 'open') AS bookable, "
        " (SELECT count(*) FROM amenity.booking WHERE property_id = :p AND status = 'confirmed' "
        "   AND kind = 'booking' AND during && tstzrange(:d0, :d1)) AS today, "
        " (SELECT count(*) FROM amenity.booking WHERE property_id = :p AND status = 'confirmed' "
        "   AND kind = 'booking' AND lower(during) > :now "
        "   AND lower(during) < CAST(:now AS timestamptz) + interval '7 days') AS next7, "
        " (SELECT count(*) FROM amenity.booking WHERE property_id = :p AND status = 'confirmed' "
        "   AND kind = 'rental' AND (upper_inf(during) OR upper(during) > :now)) AS rentals, "
        " (SELECT coalesce(sum(rate), 0) FROM amenity.booking WHERE property_id = :p "
        "   AND status = 'confirmed' AND kind = 'rental' "
        "   AND (upper_inf(during) OR upper(during) > :now)) AS rental_monthly, "
        " (SELECT count(*) FROM inventory.space s JOIN amenity.amenity a "
        "   ON a.category_id = s.category_id WHERE a.property_id = :p AND a.access = 'rent' "
        "   AND a.retired_at IS NULL AND s.retired_at IS NULL) AS rental_units, "
        " (SELECT count(*) FROM amenity.booking WHERE property_id = :p AND status = 'confirmed' "
        "   AND deposit_status = 'held' AND NOT upper_inf(during) AND upper(during) <= :now) "
        "   AS deposits_due, "
        " (SELECT coalesce(sum(deposit - deposit_kept), 0) FROM amenity.booking "
        "   WHERE property_id = :p AND deposit_status = 'held') AS deposits_held",
        p=property_id,
        now=now,
        d0=day0,
        d1=day0 + timedelta(days=1),
    )
    r["rental_occupancy"] = (
        (Decimal(100) * r["rentals"] / r["rental_units"]) if r["rental_units"] else None
    )
    return r


# The register: writing (the team's session, under row-level security) -----------------------


def _code(raw: str | None) -> str:
    code = re.sub(r"[^A-Z0-9_-]", "", (raw or "").upper().replace(" ", "-"))[:16]
    if not code or not code[0].isalnum():
        raise AmenityRefused("Give the amenity a short code of letters and numbers, like POOL.")
    return code


def _policy(form: dict) -> dict:
    access = form.get("access") or "open"
    if access not in ACCESS_WORDS:
        raise AmenityRefused("Choose whether the amenity is open, reserved or rented.")
    unit = form.get("unit") or None
    if access == "open":
        unit = None
    elif access == "rent":
        unit = "month"
    elif unit not in ("hour", "day", "night"):
        raise AmenityRefused("Choose whether it is reserved by the hour, day or night.")
    waiver_required = form.get("waiver_required") in ("yes", "on", "true", True)
    waiver_title = _clean(form.get("waiver_title"), 120)
    waiver_text = _clean(form.get("waiver_text"), 8000)
    if waiver_required and not (waiver_title and waiver_text):
        raise AmenityRefused("A waiver needs its title and its words.")
    min_units = _int(form.get("min_units"), "shortest booking", 1, 1000, 1)
    max_units = _int(form.get("max_units"), "longest booking", 1, 1000)
    if max_units is not None and max_units < min_units:
        raise AmenityRefused("The longest booking cannot be shorter than the shortest.")
    return {
        "access": access,
        "unit": unit,
        "fee": _money(form.get("fee"), "fee") if access != "open" else ZERO,
        "deposit": _money(form.get("deposit"), "deposit") if access != "open" else ZERO,
        "min_units": min_units,
        "max_units": max_units,
        "lead_days": _int(form.get("lead_days"), "booking window", 1, 730, 90),
        "notice_hours": _int(form.get("notice_hours"), "notice", 0, 720, 24),
        "cancel_hours": _int(form.get("cancel_hours"), "cancellation window", 0, 720, 48),
        "residents_book": form.get("residents_book", "yes") in ("yes", "on", "true", True),
        "waiver_required": waiver_required,
        "waiver_title": waiver_title,
        "waiver_text": waiver_text,
    }


def _details(form: dict) -> dict:
    name = _clean(form.get("name"), 80)
    if not name:
        raise AmenityRefused("Give the amenity its name.")
    kind = form.get("kind") or "other"
    if kind not in KIND_WORDS:
        raise AmenityRefused("Choose what kind of amenity it is.")
    return {
        "name": name,
        "kind": kind,
        "description": _clean(form.get("description"), 1200),
        "location": _clean(form.get("location"), 120),
        "capacity": _int(form.get("capacity"), "capacity", 1, 5000),
        "rules": _clean(form.get("rules"), 4000),
    }


def create(conn, property_id: uuid.UUID, form: dict) -> uuid.UUID:
    """A new amenity. A reservable or rentable one gets its units in the inventory: one
    category under the amenity's code and the number of units asked for (one by default)."""
    values = {**_details(form), **_policy(form)}
    _fair_housing(values)
    code = _code(form.get("code") or values["name"])
    if _q(
        conn,
        "SELECT 1 FROM amenity.amenity WHERE property_id = :p AND code = :c",
        p=property_id,
        c=code,
    ).first():
        raise AmenityRefused(f"The code {code} is already in use at this property.")
    category = None
    if values["access"] != "open":
        category = _new_category(conn, property_id, code, values["name"])
    amenity_id = _q(
        conn,
        "INSERT INTO amenity.amenity (property_id, code, name, kind, description, location, "
        "capacity, rules, access, unit, fee, deposit, min_units, max_units, lead_days, "
        "notice_hours, cancel_hours, residents_book, waiver_required, waiver_title, "
        "waiver_text, category_id, position) VALUES (:p, :code, :name, :kind, :description, "
        ":location, :capacity, :rules, :access, :unit, :fee, :deposit, :min_units, "
        ":max_units, :lead_days, :notice_hours, :cancel_hours, :residents_book, "
        ":waiver_required, :waiver_title, :waiver_text, :cat, (SELECT coalesce(max(position), "
        "0) + 1 FROM amenity.amenity WHERE property_id = :p)) RETURNING id",
        p=property_id,
        code=code,
        cat=category,
        **values,
    ).scalar_one()
    if category is not None:
        count = _int(form.get("unit_count"), "number of units", 1, 500, 1)
        add_units(conn, amenity_id, property_id, count, form.get("unit_prefix"))
    return amenity_id


def _new_category(conn, property_id, code, name) -> uuid.UUID:
    cat_code = f"AM-{code}"[:16]
    return _q(
        conn,
        "INSERT INTO inventory.space_category (property_id, code, name) VALUES (:p, :c, :n) "
        "RETURNING id",
        p=property_id,
        c=cat_code,
        n=name,
    ).scalar_one()


def update(conn, amenity_id: uuid.UUID, property_id: uuid.UUID, form: dict) -> None:
    a = amenity(conn, amenity_id, property_id)
    if a is None:
        raise AmenityRefused("That amenity is not on this property's register.")
    values = {**_details(form), **_policy(form)}
    _fair_housing(values)
    if values["access"] != a["access"] and a["access"] != "open":
        live = _q(
            conn,
            "SELECT count(*) FROM amenity.booking WHERE amenity_id = :a AND status = "
            "'confirmed' AND (upper_inf(during) OR upper(during) > now())",
            a=amenity_id,
        ).scalar_one()
        if live:
            raise AmenityRefused(
                "This amenity has bookings still to come, so how it is booked cannot change "
                "until they are over or cancelled."
            )
    category = a["category_id"]
    if values["access"] != "open" and category is None:
        category = _new_category(conn, property_id, a["code"], values["name"])
    status = form.get("status") or a["status"]
    if status not in ("open", "closed"):
        status = a["status"]
    _q(
        conn,
        "UPDATE amenity.amenity SET name = :name, kind = :kind, description = :description, "
        "location = :location, capacity = :capacity, rules = :rules, access = :access, "
        "unit = :unit, fee = :fee, deposit = :deposit, min_units = :min_units, "
        "max_units = :max_units, lead_days = :lead_days, notice_hours = :notice_hours, "
        "cancel_hours = :cancel_hours, residents_book = :residents_book, "
        "waiver_required = :waiver_required, waiver_title = :waiver_title, "
        "waiver_text = :waiver_text, category_id = :cat, status = :status, "
        "status_note = :note WHERE id = :a",
        a=amenity_id,
        cat=category,
        status=status,
        note=_clean(form.get("status_note"), 240) if status == "closed" else None,
        **values,
    )
    if category is not None and a["category_id"] is None:
        add_units(conn, amenity_id, property_id, 1, None)


def add_units(conn, amenity_id, property_id, count: int, prefix: str | None) -> list[str]:
    a = _row(
        conn,
        "SELECT code, kind, access, category_id FROM amenity.amenity WHERE id = :a "
        "AND property_id = :p",
        a=amenity_id,
        p=property_id,
    )
    if a is None or a["category_id"] is None:
        raise AmenityRefused("Only a reservable or rentable amenity has units.")
    mode = "amenity_rental" if a["access"] == "rent" else "amenity_booking"
    space_type = SPACE_TYPE.get(a["kind"], "amenity")
    prefix = re.sub(r"[^A-Z0-9-]", "", (prefix or a["code"]).upper())[:10] or a["code"]
    have = _q(
        conn,
        "SELECT count(*) FROM inventory.space WHERE category_id = :c",
        c=a["category_id"],
    ).scalar_one()
    made = []
    n = have
    while len(made) < count:
        n += 1
        code = f"{prefix}-{n:02d}"
        if _q(
            conn,
            "SELECT 1 FROM inventory.space WHERE property_id = :p AND code = :c",
            p=property_id,
            c=code,
        ).first():
            continue
        _q(
            conn,
            "INSERT INTO inventory.space (property_id, space_type, code, name, category_id, "
            "occupancy_modes) VALUES (:p, CAST(:t AS inventory.space_type), :c, :n, :cat, "
            "ARRAY[CAST(:m AS inventory.occupancy_mode)])",
            p=property_id,
            t=space_type,
            c=code,
            n=f"{a['code']} {n}" if count + have > 1 else None,
            cat=a["category_id"],
            m=mode,
        )
        made.append(code)
    return made


def retire_unit(conn, amenity_id, property_id, space_id: uuid.UUID) -> None:
    a = amenity(conn, amenity_id, property_id)
    if a is None or a["category_id"] is None:
        raise AmenityRefused("That unit is not part of this amenity.")
    busy = _q(
        conn,
        "SELECT count(*) FROM inventory.occupancy_claim WHERE space_id = :s "
        "AND released_at IS NULL AND (upper_inf(during) OR upper(during) > now())",
        s=space_id,
    ).scalar_one()
    if busy:
        raise AmenityRefused("This unit is booked or rented; end or cancel that first.")
    n = _q(
        conn,
        "UPDATE inventory.space SET retired_at = clock_timestamp() WHERE id = :s "
        "AND category_id = :c AND retired_at IS NULL",
        s=space_id,
        c=a["category_id"],
    ).rowcount
    if not n:
        raise AmenityRefused("That unit is not part of this amenity.")


def set_hours(conn, amenity_id, property_id, form: dict) -> None:
    """The week's hours from the form: for each weekday, opens and closes, or closed."""
    if amenity(conn, amenity_id, property_id) is None:
        raise AmenityRefused("That amenity is not on this property's register.")
    rows = []
    if form.get("always") not in ("yes", "on"):
        for day, name in WEEKDAYS:
            if form.get(f"closed_{day}") in ("yes", "on"):
                continue
            o, c = form.get(f"opens_{day}"), form.get(f"closes_{day}")
            if not o and not c:
                continue
            try:
                opens, closes = time.fromisoformat(o), time.fromisoformat(c)
            except (TypeError, ValueError):
                raise AmenityRefused(f"Give {name}'s opening and closing times.") from None
            if not (closes > opens or closes == time(0)):
                raise AmenityRefused(f"On {name}, closing must come after opening.")
            rows.append((day, opens, closes))
        if not rows:
            raise AmenityRefused(
                "Give at least one day's hours, or mark the amenity open at all hours."
            )
    _q(conn, "DELETE FROM amenity.opening WHERE amenity_id = :a", a=amenity_id)
    for day, opens, closes in rows:
        _q(
            conn,
            "INSERT INTO amenity.opening (amenity_id, weekday, opens, closes) "
            "VALUES (:a, :d, :o, :c)",
            a=amenity_id,
            d=day,
            o=opens,
            c=closes,
        )


PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}


def add_photo(conn, amenity_id, property_id, content: bytes, media_type: str, caption) -> None:
    if amenity(conn, amenity_id, property_id) is None:
        raise AmenityRefused("That amenity is not on this property's register.")
    if media_type not in PHOTO_TYPES:
        raise AmenityRefused("A photo must be a JPEG, PNG or WebP image.")
    if not content or len(content) > 15_000_000:
        raise AmenityRefused("A photo must be under 15 MB.")
    _q(
        conn,
        "INSERT INTO amenity.photo (amenity_id, media_type, content, caption) "
        "VALUES (:a, :m, :c, :cap)",
        a=amenity_id,
        m=media_type,
        c=content,
        cap=_clean(caption, 160),
    )


def remove_photo(conn, amenity_id, property_id, photo_id) -> None:
    if amenity(conn, amenity_id, property_id) is None:
        raise AmenityRefused("That amenity is not on this property's register.")
    _q(
        conn,
        "UPDATE amenity.photo SET removed_at = clock_timestamp() WHERE id = :ph "
        "AND amenity_id = :a AND removed_at IS NULL",
        ph=photo_id,
        a=amenity_id,
    )


def retire(conn, amenity_id, property_id) -> None:
    live = _q(
        conn,
        "SELECT count(*) FROM amenity.booking WHERE amenity_id = :a AND status = 'confirmed' "
        "AND (upper_inf(during) OR upper(during) > now())",
        a=amenity_id,
    ).scalar_one()
    if live:
        raise AmenityRefused("This amenity has bookings or rentals still running.")
    _q(
        conn,
        "UPDATE amenity.amenity SET retired_at = clock_timestamp() WHERE id = :a "
        "AND property_id = :p",
        a=amenity_id,
        p=property_id,
    )


# The booking engine (the ledger's unit of work) -----------------------------------------------


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime | None
    units: Decimal


def window(a: dict, tz: ZoneInfo, day: date, *, start=None, end=None, last_day=None) -> Window:
    """The stretch a booking holds, in the property's time, and how many units it is."""
    unit = a["unit"]
    if unit == "month":
        return Window(datetime.combine(day, time(0), tz), None, Decimal(1))
    if unit == "hour":
        try:
            t0 = start if isinstance(start, time) else time.fromisoformat(start or "")
            t1 = end if isinstance(end, time) else time.fromisoformat(end or "")
        except ValueError:
            raise AmenityRefused("Choose a start and end time.") from None
        s = datetime.combine(day, t0, tz)
        e = datetime.combine(day + timedelta(days=1) if t1 == time(0) else day, t1, tz)
        if e <= s:
            raise AmenityRefused("The end time must come after the start time.")
        hours_ = Decimal((e - s).total_seconds()) / Decimal(3600)
        if hours_ * 2 != int(hours_ * 2):
            raise AmenityRefused("Bookings run in half hours.")
        return Window(s, e, hours_)
    last = last_day or day
    if isinstance(last, str):
        try:
            last = date.fromisoformat(last)
        except ValueError:
            raise AmenityRefused("Choose the last day.") from None
    if unit == "night":
        if last <= day:
            raise AmenityRefused("Check-out must be at least one night after check-in.")
        return Window(
            datetime.combine(day, CHECK_IN, tz),
            datetime.combine(last, CHECK_OUT, tz),
            Decimal((last - day).days),
        )
    if last < day:
        raise AmenityRefused("The last day cannot come before the first.")
    return Window(
        datetime.combine(day, time(0), tz),
        datetime.combine(last + timedelta(days=1), time(0), tz),
        Decimal((last - day).days + 1),
    )


def _check_hours(a: dict, w: Window, tz: ZoneInfo) -> None:
    h = a["hours"]
    if not h or a["unit"] in ("night", "month"):
        return
    s = w.start.astimezone(tz)
    if a["unit"] == "hour":
        span = h.get(s.isoweekday())
        if span is None:
            raise AmenityRefused(f"{a['name']} is closed on {s:%A}s.")
        e = w.end.astimezone(tz)
        closes_at = datetime.combine(
            s.date() + timedelta(days=1) if span[1] == time(0) else s.date(), span[1], tz
        )
        if s.time() < span[0] or e > closes_at:
            raise AmenityRefused(
                f"{a['name']} is open {_clock(span[0])} to {_clock(span[1])} on {s:%A}s."
            )
        return
    d = s.date()
    while datetime.combine(d, time(0), tz) < w.end:
        if d.isoweekday() not in h:
            raise AmenityRefused(f"{a['name']} is closed on {d:%A}s.")
        d += timedelta(days=1)


def quote(a: dict, w: Window, on: date) -> dict:
    """What a booking costs: the fee for its length, or the monthly rate and the first,
    part month; and the refundable deposit."""
    if a["unit"] == "month":
        first = _first_month(a["fee"], on)
        return {"fee": first, "rate": a["fee"], "deposit": a["deposit"], "monthly": a["fee"]}
    return {
        "fee": (a["fee"] * w.units).quantize(CENT, ROUND_HALF_UP),
        "rate": a["fee"],
        "deposit": a["deposit"],
        "monthly": None,
    }


def _first_month(monthly: Decimal, start: date) -> Decimal:
    from upp.receivables.service import _month_bounds, prorate

    first, after = _month_bounds(start)
    return prorate(monthly, (after - start).days, (after - first).days)


def waiver_hash(a: dict) -> bytes:
    return hashlib.sha256(f"{a['waiver_title']}\n\n{a['waiver_text']}".encode()).digest()


def _ensure_accounts(s, entity_id):
    """The amenity revenue and deposit accounts, added to the entity's books on first use."""
    from python_accounting.models import Account

    from upp.ledger.books import use_books

    books = use_books(s, entity_id)
    for name, kind in (
        (REVENUE, Account.AccountType.OPERATING_REVENUE),
        (DEPOSITS, Account.AccountType.CURRENT_LIABILITY),
    ):
        if name not in books.accounts:
            acct = Account(
                name=name,
                account_type=kind,
                currency_id=books.currency.id,
                entity_id=books.ledger_entity.id,
            )
            s.add(acct)
            s.flush()
            books.accounts[name] = acct
    return books


def _at_noon(d: date) -> datetime:
    return datetime.combine(d, time(12))


def _post(s, books, kind, main, lines, *, narration, on, ctx, credited=None):
    from upp.ledger.books import draft, record_context

    t = draft(s, kind, main, lines, narration=narration, when=_at_noon(on), credited=credited)
    record_context(s, t.id, "receivables", **ctx)
    return t


def _charge_row(conn, *, agreement, party, code, description, amount, due_on, txn) -> uuid.UUID:
    return _q(
        conn,
        "INSERT INTO ledger.charge (agreement_id, property_id, party_id, code, description, "
        "amount, due_on, transaction_id) VALUES (:a, :p, :pa, :c, :d, :amt, :due, :tx) "
        "RETURNING id",
        a=agreement["id"],
        p=agreement["property_id"],
        pa=party,
        c=code,
        d=description,
        amt=amount,
        due=due_on,
        tx=txn,
    ).scalar_one()


def _credit_row(conn, charge_id, amount, reason, txn) -> None:
    _q(
        conn,
        "INSERT INTO ledger.charge_credit (charge_id, amount, reason, transaction_id) "
        "VALUES (:c, :amt, :r, :tx)",
        c=charge_id,
        amt=amount,
        r=reason,
        tx=txn,
    )


def _engine_amenity(conn, amenity_id) -> dict:
    a = amenity(conn, amenity_id)
    if a is None or a["retired_at"] is not None:
        raise AmenityRefused("That amenity is no longer offered.")
    return a


def book(
    engine,
    *,
    amenity_id: uuid.UUID,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID | None,
    day: date,
    start=None,
    end=None,
    last_day=None,
    guests=None,
    purpose: str | None = None,
    channel: str,
    waiver_accepted: bool = False,
    actor: str,
    now: datetime,
) -> uuid.UUID:
    """Book or rent one unit of an amenity for a household, bill it, and hold it on the
    calendar, all in one unit of work. The calendar's exclusion constraint is the last word
    on double booking; the free unit is chosen under a lock on the amenity."""
    from python_accounting.transactions import ClientInvoice, JournalEntry

    from upp.ledger import unit_of_work

    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=actor)
        _q(conn, "SELECT 1 FROM amenity.amenity WHERE id = :a FOR UPDATE", a=amenity_id)
        a = _engine_amenity(conn, amenity_id)
        if a["access"] == "open":
            raise AmenityRefused(f"{a['name']} is open to residents; it needs no booking.")
        if a["status"] != "open":
            raise AmenityRefused(
                f"{a['name']} is closed for now"
                + (f": {a['status_note']}." if a["status_note"] else ".")
            )
        if channel == "portal" and not a["residents_book"]:
            raise AmenityRefused(f"Please ask the office to book {a['name']}.")
        agreement = _row(
            conn,
            "SELECT a.id, a.property_id, a.issuing_entity_id, a.status::text AS status, "
            "pp.time_zone, e.shortcode FROM agreement.agreement a JOIN inventory.property_profile "
            "pp ON pp.entity_id = a.property_id JOIN entity.entity e ON e.id = a.property_id "
            "WHERE a.id = :ag",
            ag=agreement_id,
        )
        if agreement is None or agreement["property_id"] != a["property_id"]:
            raise AmenityRefused("That household does not live at this property.")
        if agreement["status"] in ("ended", "cancelled"):
            raise AmenityRefused("Only a household that lives here now can book.")
        tz = ZoneInfo(agreement["time_zone"])
        today = now.astimezone(tz).date()
        party = (
            party_id
            or _q(
                conn,
                "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
                "AND role = 'lessee' AND valid @> CAST(:d AS date) ORDER BY id LIMIT 1",
                a=agreement_id,
                d=today,
            ).scalar_one()
        )
        w = window(a, tz, day, start=start, end=end, last_day=last_day)
        if a["unit"] == "month":
            if day < today:
                raise AmenityRefused("A rental starts today or later.")
        else:
            if w.start < now:
                raise AmenityRefused("That time has already passed.")
            if channel == "portal" and w.start < now + timedelta(hours=a["notice_hours"]):
                raise AmenityRefused(
                    f"{a['name']} is booked at least {a['notice_hours']} hours ahead. Please "
                    "call the office for anything sooner."
                )
        if (w.start.date() - today).days > a["lead_days"]:
            raise AmenityRefused(f"{a['name']} can be booked up to {a['lead_days']} days ahead.")
        if a["unit"] != "month":
            if w.units < a["min_units"]:
                raise AmenityRefused(
                    f"The shortest booking is {a['min_units']} {UNIT_PLURAL[a['unit']]}."
                    if a["min_units"] > 1
                    else "Choose a longer booking."
                )
            if a["max_units"] and w.units > a["max_units"]:
                word = UNIT_WORDS[a["unit"]].lower()
                n = a["max_units"]
                raise AmenityRefused(
                    f"The longest booking is {n} {word if n == 1 else UNIT_PLURAL[a['unit']]}."
                )
            _check_hours(a, w, tz)
        guests = _int(guests, "number of guests", 1, 5000)
        if guests and a["capacity"] and guests > a["capacity"]:
            raise AmenityRefused(f"{a['name']} holds up to {a['capacity']} people.")
        if a["waiver_required"] and not waiver_accepted:
            raise AmenityRefused(f"Please read and accept the {a['waiver_title']} to book.")
        reason = "amenity_rental" if a["unit"] == "month" else "amenity_booking"
        free = _q(
            conn,
            "SELECT s.id, s.code FROM inventory.space s WHERE s.category_id = :c "
            "AND s.retired_at IS NULL AND NOT EXISTS (SELECT 1 FROM inventory.occupancy_claim "
            "x WHERE x.space_id = s.id AND x.released_at IS NULL "
            "AND x.during && tstzrange(:f, :t)) ORDER BY s.code LIMIT 1",
            c=a["category_id"],
            f=w.start,
            t=w.end,
        ).first()
        if free is None:
            raise AmenityRefused(
                f"{a['name']} is fully booked then. Please choose another time."
                if a["unit"] != "month"
                else f"Every {a['name']} unit is rented. The office can add you to the list."
            )
        claim = _q(
            conn,
            "INSERT INTO inventory.occupancy_claim (space_id, during, reason, agreement_id, "
            "note) VALUES (:s, tstzrange(:f, :t, '[)'), CAST(:r AS inventory.claim_reason), "
            ":ag, :n) RETURNING id",
            s=free.id,
            f=w.start,
            t=w.end,
            r=reason,
            ag=agreement_id,
            n=a["name"],
        ).scalar_one()
        n = _q(
            conn, "SELECT count(*) FROM amenity.booking WHERE property_id = :p", p=a["property_id"]
        ).scalar_one()
        ref = f"{agreement['shortcode']}-A{n + 1:04d}"
        q = quote(a, w, day)
        books = _ensure_accounts(s, agreement["issuing_entity_id"])
        ctx = dict(
            property_id=a["property_id"],
            space_id=free.id,
            party_id=party,
            agreement_id=agreement_id,
        )
        fee_charge = deposit_charge = schedule = None
        if a["unit"] == "month":
            schedule = (
                _q(
                    conn,
                    "INSERT INTO agreement.charge_schedule (agreement_id, code, description, "
                    "amount, frequency, due_day, ledger_account, effective) VALUES (:a, :c, :d, "
                    ":amt, 'monthly', 1, :acct, daterange(:s, NULL)) RETURNING id",
                    a=agreement_id,
                    c=re.sub(r"[^a-z0-9_]", "_", f"amenity_{free.code.lower()}"),
                    d=f"{a['name']} {free.code}",
                    amt=a["fee"],
                    acct=REVENUE,
                    s=day,
                ).scalar_one()
                if a["fee"]
                else None
            )
            if schedule is not None and day.month == today.month and day.year == today.year:
                # The first, part month, billed now with the period the rent run would use,
                # so the run never bills it twice.
                from upp.receivables.service import _month_bounds

                first, after = _month_bounds(day)
                t = _post(
                    s,
                    books,
                    ClientInvoice,
                    books["Resident receivables"],
                    [(books[REVENUE], q["fee"])],
                    narration=f"{a['name']} {free.code}, {day:%B %Y}",
                    on=day,
                    ctx=ctx,
                )
                fee_charge = _q(
                    conn,
                    "INSERT INTO ledger.charge (agreement_id, charge_schedule_id, property_id, "
                    "party_id, code, description, amount, period, due_on, transaction_id) "
                    "VALUES (:a, :cs, :p, :pa, (SELECT code FROM agreement.charge_schedule "
                    "WHERE id = :cs), :d, :amt, daterange(:f, :t), :due, :tx) RETURNING id",
                    a=agreement_id,
                    cs=schedule,
                    p=a["property_id"],
                    pa=party,
                    d=f"{a['name']} {free.code}, {day:%B %Y}",
                    amt=q["fee"],
                    f=day,
                    t=after,
                    due=day,
                    tx=t.id,
                )
                fee_charge = fee_charge.scalar_one()
                t.post(s)
        elif q["fee"] > 0:
            what = f"{a['name']} booking {ref}"
            # The fee is earned on the day the amenity is used, not the day it is booked
            # (ASC 606-10-25-23, decision 0081). Paid ahead, it is the household's credit,
            # which the balance sheet shows as a liability until that day.
            t = _post(
                s,
                books,
                ClientInvoice,
                books["Resident receivables"],
                [(books[REVENUE], q["fee"])],
                narration=what,
                on=max(day, today),
                ctx=ctx,
            )
            fee_charge = _charge_row(
                conn,
                agreement=agreement,
                party=party,
                code=f"amenity:{ref}",
                description=what,
                amount=q["fee"],
                due_on=today,
                txn=t.id,
            )
            t.post(s)
        if q["deposit"] > 0:
            what = f"{a['name']} deposit {ref} (refundable)"
            t = _post(
                s,
                books,
                JournalEntry,
                books["Resident receivables"],
                [(books[DEPOSITS], q["deposit"])],
                narration=what,
                on=today,
                ctx=ctx,
                credited=False,
            )
            deposit_charge = _charge_row(
                conn,
                agreement=agreement,
                party=party,
                code=f"amenity_deposit:{ref}",
                description=what,
                amount=q["deposit"],
                due_on=today,
                txn=t.id,
            )
            t.post(s)
        accepted = a["waiver_required"] and waiver_accepted
        booking_id = _q(
            conn,
            "INSERT INTO amenity.booking (reference, amenity_id, property_id, space_id, "
            "claim_id, agreement_id, party_id, kind, during, units, guests, purpose, channel, "
            "rate, fee_total, deposit, fee_charge_id, deposit_charge_id, charge_schedule_id, "
            "waiver_title, waiver_sha256, waiver_accepted_at, deposit_status) VALUES (:ref, "
            ":am, :p, :s, :cl, :ag, :pa, :k, tstzrange(:f, :t, '[)'), :u, :g, :pur, :ch, "
            ":rate, :fee, :dep, :fc, :dc, :cs, :wt, :wh, :wa, :ds) RETURNING id",
            ref=ref,
            am=amenity_id,
            p=a["property_id"],
            s=free.id,
            cl=claim,
            ag=agreement_id,
            pa=party,
            k="rental" if a["unit"] == "month" else "booking",
            f=w.start,
            t=w.end,
            u=w.units,
            g=guests,
            pur=_clean(purpose, 240),
            ch=channel,
            rate=q["rate"],
            fee=q["fee"] if a["unit"] != "month" else q["rate"],
            dep=q["deposit"],
            fc=fee_charge,
            dc=deposit_charge,
            cs=schedule,
            wt=a["waiver_title"] if accepted else None,
            wh=waiver_hash(a) if accepted else None,
            wa=now if accepted else None,
            ds="held" if q["deposit"] > 0 else "none",
        ).scalar_one()
    return booking_id


def _booking(conn, booking_id, *, lock=False) -> dict:
    b = _row(
        conn,
        BOOKING_SQL.replace("SELECT b.*", "SELECT b.*, ag.issuing_entity_id, pp.time_zone")
        + "JOIN agreement.agreement ag ON ag.id = b.agreement_id "
        "JOIN inventory.property_profile pp ON pp.entity_id = b.property_id "
        "WHERE b.id = :b" + (" FOR UPDATE OF b" if lock else ""),
        b=booking_id,
    )
    if b is None:
        raise AmenityRefused("That booking is not on record.")
    return b


def _ctx(b: dict) -> dict:
    return dict(
        property_id=b["property_id"],
        space_id=b["space_id"],
        party_id=b["party_id"],
        agreement_id=b["agreement_id"],
    )


def _open(conn, charge_id) -> Decimal:
    return _q(
        conn, "SELECT open_amount FROM ledger.open_charge WHERE id = :c", c=charge_id
    ).scalar_one()


def _credit_fee(s, books, b, charge_id, amount, reason, on) -> None:
    """Credit a fee. A fee credited before the day it was earned is credited on that day,
    so the revenue and its reversal fall in the same period (decision 0081)."""
    from python_accounting.transactions import CreditNote

    earned = (
        s.connection()
        .execute(
            text(
                "SELECT t.transaction_date::date FROM ledger.charge c "
                "JOIN ledger.transaction t ON t.id = c.transaction_id WHERE c.id = :c"
            ),
            {"c": charge_id},
        )
        .scalar()
    )
    if earned and earned > on:
        on = earned

    t = _post(
        s,
        books,
        CreditNote,
        books["Resident receivables"],
        [(books[REVENUE], amount)],
        narration=f"{b['amenity']} {b['reference']} credited · {reason}",
        on=on,
        ctx=_ctx(b),
    )
    _credit_row(s.connection(), charge_id, amount, reason, t.id)
    t.post(s)


def _return_deposit(s, books, b, amount, reason, on) -> None:
    """Deposit back to the household: off the liability and onto the account as a credit."""
    from python_accounting.transactions import JournalEntry

    t = _post(
        s,
        books,
        JournalEntry,
        books["Resident receivables"],
        [(books[DEPOSITS], amount)],
        narration=f"{b['amenity']} deposit {b['reference']} returned · {reason}",
        on=on,
        ctx=_ctx(b),
        credited=True,
    )
    _credit_row(s.connection(), b["deposit_charge_id"], amount, reason, t.id)
    t.post(s)


def cancel(
    engine,
    booking_id: uuid.UUID,
    *,
    why: str | None,
    actor: str,
    now: datetime,
    by_resident: bool = False,
    credit_fee: bool = False,
    agreement_id: uuid.UUID | None = None,
) -> dict:
    """Cancel a booking before it starts: release the unit and credit the deposit, and the
    fee when cancelled in time (or when the team credits it anyway, with the reason)."""
    from upp.ledger import unit_of_work

    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=actor, reason=why or "Cancelled")
        b = _booking(conn, booking_id, lock=True)
        if agreement_id is not None and b["agreement_id"] != agreement_id:
            raise AmenityRefused("That booking is not on record.")
        if b["status"] != "confirmed":
            raise AmenityRefused(f"This booking is already {b['status']}.")
        if b["during"].lower <= now:
            raise AmenityRefused(
                "This booking has started; a rental is ended instead."
                if b["kind"] == "rental"
                else "This booking has already started."
            )
        in_time = now <= b["during"].lower - timedelta(hours=b["cancel_hours"])
        if by_resident:
            credit_fee = in_time
        elif not in_time and credit_fee and not (why or "").strip():
            raise AmenityRefused("Say why the fee is credited inside the cancellation window.")
        tz = ZoneInfo(b["time_zone"])
        today = now.astimezone(tz).date()
        books = _ensure_accounts(s, b["issuing_entity_id"])
        reason = _clean(why, 200) or ("Cancelled by the resident" if by_resident else "Cancelled")
        credited = ZERO
        if b["fee_charge_id"] and (in_time or credit_fee):
            amount = _q(
                conn,
                "SELECT c.amount - coalesce((SELECT sum(x.amount) FROM ledger.charge_credit x "
                "WHERE x.charge_id = c.id), 0) FROM ledger.charge c WHERE c.id = :c",
                c=b["fee_charge_id"],
            ).scalar_one()
            if amount > 0:
                _credit_fee(s, books, b, b["fee_charge_id"], amount, reason, today)
                credited = amount
        if b["deposit_charge_id"]:
            _return_deposit(s, books, b, b["deposit"], reason, today)
        if b["charge_schedule_id"]:
            _q(
                conn,
                "UPDATE agreement.charge_schedule SET effective = daterange(lower(effective), "
                "lower(effective) + 1) WHERE id = :cs",
                cs=b["charge_schedule_id"],
            )
        _q(
            conn,
            "UPDATE inventory.occupancy_claim SET released_at = clock_timestamp() WHERE id = :c",
            c=b["claim_id"],
        )
        _q(
            conn,
            "UPDATE amenity.booking SET status = 'cancelled', cancelled_at = :now, "
            "cancelled_by = :by, cancel_why = :why, fee_credited = :fc, deposit_status = "
            "CASE WHEN deposit > 0 THEN 'credited' ELSE 'none' END, deposit_settled_at = "
            "CASE WHEN deposit > 0 THEN :now END WHERE id = :b",
            now=now,
            by=actor,
            why=reason,
            fc=credited,
            b=booking_id,
        )
    return {"fee_credited": credited, "in_time": in_time}


def end_rental(
    engine, booking_id: uuid.UUID, *, last_day: date, actor: str, now: datetime
) -> Decimal:
    """End a monthly rental after `last_day`: the unit is free from the next day, the lease
    line stops, and any month already billed past the end is credited for the days unused.
    Returns the amount credited."""
    from upp.ledger import unit_of_work
    from upp.receivables.service import _month_bounds, prorate

    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=actor, reason="Rental ended")
        b = _booking(conn, booking_id, lock=True)
        if b["kind"] != "rental" or b["status"] != "confirmed":
            raise AmenityRefused("Only a rental in force can be ended.")
        tz = ZoneInfo(b["time_zone"])
        start = b["during"].lower.astimezone(tz).date()
        if last_day < start:
            raise AmenityRefused("A rental cannot end before it starts; cancel it instead.")
        end = last_day + timedelta(days=1)
        end_at = datetime.combine(end, time(0), tz)
        _q(
            conn,
            "UPDATE inventory.occupancy_claim SET during = tstzrange(lower(during), :e, '[)') "
            "WHERE id = :c",
            e=end_at,
            c=b["claim_id"],
        )
        credited = ZERO
        if b["charge_schedule_id"]:
            _q(
                conn,
                "UPDATE agreement.charge_schedule SET effective = daterange(lower(effective), "
                ":e) WHERE id = :cs",
                e=end,
                cs=b["charge_schedule_id"],
            )
            books = _ensure_accounts(s, b["issuing_entity_id"])
            for ch in _rows(
                conn,
                "SELECT c.id, c.amount, c.period, c.amount - coalesce((SELECT sum(x.amount) "
                "FROM ledger.charge_credit x WHERE x.charge_id = c.id), 0) AS left "
                "FROM ledger.charge c WHERE c.charge_schedule_id = :cs "
                "AND upper(c.period) > :e",
                cs=b["charge_schedule_id"],
                e=end,
            ):
                lo, hi = ch["period"].lower, ch["period"].upper
                first, after = _month_bounds(lo)
                if lo >= end:
                    back = ch["left"]
                else:
                    keep = prorate(b["rate"], (end - lo).days, (after - first).days)
                    back = min(ch["left"], max(ch["amount"] - keep, ZERO))
                if back > 0:
                    _credit_fee(
                        s,
                        books,
                        b,
                        ch["id"],
                        back,
                        f"Rental ended {last_day:%b} {last_day.day}; days after it credited",
                        now.astimezone(tz).date(),
                    )
                    credited += back
                del hi
        _q(
            conn,
            "UPDATE amenity.booking SET during = tstzrange(lower(during), :e, '[)'), "
            "status = 'ended', ended_on = :last WHERE id = :b",
            e=end_at,
            last=last_day,
            b=booking_id,
        )
    return credited


def settle_deposit(
    engine,
    booking_id: uuid.UUID,
    *,
    keep: Decimal,
    note: str | None,
    actor: str,
    now: datetime,
) -> None:
    """After the amenity is checked: return the deposit as a credit on the account, keeping
    any part needed for damage or cleaning, with the reason."""
    from python_accounting.transactions import JournalEntry

    from upp.ledger import unit_of_work

    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=actor, reason=note or "Deposit settled")
        b = _booking(conn, booking_id, lock=True)
        if b["deposit_status"] != "held":
            raise AmenityRefused("This booking has no deposit waiting to be settled.")
        if b["during"].upper is None or b["during"].upper > now:
            raise AmenityRefused("Settle the deposit once the booking is over.")
        keep = Decimal(keep).quantize(CENT, ROUND_HALF_UP)
        if keep < 0 or keep > b["deposit"]:
            raise AmenityRefused(f"Keep from $0 to the deposit of {money_words(b['deposit'])}.")
        note = _clean(note, 240)
        if keep and not note:
            raise AmenityRefused("Say why part of the deposit is kept.")
        tz = ZoneInfo(b["time_zone"])
        today = now.astimezone(tz).date()
        books = _ensure_accounts(s, b["issuing_entity_id"])
        back = b["deposit"] - keep
        if back > 0:
            _return_deposit(s, books, b, back, note or "After the amenity was checked", today)
        if keep > 0:
            t = _post(
                s,
                books,
                JournalEntry,
                books[DEPOSITS],
                [(books["Damage recoveries"], keep)],
                narration=f"{b['amenity']} deposit {b['reference']} kept · {note}",
                on=today,
                ctx=_ctx(b),
                credited=False,
            )
            t.post(s)
        _q(
            conn,
            "UPDATE amenity.booking SET deposit_status = :st, deposit_kept = :k, "
            "deposit_note = :n, deposit_settled_at = :now WHERE id = :b",
            st="returned" if not keep else ("kept" if not back else "part_kept"),
            k=keep,
            n=note,
            now=now,
            b=booking_id,
        )
