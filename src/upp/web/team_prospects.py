"""Prospects: everyone who asks about a home, apartment, suite or stay, from first contact to
a signed lease or a recorded reason they went elsewhere (decision 0076; register F02.04,
F02.05).

A prospect is a person on the identity register with a stage, what they want, where they
heard of us and who is working with them. Every contact is logged as it happened and never
edited. The words a team member writes are read by the Fair Housing guard before they are
saved. A prospect becomes a household from the New Lease form, carrying their name and how
to reach them; a prospect who does not go ahead is marked lost, with why, never deleted."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.fairhousing import service as fh
from upp.identity.service import create_person
from upp.web.core import FLASHES, form_of, go, page
from upp.web.entry import Refused, attempt, day_of, email_of, money_of, need, text_of
from upp.web.team import _base, team_door
from upp.web.team_households import _add_contacts, _prop

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "prospect_added": ("ok", "Prospect added."),
        "prospect_saved": ("ok", "Prospect saved."),
        "prospect_logged": ("ok", "Logged."),
        "prospect_moved": ("ok", "Stage moved."),
        "prospect_lost": ("ok", "Marked lost. Their record stays."),
        "prospect_reopened": ("ok", "Reopened."),
    }
)

STAGES = [
    ("new", "New"),
    ("contacted", "Contacted"),
    ("touring", "Touring"),
    ("applied", "Applied"),
    ("leased", "Leased"),
    ("lost", "Lost"),
]
STAGE_WORDS = dict(STAGES)
OPEN_STAGES = ("new", "contacted", "touring", "applied")
INTERESTS = [
    ("lease", "To lease a home or apartment"),
    ("home_purchase", "To buy a home"),
    ("commercial", "Commercial space"),
    ("stay", "A stay"),
    ("event", "An event"),
    ("other", "Something else"),
]
SOURCES = [
    ("website", "Our website"),
    ("phone", "Phone call"),
    ("walk_in", "Walked in"),
    ("referral", "Referral"),
    ("listing_site", "Listing site"),
    ("social", "Social media"),
    ("signage", "Signage"),
    ("email", "Email"),
    ("event", "An event"),
    ("other", "Other"),
]
ACTIVITY = [
    ("call", "Call"),
    ("email", "Email"),
    ("text", "Text"),
    ("tour", "Tour"),
    ("application", "Application"),
    ("note", "Note"),
]
LOST_REASONS = [
    "Chose another community",
    "Price",
    "Timing",
    "No unit available that fit",
    "Did not meet the published criteria",
    "Stopped responding",
    "Other",
]


def _team(d, property_id) -> list[tuple]:
    return [
        (r["id"], r["name"])
        for r in d.rows(
            "SELECT DISTINCT p.id, concat_ws(' ', p.given_name, p.family_name) AS name FROM "
            "identity.party_role r JOIN identity.party p ON p.id = r.party_id WHERE "
            "r.role = 'team_member' AND r.entity_id = :e AND r.valid @> now() ORDER BY 2",
            e=property_id,
        )
    ]


def _types(d, property_id) -> list[tuple]:
    return [
        (r["id"], r["name"])
        for r in d.rows(
            "SELECT id, name FROM inventory.space_category WHERE property_id = :p "
            "AND retired_at IS NULL ORDER BY name",
            p=property_id,
        )
    ]


LIST_SQL = """
SELECT x.id, x.stage::text AS stage, x.interest, x.source, x.desired_on, x.budget,
       x.created_at, x.lost_reason, x.agreement_id, x.notes, x.category_id,
       x.assigned_party_id, x.party_id,
       concat_ws(' ', p.given_name, p.family_name) AS name, c.name AS kind,
       concat_ws(' ', t.given_name, t.family_name) AS assigned,
       (SELECT max(occurred_at) FROM leasing.prospect_activity a WHERE a.prospect_id = x.id)
         AS last_contact
  FROM leasing.prospect x
  JOIN identity.party p ON p.id = x.party_id
  LEFT JOIN identity.party t ON t.id = x.assigned_party_id
  LEFT JOIN inventory.space_category c ON c.id = x.category_id
 WHERE x.property_id = ANY(:props)
"""


@router.get("/prospects")
def prospects(request: Request, stage: str = "open", q: str = ""):
    with team_door(request) as d:
        _prop(d)
        stage = stage if stage in STAGE_WORDS or stage in ("open", "all") else "open"
        rows = [dict(r) for r in d.rows(LIST_SQL + " ORDER BY x.created_at DESC",
                                         props=d.team_properties)]  # fmt: skip
        counts = {k: sum(1 for r in rows if r["stage"] == k) for k in STAGE_WORDS}
        counts["open"] = sum(counts[k] for k in OPEN_STAGES)
        counts["all"] = len(rows)
        if stage == "open":
            rows = [r for r in rows if r["stage"] in OPEN_STAGES]
        elif stage != "all":
            rows = [r for r in rows if r["stage"] == stage]
        if q:
            needle = q.lower()
            rows = [r for r in rows if needle in (r["name"] or "").lower()]
        from upp.web import views

        rows, vb = views.bar(request, d, views.PROSPECTS, rows)
        return page(
            request,
            "team/prospects.html",
            d,
            **_base(d, "prospects"),
            rows=rows,
            vb=vb,
            stage=stage,
            stages=[("open", "Open")] + STAGES + [("all", "All")],
            counts=counts,
            words=STAGE_WORDS,
            interests=dict(INTERESTS),
            sources=dict(SOURCES),
            q=q,
        )


def _form_page(request, d, *, x=None, problem=None, f=None, status=200):
    prop = _prop(d)
    resp = page(
        request,
        "team/prospect_form.html",
        d,
        **_base(d, "prospects"),
        x=x,
        interests=INTERESTS,
        sources=SOURCES,
        kinds=_types(d, prop["id"]),
        team=_team(d, prop["id"]),
        problem=problem,
        f=f or {},
    )
    resp.status_code = status
    return resp


@router.get("/prospects/new")
def new_prospect(request: Request):
    with team_door(request) as d:
        return _form_page(request, d, f={"source": "phone", "interest": "lease"})


def _values(d, form, property_id) -> dict:
    interest = form.get("interest") or ""
    if interest not in dict(INTERESTS):
        raise Refused("Choose what they are looking for.")
    source = form.get("source") or ""
    if source not in dict(SOURCES):
        raise Refused("Choose how they heard of us.")
    kind = form.get("category_id") or ""
    if kind and kind not in {str(k) for k, _ in _types(d, property_id)}:
        raise Refused("Choose the unit type from the list.")
    assigned = form.get("assigned_party_id") or ""
    if assigned and assigned not in {str(k) for k, _ in _team(d, property_id)}:
        raise Refused("Choose who is working with them from the list.")
    notes = text_of(form, "notes", 4000)
    return {
        "interest": interest,
        "source": source,
        "category": kind or None,
        "assigned": assigned or None,
        "desired": day_of(form, "desired_on", "date they want to move"),
        "budget": money_of(form, "budget", "budget"),
        "notes": notes,
    }


def _read_words(d, property_id, *texts) -> None:
    """The Fair Housing guard reads the words first; held words are logged on their own,
    because the refusal that follows rolls the rest of the request back."""
    try:
        fh.guard(d.session.connection(), property_id, "prospect", *texts)
    except fh.WordingHeld as why:
        d.session.commit()
        raise Refused(str(why)) from None


@router.post("/prospects")
async def add_prospect(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop(d)
        try:
            given = need(form, "given", "first name", 80)
            family = need(form, "family", "last name", 80)
            email = email_of(form, "email")
            phone = text_of(form, "phone", 30)
            if not (email or phone):
                raise Refused("Please give an email or a phone number, so we can reply.")
            v = _values(d, form, prop["id"])
            _read_words(d, prop["id"], v["notes"])
            with attempt(d):
                party = create_person(d.session, given, family, registered_at=prop["id"])
                _add_contacts(d, party, email, phone)
                new = d.value(
                    "INSERT INTO leasing.prospect (property_id, party_id, interest, source, "
                    "category_id, desired_on, budget, notes, assigned_party_id) VALUES (:p, "
                    ":party, :interest, :source, :category, :desired, :budget, :notes, "
                    ":assigned) RETURNING id",
                    p=prop["id"],
                    party=party,
                    **v,
                )
                d.session.execute(
                    text(
                        "INSERT INTO identity.party_role (party_id, role, entity_id, valid) "
                        "VALUES (:p, 'prospect', :e, tstzrange(now(), NULL))"
                    ),
                    {"p": party, "e": prop["id"]},
                )
        except Refused as why:
            return _form_page(request, d, problem=str(why), f=form, status=422)
        return go(f"/team/prospects/{new}", "prospect_added")


def _prospect(d, prospect_id: uuid.UUID) -> dict:
    row = d.row(LIST_SQL + " AND x.id = :i", props=d.team_properties, i=prospect_id)
    if row is None:
        raise HTTPException(404, "No such prospect under your access.")
    return dict(row)


def _detail_page(request, d, prospect_id, *, problem=None, status=200):
    x = _prospect(d, prospect_id)
    prop = _prop(d)
    contacts = {
        r["channel"]: r["value"]
        for r in d.rows(
            "SELECT channel::text AS channel, value FROM identity.contact_point WHERE "
            "party_id = :p AND retired_at IS NULL ORDER BY created_at",
            p=x["party_id"],
        )
    }
    resp = page(
        request,
        "team/prospect.html",
        d,
        **_base(d, "prospects"),
        x=x,
        contacts=contacts,
        activity=d.rows(
            "SELECT kind, body, occurred_at, recorded_by FROM leasing.prospect_activity "
            "WHERE prospect_id = :i ORDER BY occurred_at DESC, recorded_at DESC",
            i=prospect_id,
        ),
        words=STAGE_WORDS,
        moves=[(k, w) for k, w in STAGES if k in OPEN_STAGES and k != x["stage"]],
        interests=INTERESTS,
        interest_words=dict(INTERESTS),
        sources=SOURCES,
        source_words=dict(SOURCES),
        activity_kinds=ACTIVITY,
        activity_words=dict(ACTIVITY) | {"stage": "Stage"},
        lost_reasons=[(r, r) for r in LOST_REASONS],
        kinds=_types(d, prop["id"]),
        team=_team(d, prop["id"]),
        today=date.today().isoformat(),
        problem=problem,
    )
    resp.status_code = status
    return resp


@router.get("/prospects/{prospect_id}")
def prospect(request: Request, prospect_id: uuid.UUID):
    with team_door(request) as d:
        return _detail_page(request, d, prospect_id)


@router.post("/prospects/{prospect_id}/edit")
async def edit_prospect(request: Request, prospect_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _prospect(d, prospect_id)
        prop = _prop(d)
        try:
            v = _values(d, form, prop["id"])
            _read_words(d, prop["id"], v["notes"])
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE leasing.prospect SET interest = :interest, source = :source, "
                        "category_id = :category, desired_on = :desired, budget = :budget, "
                        "notes = :notes, assigned_party_id = :assigned WHERE id = :i"
                    ),
                    {**v, "i": x["id"]},
                )
        except Refused as why:
            return _detail_page(request, d, prospect_id, problem=str(why), status=422)
        return go(f"/team/prospects/{prospect_id}", "prospect_saved")


def _log(d, prospect_id, kind: str, body: str, at=None) -> None:
    d.session.execute(
        text(
            "INSERT INTO leasing.prospect_activity (prospect_id, kind, body, occurred_at, "
            "recorded_by) VALUES (:i, :k, :b, coalesce(CAST(:at AS timestamptz), "
            "clock_timestamp()), (SELECT concat_ws(' ', given_name, family_name) FROM "
            "identity.party WHERE id = :me))"
        ),
        {"i": prospect_id, "k": kind, "b": body, "at": at, "me": d.party_id},
    )


@router.post("/prospects/{prospect_id}/activity")
async def log_activity(request: Request, prospect_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _prospect(d, prospect_id)
        try:
            kind = form.get("kind") or ""
            if kind not in dict(ACTIVITY):
                raise Refused("Choose what kind of contact it was.")
            body = need(form, "body", "what happened", 4000)
            on = day_of(form, "occurred_on", "date")
            if on and on > date.today():
                raise Refused("Log a contact once it has happened.")
            _read_words(d, _prop(d)["id"], body)
            with attempt(d):
                _log(d, x["id"], kind, body, on.isoformat() + " 12:00" if on else None)
                if x["stage"] == "new" and kind in ("call", "email", "text", "tour"):
                    d.session.execute(
                        text(
                            "UPDATE leasing.prospect SET stage = CAST(:s AS "
                            "leasing.prospect_stage) WHERE id = :i"
                        ),
                        {"s": "touring" if kind == "tour" else "contacted", "i": x["id"]},
                    )
        except Refused as why:
            return _detail_page(request, d, prospect_id, problem=str(why), status=422)
        return go(f"/team/prospects/{prospect_id}", "prospect_logged")


@router.post("/prospects/{prospect_id}/stage")
async def move_stage(request: Request, prospect_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _prospect(d, prospect_id)
        try:
            stage = form.get("stage") or ""
            if stage not in OPEN_STAGES:
                raise Refused("Choose the stage from the list.")
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE leasing.prospect SET stage = CAST(:s AS leasing.prospect_stage), "
                        "lost_reason = NULL WHERE id = :i"
                    ),
                    {"s": stage, "i": x["id"]},
                )
                _log(d, x["id"], "stage", f"{STAGE_WORDS[x['stage']]} to {STAGE_WORDS[stage]}")
        except Refused as why:
            return _detail_page(request, d, prospect_id, problem=str(why), status=422)
        return go(
            f"/team/prospects/{prospect_id}",
            "prospect_reopened" if x["stage"] == "lost" else "prospect_moved",
        )


@router.post("/prospects/{prospect_id}/lost")
async def mark_lost(request: Request, prospect_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        x = _prospect(d, prospect_id)
        try:
            if x["stage"] in ("leased", "lost"):
                raise Refused("This prospect is already closed.")
            reason = form.get("reason") or ""
            if reason not in LOST_REASONS:
                raise Refused("Choose why they did not go ahead.")
            note = text_of(form, "note", 300)
            _read_words(d, _prop(d)["id"], note)
            said = f"{reason}: {note}" if note else reason
            with attempt(d):
                d.session.execute(
                    text(
                        "UPDATE leasing.prospect SET stage = 'lost', lost_reason = :r WHERE id = :i"
                    ),
                    {"r": said, "i": x["id"]},
                )
                _log(d, x["id"], "stage", f"{STAGE_WORDS[x['stage']]} to Lost: {said}")
        except Refused as why:
            return _detail_page(request, d, prospect_id, problem=str(why), status=422)
        return go(f"/team/prospects/{prospect_id}", "prospect_lost")
