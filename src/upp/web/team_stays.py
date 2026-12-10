"""Stays: hotel, cottage and RV reservations from booking to check-out (decision 0076;
register F04.06, F12.06).

A stay is a reservation agreement holding one room for its nights only, so the next guest
can arrive the day this one leaves. It is booked (draft), checked in (active, no signature)
and checked out (ended), or cancelled while booked. The nightly rate bills to Rooms revenue;
until the nightly audit is built the stay's nights post to the guest's ledger at check-out,
one charge for the stay. A booked stay's dates, room and rate change in place."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.agreement import Charge, create_agreement, record_move_out
from upp.identity.service import create_person
from upp.receivables.service import post_stay
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, email_of, money_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_households import _add_contacts, _ensure_accounts, _prop, _reference
from upp.web.vocab import SPACE_WORDS

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "stay_booked": ("ok", "Stay booked."),
        "stay_saved": ("ok", "Stay saved."),
        "stay_checked_in": ("ok", "Checked in. Welcome them."),
        "stay_checked_out": ("ok", "Checked out. The stay's nights are on the guest's ledger."),
        "stay_cancelled": ("ok", "Stay cancelled. The room is free for those nights."),
    }
)

STATUS_WORDS = {
    "draft": "Booked",
    "active": "In House",
    "ended": "Checked Out",
    "cancelled": "Cancelled",
}
SHOW = [
    ("arrivals", "Arriving"),
    ("in_house", "In house"),
    ("departures", "Leaving"),
    ("upcoming", "Booked ahead"),
    ("past", "Past and cancelled"),
    ("all", "All"),
]
STAY_TYPES = ("hotel_room", "cottage", "rv_site")


def _today(d) -> date:
    tz = d.value(
        "SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p",
        p=d.team_properties[0],
    )
    return datetime.now(ZoneInfo(tz or "America/Detroit")).date()


def _rooms(d) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT s.id, s.code, s.space_type::text AS space_type, c.name AS kind FROM "
            "inventory.space s LEFT JOIN inventory.space_category c ON c.id = s.category_id "
            "WHERE s.property_id = ANY(:p) AND s.retired_at IS NULL "
            "AND 'nightly' = ANY(s.occupancy_modes::text[]) ORDER BY c.name NULLS LAST, s.code",
            p=d.team_properties,
        )
    ]


def _room_options(d) -> list[tuple]:
    return [
        (r["id"], f"{SPACE_WORDS.get(r['space_type'], 'Room')} {r['code']}"
         + (f" · {r['kind']}" if r["kind"] else ""))
        for r in _rooms(d)
    ]  # fmt: skip


def _free(d, space: uuid.UUID, arrive: date, depart: date, *, but: uuid.UUID | None = None):
    """Whether a room has no live hold on any of these nights, other than stay `but`'s."""
    return not d.value(
        "SELECT 1 FROM inventory.occupancy_claim oc JOIN inventory.space s ON s.id = "
        "oc.space_id JOIN inventory.property_profile pp ON pp.entity_id = s.property_id "
        "WHERE oc.space_id = :s AND oc.released_at IS NULL AND oc.agreement_id IS DISTINCT "
        "FROM :b AND oc.during && tstzrange((CAST(:f AS date)::timestamp AT TIME ZONE "
        "pp.time_zone), (CAST(:u AS date)::timestamp AT TIME ZONE pp.time_zone), '[)')",
        s=space,
        f=arrive,
        u=depart,
        b=but,
    )


STAYS_SQL = """
SELECT a.id, a.reference, a.status::text AS status, lower(tv.term) AS arrive,
       upper(tv.term) AS depart, upper(tv.term) - lower(tv.term) AS nights,
       sp.id AS space_id, sp.code AS room, sp.space_type::text AS space_type, c.name AS kind,
       (SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, p.family_name))
          FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
         WHERE ap.agreement_id = a.id AND ap.role IN ('guest', 'lessee')
         ORDER BY ap.id LIMIT 1) AS guest,
       (SELECT amount FROM agreement.charge_schedule cs WHERE cs.agreement_id = a.id
         AND cs.frequency = 'nightly' ORDER BY lower(cs.effective) DESC LIMIT 1) AS rate
  FROM agreement.agreement a
  JOIN LATERAL (SELECT * FROM agreement.current_version(a.id)) tv ON true
  JOIN agreement.agreement_space s ON s.agreement_id = a.id
  JOIN inventory.space sp ON sp.id = s.space_id
  LEFT JOIN inventory.space_category c ON c.id = sp.category_id
 WHERE a.property_id = ANY(:props) AND a.type = 'reservation'
"""


@router.get("/stays")
def stays(request: Request, show: str = "arrivals", q: str = ""):
    with team_door(request) as d:
        _prop(d)
        today = _today(d)
        show = show if show in dict(SHOW) else "arrivals"
        where = {
            "arrivals": "a.status = 'draft' AND lower(tv.term) <= :t",
            "in_house": "a.status = 'active'",
            "departures": "a.status = 'active' AND upper(tv.term) <= :t",
            "upcoming": "a.status = 'draft' AND lower(tv.term) > :t",
            "past": "a.status IN ('ended', 'cancelled')",
            "all": "true",
        }[show]
        rows = [
            dict(r)
            for r in d.rows(
                STAYS_SQL + f" AND {where} ORDER BY lower(tv.term), sp.code",
                props=d.team_properties,
                t=today,
            )
        ]
        if q:
            needle = q.lower()
            rows = [
                r for r in rows
                if needle in (r["guest"] or "").lower() or needle in r["room"].lower()
                or needle in r["reference"].lower()
            ]  # fmt: skip
        counts = {
            k: d.value(
                "SELECT count(*) FROM (" + STAYS_SQL + f" AND {w}) x",
                props=d.team_properties,
                t=today,
            )
            for k, w in (
                ("arrivals", "a.status = 'draft' AND lower(tv.term) <= :t"),
                ("in_house", "a.status = 'active'"),
                ("departures", "a.status = 'active' AND upper(tv.term) <= :t"),
            )
        }
        rooms = len(_rooms(d))
        return page(
            request,
            "team/stays.html",
            d,
            **_base(d, "stays"),
            rows=rows,
            show=show,
            shows=SHOW,
            q=q,
            counts=counts,
            rooms=rooms,
            words=STATUS_WORDS,
            today=today,
        )


def _new_page(request, d, *, problem=None, f=None, status=200, stay=None):
    today = _today(d)
    resp = page(
        request,
        "team/stay_form.html",
        d,
        **_base(d, "stays"),
        rooms=_room_options(d),
        stay=stay,
        today=today.isoformat(),
        tomorrow=(today + timedelta(days=1)).isoformat(),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/stays/new")
def new_stay(request: Request, room: uuid.UUID | None = None, arrive: date | None = None):
    with team_door(request) as d:
        _prop(d)
        f = {}
        if room:
            f["space_id"] = str(room)
        if arrive:
            f["arrive"] = arrive.isoformat()
            f["depart"] = (arrive + timedelta(days=1)).isoformat()
        return _new_page(request, d, f=f)


def _dates(form) -> tuple[date, date]:
    arrive = day_of(form, "arrive", "arrival date", required=True)
    depart = day_of(form, "depart", "departure date", required=True)
    if depart <= arrive:
        raise Refused("The departure date comes after the arrival date.")
    if (depart - arrive).days > 365:
        raise Refused("A stay of more than a year is a lease. Draft a lease instead.")
    return arrive, depart


def _room_of(d, form) -> uuid.UUID:
    space = form.get("space_id") or ""
    if space not in {str(r) for r, _ in _room_options(d)}:
        raise Refused("Choose a room from the list.")
    return uuid.UUID(space)


@router.post("/stays")
async def book_stay(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            space = _room_of(d, form)
            arrive, depart = _dates(form)
            if arrive < _today(d) - timedelta(days=1):
                raise Refused("A new stay arrives today or later.")
            given = need(form, "given", "guest's first name", 80)
            family = need(form, "family", "guest's last name", 80)
            email = email_of(form, "email")
            phone = text_of(form, "phone", 30)
            rate = money_of(form, "rate", "nightly rate", required=True)
            if not _free(d, space, arrive, depart):
                raise Refused("That room is taken for some of those nights. Choose another.")
            _ensure_accounts(request, prop["id"], {"Rooms revenue"})
            with attempt(d):
                guest = create_person(d.session, given, family, registered_at=prop["id"])
                _add_contacts(d, guest, email, phone)
                aid = create_agreement(
                    d.session,
                    agreement_type="reservation",
                    claim_reason="reservation",
                    property_id=prop["id"],
                    issuing_entity_id=prop["id"],
                    reference=_reference(d, prop["id"]),
                    space_id=space,
                    lessees=[guest],
                    lessee_role="guest",
                    starts_on=arrive,
                    ends_on=depart,
                    hold_until_end=True,
                    charges=[
                        Charge(
                            "room", "Room", rate, "Rooms revenue", frequency="nightly", due_day=None
                        )
                    ],  # fmt: skip
                )
                d.session.execute(
                    text(
                        "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
                        "VALUES (:p, 'guest', :e, tstzrange(now(), NULL))"
                    ),
                    {"p": guest, "e": prop["id"]},
                )
        except Refused as why:
            return _new_page(request, d, problem=str(why), f=form, status=422)
        return go(f"/team/stays/{aid}", "stay_booked")


def _stay(d, stay_id: uuid.UUID) -> dict:
    row = d.row(STAYS_SQL + " AND a.id = :a", props=d.team_properties, a=stay_id)
    if row is None:
        raise HTTPException(404, "No such stay under your access.")
    return dict(row)


def _detail_page(request, d, stay_id, *, problem=None, status=200):
    s = _stay(d, stay_id)
    guest = d.row(
        "SELECT p.id, p.given_name, p.family_name, p.preferred_name FROM "
        "agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id WHERE "
        "ap.agreement_id = :a AND ap.role IN ('guest', 'lessee') ORDER BY ap.id LIMIT 1",
        a=stay_id,
    )
    contacts = {
        r["channel"]: r["value"]
        for r in d.rows(
            "SELECT channel::text AS channel, value FROM identity.contact_point WHERE "
            "party_id = :p AND retired_at IS NULL ORDER BY created_at",
            p=guest["id"],
        )
    }
    posted = d.rows(
        "SELECT description, amount, due_on FROM ledger.charge WHERE agreement_id = :a "
        "ORDER BY due_on, id",
        a=stay_id,
    )
    today = _today(d)
    resp = page(
        request,
        "team/stay.html",
        d,
        **_base(d, "stays"),
        s=s,
        guest=guest,
        contacts=contacts,
        posted=posted,
        total=(s["rate"] or 0) * s["nights"],
        words=STATUS_WORDS,
        rooms=_room_options(d),
        today=today.isoformat(),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/stays/{stay_id}")
def stay(request: Request, stay_id: uuid.UUID):
    with team_door(request) as d:
        return _detail_page(request, d, stay_id)


@router.post("/stays/{stay_id}/edit")
async def edit_stay(request: Request, stay_id: uuid.UUID):
    """A booked stay's room, dates and rate change in place; the hold on the calendar moves
    with them and the room must be free for every night."""
    with team_door(request) as d:
        form = await form_of(request, d)
        s = _stay(d, stay_id)
        try:
            if s["status"] != "draft":
                raise Refused("Only a booked stay changes here. An in-house stay checks out.")
            space = _room_of(d, form)
            arrive, depart = _dates(form)
            rate = money_of(form, "rate", "nightly rate", required=True)
            if not _free(d, space, arrive, depart, but=stay_id):
                raise Refused("That room is taken for some of those nights. Choose another.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE agreement.term_version SET term = daterange(:f, :u) WHERE id = "
                        "(SELECT id FROM agreement.current_version(:a))"
                    ),
                    {"f": arrive, "u": depart, "a": stay_id},
                )
                d.session.execute(
                    text(
                        "UPDATE agreement.agreement_party SET valid = daterange(:f, NULL) "
                        "WHERE agreement_id = :a"
                    ),
                    {"f": arrive, "a": stay_id},
                )
                d.session.execute(
                    text(
                        "UPDATE agreement.charge_schedule SET amount = :r, effective = "
                        "daterange(:f, NULL) WHERE agreement_id = :a AND frequency = 'nightly'"
                    ),
                    {"r": rate, "f": arrive, "a": stay_id},
                )
                d.session.execute(
                    text(
                        "UPDATE inventory.occupancy_claim c SET space_id = :s, during = "
                        "tstzrange((CAST(:f AS date)::timestamp AT TIME ZONE pp.time_zone), "
                        "(CAST(:u AS date)::timestamp AT TIME ZONE pp.time_zone), '[)') "
                        "FROM agreement.agreement_space x, agreement.agreement a, "
                        "inventory.property_profile pp WHERE x.claim_id = c.id AND "
                        "x.agreement_id = :a AND a.id = :a AND pp.entity_id = a.property_id"
                    ),
                    {"s": space, "f": arrive, "u": depart, "a": stay_id},
                )
                d.session.execute(
                    text(
                        "UPDATE agreement.agreement_space SET space_id = :s WHERE agreement_id = :a"
                    ),
                    {"s": space, "a": stay_id},
                )
        except Refused as why:
            return _detail_page(request, d, stay_id, problem=str(why), status=422)
        return go(f"/team/stays/{stay_id}", "stay_saved")


@router.post("/stays/{stay_id}/check-in")
async def check_in(request: Request, stay_id: uuid.UUID):
    """In house from today. A stay records no move-in: the punch list that gates a resident's
    keys (D02 §06) belongs to homes, not to rooms turned by housekeeping."""
    with team_door(request) as d:
        await form_of(request, d)
        s = _stay(d, stay_id)
        try:
            if s["status"] != "draft":
                raise Refused("Only a booked stay checks in.")
            if s["arrive"] > _today(d):
                raise Refused(f"This stay arrives {s['arrive']:%B %-d}. Check in on the day.")
            with attempt(d):
                d.session.execute(
                    text("UPDATE agreement.agreement SET status = 'active' WHERE id = :a"),
                    {"a": stay_id},
                )
        except Refused as why:
            return _detail_page(request, d, stay_id, problem=str(why), status=422)
        return go(f"/team/stays/{stay_id}", "stay_checked_in")


@router.post("/stays/{stay_id}/check-out")
async def check_out(request: Request, stay_id: uuid.UUID):
    """The guest leaves: the stay's nights post to the guest's ledger, the room's hold ends
    today and the stay ends. An early departure bills only the nights stayed."""
    with team_door(request) as d:
        await form_of(request, d)
        s = _stay(d, stay_id)
        try:
            if s["status"] != "active":
                raise Refused("Only an in-house stay checks out.")
            today = _today(d)
            on = max(min(today, s["depart"]), s["arrive"] + timedelta(days=1))
        except Refused as why:
            return _detail_page(request, d, stay_id, problem=str(why), status=422)
    post_stay(request.app.state.ledger, stay_id, on)
    with team_door(request) as d, attempt(d):
        record_move_out(d.session, stay_id, on=on, departure_type="voluntary")
    return go(f"/team/stays/{stay_id}", "stay_checked_out")


@router.post("/stays/{stay_id}/cancel")
async def cancel_stay(request: Request, stay_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        s = _stay(d, stay_id)
        try:
            if s["status"] != "draft":
                raise Refused("Only a booked stay is cancelled. An in-house stay checks out.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE agreement.agreement SET status = 'cancelled', ended_on = :d, "
                        "end_reason = 'cancelled' WHERE id = :a"
                    ),
                    {"a": stay_id, "d": _today(d)},
                )
                d.session.execute(
                    text(
                        "UPDATE inventory.occupancy_claim c SET released_at = clock_timestamp() "
                        "FROM agreement.agreement_space x WHERE x.claim_id = c.id "
                        "AND x.agreement_id = :a"
                    ),
                    {"a": stay_id},
                )
        except Refused as why:
            return _detail_page(request, d, stay_id, problem=str(why), status=422)
        return go(f"/team/stays/{stay_id}", "stay_cancelled")
