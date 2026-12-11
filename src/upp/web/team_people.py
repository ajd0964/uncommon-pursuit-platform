"""Team Members And Access (decision 0082).

Before this screen a new property had no one but the Principal who opened it, and nobody
could be added to the team: every sign-in came from the demonstration setup. Here a person
holding Team Members And Access adds a team member (name, email, role, properties), and the
platform makes the person, gives them the team role at each property chosen and the role's
rights there, and emails a one-time link to choose a password. The same screen gives an
existing member another role or property, and ends an assignment on the day (Delete).
Row-level security keeps it to the properties the caller's own team role reaches
(migration 0037: access.assignment, identity.party_role).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.identity import invite as invitations
from upp.identity.service import create_person, grant_role
from upp.web.core import FLASHES, Door, form_of, go, page
from upp.web.entry import Refused, attempt, email_of, need
from upp.web.team import _base, portfolio_properties, team_door
from upp.web.team_comms import sender

router = APIRouter(prefix="/team/admin/people")

FLASHES.update(
    {
        "member_added": ("ok", "Team member added. Their invitation to choose a password is sent."),
        "access_given": ("ok", "Access given."),
        "access_ended": ("ok", "Access ended today. It stays on the record."),
        "member_invited": ("ok", "A new invitation is on its way."),
    }
)

PEOPLE_SQL = """
SELECT p.id, p.given_name, p.family_name, a.login, a.last_sign_in_at, a.disabled_at,
       (a.last_sign_in_at IS NOT NULL OR EXISTS (SELECT 1 FROM identity.invitation i
           WHERE i.user_account_id = a.id AND i.used_at IS NOT NULL) OR NOT EXISTS
           (SELECT 1 FROM identity.invitation i WHERE i.user_account_id = a.id))
           AS has_password,
       (SELECT max(i.expires_at) FROM identity.invitation i WHERE i.user_account_id = a.id
           AND i.used_at IS NULL) AS invite_expires
  FROM identity.party p
  LEFT JOIN identity.user_account a ON a.party_id = p.id
 WHERE EXISTS (SELECT 1 FROM identity.party_role r WHERE r.party_id = p.id
                 AND r.role = 'team_member' AND r.entity_id = ANY(:p))
 ORDER BY p.family_name, p.given_name
"""

ASSIGNMENTS_SQL = """
SELECT x.id, x.party_id, x.entity_id, lower(x.valid) AS since, upper(x.valid) AS until,
       r.key AS role_key, r.name AS role, e.shortcode, coalesce(e.display_name, e.legal_name)
       AS place
  FROM access.assignment x
  JOIN access.role r ON r.id = x.role_id
  JOIN entity.entity e ON e.id = x.entity_id
 WHERE x.entity_id = ANY(:p) AND r.door = 'team'
 ORDER BY upper(x.valid) IS NOT NULL, e.shortcode, r.name
"""


def _now() -> datetime:
    return datetime.now(UTC)


def _roles(d: Door) -> list[tuple[str, str]]:
    return [
        (r["key"], r["name"])
        for r in d.rows(
            "SELECT key, name FROM access.role WHERE door = 'team' AND retired_at IS NULL "
            "ORDER BY created_at"
        )
    ]


def _people(d: Door) -> list[dict]:
    people = [dict(r) for r in d.rows(PEOPLE_SQL, p=d.all_properties)]
    held: dict[uuid.UUID, list[dict]] = {}
    for a in d.rows(ASSIGNMENTS_SQL, p=d.all_properties):
        held.setdefault(a["party_id"], []).append(dict(a))
    now = _now()
    for p in people:
        p["access"] = held.get(p["id"], [])
        p["current"] = [a for a in p["access"] if a["until"] is None or a["until"] > now]
        if p["login"] is None:
            p["sign_in"] = "none"
        elif p["disabled_at"]:
            p["sign_in"] = "off"
        elif p["has_password"]:
            p["sign_in"] = "active"
        else:
            p["sign_in"] = "invited"
    return people


def _page(request, d: Door, *, problem=None, f=None, status=200):
    props = portfolio_properties(d)
    resp = page(
        request,
        "team/people.html",
        d,
        people=_people(d),
        roles=_roles(d),
        places=[(p["id"], f"{p['name']} ({p['shortcode']})") for p in props],
        problem=problem,
        f=f or {},
        **{**_base(d, "people"), "scope": d.scope},
    )
    resp.status_code = status
    return resp


@router.get("")
def people_page(request: Request):
    with team_door(request) as d:
        return _page(request, d)


def _places(d: Door, form) -> list[uuid.UUID]:
    raw = form.getlist("places") if hasattr(form, "getlist") else form.get("places")
    if isinstance(raw, str):
        raw = [raw]
    chosen = []
    for v in raw or []:
        try:
            u = uuid.UUID(v)
        except ValueError:
            continue
        if u in d.all_properties:
            chosen.append(u)
    if not chosen:
        raise Refused("Choose at least one property.")
    return chosen


def _role(d: Door, key: str) -> str:
    if key not in {k for k, _ in _roles(d)}:
        raise Refused("Choose the role from the list.")
    return key


def _give(d: Door, party, role_key: str, place, now: datetime) -> None:
    """The team role at the property (row-level security reads it) and the role's rights
    there (the console reads them), once each."""
    if not d.value(
        "SELECT 1 FROM identity.party_role WHERE party_id = :p AND role = 'team_member' "
        "AND entity_id = :e AND valid @> now()",
        p=party,
        e=place,
    ):
        grant_role(d.session, party, "team_member", place, start=now)
    if d.value(
        "SELECT 1 FROM access.assignment x JOIN access.role r ON r.id = x.role_id "
        "WHERE x.party_id = :p AND x.entity_id = :e AND r.key = :k AND x.valid @> now()",
        p=party,
        e=place,
        k=role_key,
    ):
        return
    d.session.execute(
        text(
            "INSERT INTO access.assignment (party_id, role_id, entity_id, valid) "
            "SELECT :p, id, :e, tstzrange(:s, NULL) FROM access.role WHERE key = :k"
        ),
        {"p": party, "e": place, "s": now, "k": role_key},
    )


async def _form(request: Request, d: Door):
    form = await request.form()
    await form_of(request, d)  # origin and form token
    return form


@router.post("")
async def add_member(request: Request):
    with team_door(request) as d:
        form = await _form(request, d)
        flat = dict(form)
        try:
            given = need(flat, "given_name", "first name", 80)
            family = need(flat, "family_name", "last name", 80)
            email = email_of(flat, "email")
            if not email:
                raise Refused("Give the person's email address. Their invitation goes there.")
            role_key = _role(d, flat.get("role") or "")
            places = _places(d, form)
            now = _now()
            with attempt(d):
                party = create_person(d.session, given, family, registered_at=places[0])
                for place in places:
                    _give(d, party, role_key, place, now)
                name = d.value(
                    "SELECT coalesce(display_name, legal_name) FROM entity.entity WHERE id = :e",
                    e=places[0],
                )
                invitations.invite(
                    d.session,
                    party=party,
                    email=email,
                    door="team",
                    given_name=given,
                    place=name,
                    property_id=places[0],
                    by_party=d.party_id,
                    now=now,
                    sender=sender(request),
                    base_url=str(request.base_url).rstrip("/"),
                )
        except (Refused, invitations.Refused) as why:
            return _page(request, d, problem=str(why), f=flat, status=422)
    return go("/team/admin/people", "member_added")


def _member_or_404(d: Door, party: uuid.UUID) -> dict:
    p = next((x for x in _people(d) if x["id"] == party), None)
    if p is None:
        raise HTTPException(404, "No such team member under your access.")
    return p


@router.post("/{party_id}/access")
async def give_access(request: Request, party_id: uuid.UUID):
    with team_door(request) as d:
        form = await _form(request, d)
        _member_or_404(d, party_id)
        try:
            role_key = _role(d, form.get("role") or "")
            places = _places(d, form)
            with attempt(d):
                for place in places:
                    _give(d, party_id, role_key, place, _now())
        except Refused as why:
            return _page(request, d, problem=str(why), status=422)
    return go(f"/team/admin/people#m-{party_id}", "access_given")


@router.post("/{party_id}/invite")
async def invite_again(request: Request, party_id: uuid.UUID):
    with team_door(request) as d:
        form = await _form(request, d)
        p = _member_or_404(d, party_id)
        place = (p["current"] or [{}])[0].get("entity_id")
        if place is None:
            return _page(request, d, problem="Give access first, then invite.", status=422)
        try:
            with attempt(d):
                invitations.invite(
                    d.session,
                    party=party_id,
                    email=p["login"] or (form.get("email") or ""),
                    door="team",
                    given_name=p["given_name"] or "",
                    place=(p["current"] or [{}])[0].get("place") or "",
                    property_id=place,
                    by_party=d.party_id,
                    now=_now(),
                    sender=sender(request),
                    base_url=str(request.base_url).rstrip("/"),
                )
        except (Refused, invitations.Refused) as why:
            return _page(request, d, problem=str(why), status=422)
    return go(f"/team/admin/people#m-{party_id}", "member_invited")


@router.post("/assignments/{assignment_id}/end")
async def end_access(request: Request, assignment_id: uuid.UUID):
    with team_door(request) as d:
        await _form(request, d)
        a = d.row(
            "SELECT party_id, entity_id FROM access.assignment WHERE id = :a "
            "AND entity_id = ANY(:p)",
            a=assignment_id,
            p=d.all_properties,
        )
        if a is None:
            raise HTTPException(404, "No such assignment under your access.")
        if a["party_id"] == d.party_id:
            return _page(
                request, d, problem="Someone else ends your own access, never you.", status=422
            )
        now = _now()
        d.session.execute(
            text(
                "UPDATE access.assignment SET valid = tstzrange(lower(valid), :n) "
                "WHERE id = :a AND (upper(valid) IS NULL OR upper(valid) > :n)"
            ),
            {"a": assignment_id, "n": now},
        )
        # The team role at the property ends with the last assignment there.
        if not d.value(
            "SELECT 1 FROM access.assignment WHERE party_id = :p AND entity_id = :e "
            "AND valid @> CAST(:n AS timestamptz)",
            p=a["party_id"],
            e=a["entity_id"],
            n=now,
        ):
            d.session.execute(
                text(
                    "UPDATE identity.party_role SET valid = tstzrange(lower(valid), :n, '[)') "
                    "WHERE party_id = :p AND entity_id = :e AND role = 'team_member' "
                    "AND valid @> CAST(:n AS timestamptz)"
                ),
                {"p": a["party_id"], "e": a["entity_id"], "n": now},
            )
    return go("/team/admin/people", "access_ended")
