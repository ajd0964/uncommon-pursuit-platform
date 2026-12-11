"""Field mode (decision 0021): the phone-first screens for the team on site. The same
records, clocks and history as the console, laid out for one hand: the holder's own day,
clocks first, and each service request worked through on site, one tap per step."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from upp.service import field as fs
from upp.service import pm
from upp.service.access import access_now
from upp.service.service import next_standard_of_the_day
from upp.service.voice import VoiceRefused, add_voice, seconds_of
from upp.service.voice import notes as voice_notes
from upp.web import team_parts
from upp.web.core import form_of, go, page
from upp.web.team import REQUEST_SQL, SERVICE_SQL, _base, clock_state, team_door

router = APIRouter(prefix="/field")

# A field action saved on the phone may arrive late. The phone's time is used when it is no
# later than five minutes ahead of the server and no older than three days; otherwise the
# server's time is used. Both are kept on service.field_submission (decision 0022).
AHEAD = timedelta(minutes=5)
OLDEST = timedelta(days=3)


class Duplicate(Exception):
    """This action was already recorded under the same phone id."""


def _once(d, request: Request, floor: datetime | None = None) -> datetime | None:
    """Record the phone's id for this action (if it sent one) and return the time to record
    it at. Raises Duplicate when the same action was already recorded."""
    cid = request.headers.get("x-field-client-id")
    raw = request.headers.get("x-field-taken-at")
    if not cid:
        return None
    try:
        client_id = uuid.UUID(cid)
    except ValueError as exc:
        raise HTTPException(400, "Bad field id.") from exc
    if d.value("SELECT 1 FROM service.field_submission WHERE client_id = :c", c=client_id):
        raise Duplicate
    now = datetime.now(UTC)
    phone = None
    if raw:
        try:
            phone = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if phone.tzinfo is None:
                phone = None
        except ValueError:
            phone = None
    used = phone if phone and now - OLDEST <= phone <= now + AHEAD else now
    if floor and used < floor:
        used = floor
    d.session.execute(
        text(
            "INSERT INTO service.field_submission (client_id, party_id, path, phone_at, "
            "used_at) VALUES (:c, :p, :path, :ph, :u)"
        ),
        {"c": client_id, "p": d.party_id, "path": request.url.path, "ph": phone, "u": used},
    )
    return used


def _sort_key(r: dict, now: datetime):
    late = r["status"] in ("open", "responded") and (r["response_late"] or r["resolution_late"])
    due = r["response_due"] if r["status"] == "open" else r["resolution_due"]
    return (not late, due or datetime.max.replace(tzinfo=UTC), r["site"] or r["space"] or "")


@router.get("")
def today(request: Request):
    """The holder's day at the asset in scope: requests assigned to them, past the clock
    first, then those not yet assigned to anyone, then punch lists due."""
    with team_door(request) as d:
        ctx = _base(d, "field")
        prop = ctx["prop"]
        tz = prop["time_zone"] if prop else "UTC"
        now = datetime.now(UTC)
        local = now.astimezone(ZoneInfo(tz))
        rows = [
            dict(r)
            for r in d.rows(
                SERVICE_SQL + " AND i.status IN ('open', 'responded')" + " ORDER BY i.reported_at",
                p=d.team_properties,
            )
        ]
        mine_ids = {
            r["id"]
            for r in d.rows(
                "SELECT id FROM service.service_issue WHERE property_id = ANY(:p) "
                "AND assigned_to = :me AND status IN ('open', 'responded')",
                p=d.team_properties,
                me=d.party_id,
            )
        }
        unassigned_ids = {
            r["id"]
            for r in d.rows(
                "SELECT id FROM service.service_issue WHERE property_id = ANY(:p) "
                "AND assigned_to IS NULL AND status IN ('open', 'responded')",
                p=d.team_properties,
            )
        }
        for r in rows:
            r["clock"], r["tone"] = clock_state(r, now)
            r["due"] = r["response_due"] if r["status"] == "open" else r["resolution_due"]
            r["late"] = r["tone"] == "urgent"
        rows.sort(key=lambda r: _sort_key(r, now))
        mine = [r for r in rows if r["id"] in mine_ids]
        open_ = [r for r in rows if r["id"] in unassigned_ids]
        others = len(rows) - len(mine) - len(open_)
        punch = d.rows(
            "SELECT i.id, i.due_by, i.items_total, i.items_complete, sp.code AS site "
            "FROM service.inspection i JOIN inventory.space sp ON sp.id = i.space_id "
            "WHERE i.property_id = ANY(:p) AND i.kind = 'move_in_punch_list' "
            "AND i.completed_at IS NULL ORDER BY i.due_by",
            p=d.team_properties,
        )
        lineup = None
        standard = None
        if prop:
            lineup = d.row(
                "SELECT l.standard_of_the_day, l.held_at, concat_ws(' ', p.given_name, "
                "p.family_name) AS senior FROM service.daily_lineup l LEFT JOIN "
                "identity.party p ON p.id = l.senior_designee WHERE l.property_id = :p "
                "AND l.shift_date = :d ORDER BY l.held_at DESC LIMIT 1",
                p=prop["id"],
                d=local.date(),
            )
            standard = (
                lineup["standard_of_the_day"]
                if lineup
                else next_standard_of_the_day(d.session, prop["id"])
            )
        walk_next = _route_rows(d, prop["id"])[:1] if prop else []
        return page(
            request,
            "field/today.html",
            d,
            **ctx,
            tab="today",
            local=local,
            tz=tz,
            mine=mine,
            open=open_,
            others=others,
            late=sum(1 for r in mine + open_ if r["late"]),
            due_today=sum(
                1
                for r in mine + open_
                if not r["late"]
                and r["due"]
                and r["due"].astimezone(ZoneInfo(tz)).date() == local.date()
            ),
            punch=punch,
            walk_next=walk_next[0] if walk_next else None,
            lineup=lineup,
            standard=standard,
        )


def _issue_or_404(d, issue_id: uuid.UUID) -> dict:
    i = d.row(REQUEST_SQL + " AND i.id = :i", p=d.team_properties, i=issue_id)
    if i is None:
        raise HTTPException(404, "No such request at your community.")
    return dict(i)


@router.get("/requests/{issue_id}")
def request_on_site(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        ctx = _base(d, "field")
        i = _issue_or_404(d, issue_id)
        now = datetime.now(UTC)
        i["clock"], i["tone"] = clock_state(i, now)
        v = fs.visit(d.session, issue_id)
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        rc = d.row(RECOVERY_SQL, i=issue_id)
        pmo = pm.occurrence_for_issue(d.session, issue_id)
        kind = d.value(
            "SELECT kind::text FROM inventory.equipment WHERE id = :q", q=i.get("equipment_id")
        )
        return page(
            request,
            "field/request.html",
            d,
            **ctx,
            pmo=pmo,
            parts=team_parts.request_parts(d, issue_id),
            stock_choices=team_parts.choices(d, i["property_id"], kind)
            if i["status"] in ("open", "responded")
            else [],
            checks=pm.checklist(d.session, pmo["id"]) if pmo else [],
            i=i,
            v=v,
            tz=tz,
            now=now,
            open_=i["status"] in ("open", "responded"),
            rc=rc,
            tab="today",
            acc=access_now(d.session, issue_id),
            voices=voice_notes(d.session, issue_id),
        )


@router.post("/requests/{issue_id}/arrive")
async def arrive(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        if i["status"] not in ("open", "responded"):
            return go(f"/field/requests/{issue_id}")
        try:
            at = _once(d, request, i["reported_at"])
        except Duplicate:
            return go(f"/field/requests/{issue_id}")
        fs.arrive(d.session, issue_id, by_party=d.party_id, at=at)
    return go(f"/field/requests/{issue_id}", "arrived")


@router.post("/requests/{issue_id}/note")
async def add_note(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        kind = form.get("kind", "")
        words = (form.get("words") or "").strip()
        if kind not in ("found", "parts", "signed", "note_left") or not words:
            return go(f"/field/requests/{issue_id}")
        if i["status"] not in ("open", "responded"):
            return go(f"/field/requests/{issue_id}")
        try:
            at = _once(d, request, i["reported_at"])
        except Duplicate:
            return go(f"/field/requests/{issue_id}")
        fs.note(d.session, issue_id, kind, words, by_party=d.party_id, at=at)
    return go(f"/field/requests/{issue_id}", "noted")


@router.post("/requests/{issue_id}/parts")
async def use_parts(request: Request, issue_id: uuid.UUID):
    """Parts from stock to this request, costed to it (decision 0041)."""
    back = f"/field/requests/{issue_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        line = team_parts.stock_line(d, form.get("line"))
        qty = team_parts.quantity(form.get("quantity"))
        if not line or not qty or line[2] != i["property_id"]:
            return go(back + "#parts")
        if i["status"] not in ("open", "responded"):
            return go(back)
        try:
            _once(d, request, i["reported_at"])
        except Duplicate:
            return go(back + "#parts")
    done = team_parts.post_issue(
        request, line=line, qty=qty, issue_id=issue_id, party_id=d.party_id
    )
    return go(back + "#parts", done)


@router.post("/requests/{issue_id}/photo")
async def add_photo(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        stage = form.get("stage", "")
        upload = form.get("photo")
        if stage not in ("before", "after") or upload is None or isinstance(upload, str):
            return go(f"/field/requests/{issue_id}")
        content = await upload.read()
        if i["status"] not in ("open", "responded") or not content:
            return go(f"/field/requests/{issue_id}")
        try:
            at = _once(d, request, i["reported_at"])
        except Duplicate:
            return go(f"/field/requests/{issue_id}")
        try:
            fs.add_photo(
                d.session,
                issue_id,
                stage=stage,
                content=content,
                media_type=(upload.content_type or "").lower(),
                by_party=d.party_id,
                at=at,
            )
        except ValueError:
            return go(f"/field/requests/{issue_id}", "photo_refused")
    return go(f"/field/requests/{issue_id}", "photo_saved")


@router.post("/requests/{issue_id}/voice")
async def add_voice_note(request: Request, issue_id: uuid.UUID):
    """A voice note from the field phone (decision 0051), transcribed beside it."""
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        upload = form.get("voice")
        if upload is None or isinstance(upload, str) or not upload.filename:
            return go(f"/field/requests/{issue_id}")
        if i["status"] not in ("open", "responded"):
            return go(f"/field/requests/{issue_id}")
        content = await upload.read()
        try:
            _once(d, request, i["reported_at"])
        except Duplicate:
            return go(f"/field/requests/{issue_id}")
        try:
            add_voice(
                d.session,
                issue_id,
                content=content,
                media_type=upload.content_type or "",
                by_party=d.party_id,
                seconds=seconds_of(form.get("voice_seconds")),
            )
        except VoiceRefused:
            return go(f"/field/requests/{issue_id}", "voice_refused")
    return go(f"/field/requests/{issue_id}", "voice_saved")


@router.get("/voice/{voice_id}")
def voice(request: Request, voice_id: uuid.UUID):
    with team_door(request) as d:
        v = d.row(
            "SELECT v.media_type, v.content FROM service.issue_voice v "
            "JOIN service.service_issue i ON i.id = v.issue_id "
            "WHERE v.id = :v AND i.property_id = ANY(:p)",
            v=voice_id,
            p=d.team_properties,
        )
        if v is None:
            raise HTTPException(404)
        return Response(
            bytes(v["content"]),
            media_type=v["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


@router.post("/requests/{issue_id}/resolve")
async def resolve(request: Request, issue_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        if i["status"] not in ("open", "responded"):
            return go(f"/field/requests/{issue_id}")
        try:
            at = _once(d, request, i["reported_at"])
        except Duplicate:
            return go("/field")
        try:
            fs.resolve_on_site(
                d.session, issue_id, words=form.get("words") or "", by_party=d.party_id, at=at
            )
        except fs.FieldStepMissing:
            return go(f"/field/requests/{issue_id}", "steps_missing")
        from upp.notify import events

        events.service_update(
            d.session, events.sender_of(request), issue_id, "resolve", form.get("words") or ""
        )
    return go("/field", "resolved")


@router.post("/requests/{issue_id}/check/{position}")
async def check(request: Request, issue_id: uuid.UUID, position: int):
    """Mark one step of a preventive checklist, with its reading and photo when it asks."""
    back = f"/field/requests/{issue_id}#step-{position}"
    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        o = pm.occurrence_for_issue(d.session, issue_id)
        if o is None:
            raise HTTPException(404)
        if i["status"] not in ("open", "responded") or o["completed_at"] or o["skipped_at"]:
            return go(f"/field/requests/{issue_id}")
        if position not in [s["position"] for s in pm.open_steps_rows(d.session, o["id"])]:
            return go(back)
        result = form.get("result", "")
        reading = None
        if (form.get("reading") or "").strip():
            try:
                reading = Decimal(form.get("reading").replace(",", "").strip())
            except InvalidOperation:
                return go(back, "check_refused")
        try:
            at = _once(d, request, i["reported_at"])
        except Duplicate:
            return go(back)
        photo_id = None
        upload = form.get("photo")
        if upload is not None and not isinstance(upload, str):
            content = await upload.read()
            if content:
                try:
                    photo_id = fs.add_photo(
                        d.session,
                        issue_id,
                        stage="after",
                        content=content,
                        media_type=(upload.content_type or "").lower(),
                        by_party=d.party_id,
                        at=at,
                    )
                except ValueError:
                    return go(back, "photo_refused")
        try:
            with d.session.begin_nested():
                pm.mark(
                    d.session,
                    o["id"],
                    position,
                    result,
                    by_party=d.party_id,
                    note=form.get("note"),
                    reading=reading,
                    photo_id=photo_id,
                    at=at,
                )
        except (ValueError, DBAPIError):
            return go(back, "check_refused")
    return go(back, "pm_checked")


@router.get("/photos/{photo_id}")
def photo(request: Request, photo_id: uuid.UUID):
    with team_door(request) as d:
        p = d.row(
            "SELECT ph.media_type, ph.content FROM service.issue_photo ph "
            "JOIN service.service_issue i ON i.id = ph.issue_id "
            "WHERE ph.id = :ph AND i.property_id = ANY(:p)",
            ph=photo_id,
            p=d.team_properties,
        )
        if p is None:
            raise HTTPException(404)
        return Response(
            bytes(p["content"]),
            media_type=p["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


# Report something --------------------------------------------------------------------------

REPORT_CATEGORIES = ("routine_maintenance", "emergency_maintenance", "noise_neighbor", "other")

SITES_SQL = """
SELECT sp.id, sp.code,
       (SELECT a.id FROM agreement.agreement_space s JOIN agreement.agreement a
           ON a.id = s.agreement_id WHERE s.space_id = sp.id
          AND a.status NOT IN ('ended', 'cancelled') ORDER BY a.id DESC LIMIT 1) AS agreement_id
  FROM inventory.space sp
 WHERE sp.property_id = ANY(:p) AND sp.space_type = 'lot' AND sp.retired_at IS NULL
 ORDER BY sp.code
"""


@router.get("/report")
def report_form(request: Request):
    with team_door(request) as d:
        ctx = _base(d, "field")
        cats = d.rows(
            "SELECT code, name FROM service.issue_category WHERE code = ANY(:c)",
            c=list(REPORT_CATEGORIES),
        )
        order = {c: i for i, c in enumerate(REPORT_CATEGORIES)}
        return page(
            request,
            "field/report.html",
            d,
            **ctx,
            tab="report",
            sites=d.rows(SITES_SQL, p=d.team_properties),
            categories=sorted(cats, key=lambda c: order[c["code"]]),
        )


@router.post("/report")
async def report_save(request: Request):
    """A need the team member saw on site: recorded with its clock from the category's
    standard, at the time the phone recorded it, with the photo as its before photo."""
    from upp.service.service import report_issue

    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _base(d, "field")["prop"]
        category = form.get("category", "")
        summary = (form.get("summary") or "").strip()
        code = (form.get("site") or "").strip()
        if category not in REPORT_CATEGORIES or not summary or prop is None:
            return go("/field/report", "report_incomplete")
        site = None
        if code:
            site = next(
                (s for s in d.rows(SITES_SQL, p=d.team_properties) if s["code"] == code), None
            )
            if site is None:
                return go("/field/report", "report_incomplete")
        try:
            at = _once(d, request)
        except Duplicate:
            return go("/field")
        issue = report_issue(
            d.session,
            property_id=prop["id"],
            category=category,
            channel="staff_observed",
            summary=summary[:120],
            their_words=None,
            space_id=site["id"] if site else None,
            agreement_id=site["agreement_id"] if site else None,
            reported_at=at,
        )
        done = "reported"
        upload = form.get("photo")
        if upload is not None and not isinstance(upload, str):
            content = await upload.read()
            if content:
                try:
                    fs.add_photo(
                        d.session,
                        issue.id,
                        stage="before",
                        content=content,
                        media_type=(upload.content_type or "").lower(),
                        by_party=d.party_id,
                        at=at,
                    )
                except ValueError:
                    done = "reported_photo_refused"
    return go(f"/field/requests/{issue.id}", done)


# Working without signal ---------------------------------------------------------------------


@router.get("/sw.js")
def service_worker():
    """Served from /field so its scope is field mode alone."""
    from pathlib import Path

    js = (Path(__file__).parent / "static" / "field-sw.js").read_text()
    return Response(
        js,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/field"},
    )


@router.get("/offline")
def offline(request: Request):
    """The page a phone shows when it has no signal and has not saved the page asked for."""
    return page(request, "field/offline.html", None, tab="")


# Home site walks (decision 0023) ------------------------------------------------------------


def _prop_or_404(d) -> dict:
    prop = _base(d, "field")["prop"]
    if prop is None:
        raise HTTPException(404, "No community in scope.")
    return prop


def _route_rows(d, property_id: uuid.UUID) -> list[dict]:
    """Each route with its home sites, when it was last walked and any walk under way: walks
    under way first, then the route walked longest ago."""
    from upp.service import walk as ws

    last = {
        r["route"]: dict(r)
        for r in d.rows(
            "SELECT route, max(completed_at) AS last_walked, "
            "(array_agg(id ORDER BY started_at DESC) FILTER (WHERE completed_at IS NULL))[1] "
            "AS open_id FROM service.walk WHERE property_id = :p GROUP BY route",
            p=property_id,
        )
    }
    rows = []
    for r in ws.routes(d.session, property_id):
        seen = last.get(r.name, {})
        rows.append(
            {
                "key": r.key,
                "name": r.name,
                "badge": (
                    "".join(w[0] for w in r.name.split()[:2]).upper()
                    if r.section_id
                    else r.sites[0]["code"]
                ),
                "sites": len(r.sites),
                "last_walked": seen.get("last_walked"),
                "open_id": seen.get("open_id"),
            }
        )
    never = datetime.min.replace(tzinfo=UTC)
    rows.sort(key=lambda r: (r["open_id"] is None, r["last_walked"] or never))
    return rows


@router.get("/walks")
def walks(request: Request):
    """Every route at the asset, the one walked longest ago first, and any walk under way."""
    from upp.service import walk as ws

    with team_door(request) as d:
        ctx = _base(d, "field")
        prop = ctx["prop"]
        rows = _route_rows(d, prop["id"]) if prop else []
        return page(
            request,
            "field/walks.html",
            d,
            **ctx,
            tab="walks",
            tz=prop["time_zone"] if prop else "UTC",
            routes=rows,
            checks=ws.checklist(d.session, prop["id"]) if prop else [],
        )


@router.post("/walks/start")
async def walk_start(request: Request):
    from upp.service import walk as ws

    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        key = form.get("route")
        route = next((r for r in ws.routes(d.session, prop["id"]) if r.key == key), None)
        if route is None or not route.sites:
            return go("/field/walks")
        try:
            at = _once(d, request)
        except Duplicate:
            return go("/field/walks")
        walk_id = ws.start(d.session, prop["id"], route, by_party=d.party_id, at=at)
    return go(f"/field/walks/{walk_id}")


def _walk_or_404(d, walk_id: uuid.UUID) -> dict:
    w = d.row(
        "SELECT w.*, concat_ws(' ', p.given_name, p.family_name) AS started_by_name "
        "FROM service.walk w LEFT JOIN identity.party p ON p.id = w.started_by "
        "WHERE w.id = :w AND w.property_id = ANY(:p)",
        w=walk_id,
        p=d.team_properties,
    )
    if w is None:
        raise HTTPException(404, "No such walk at your community.")
    return dict(w)


def _walk_sites(d, walk_id: uuid.UUID) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT ws.space_id AS id, sp.code, ws.position, "
            "(SELECT a.id FROM agreement.agreement_space s JOIN agreement.agreement a "
            "ON a.id = s.agreement_id WHERE s.space_id = sp.id AND a.status NOT IN "
            "('ended', 'cancelled') ORDER BY a.id DESC LIMIT 1) AS agreement_id "
            "FROM service.walk_site ws JOIN inventory.space sp ON sp.id = ws.space_id "
            "WHERE ws.walk_id = :w ORDER BY ws.position",
            w=walk_id,
        )
    ]


@router.get("/walks/{walk_id}")
def walk_page(request: Request, walk_id: uuid.UUID, site: str = ""):
    """The whole walk on one page, so it keeps working with no signal once loaded: one home
    site shown at a time, the next a tap away without a trip to the server."""
    from upp.service import walk as ws

    with team_door(request) as d:
        ctx = _base(d, "field")
        w = _walk_or_404(d, walk_id)
        checks = ws.walk_checks(d.session, walk_id)
        have = ws.marks(d.session, walk_id)
        sites = _walk_sites(d, walk_id)
        for s in sites:
            s["marks"] = [have.get((s["id"], c["id"])) for c in checks]
            s["marked"] = sum(1 for m in s["marks"] if m)
            s["notes"] = sum(1 for m in s["marks"] if m and m["outcome"] == "note")
            s["done"] = s["marked"] == len(checks)
        for n, s in enumerate(sites):
            s["next"] = next((x for x in sites[n + 1 :] if not x["done"]), None) or next(
                (x for x in sites[:n] if not x["done"]), None
            )
        asked = next((s for s in sites if s["code"] == site), None)
        if asked is None or asked["done"]:
            after = sites[sites.index(asked) + 1 :] if asked else sites
            now_site = next((s for s in after if not s["done"]), None) or next(
                (s for s in sites if not s["done"]), None
            )
        else:
            now_site = asked
        walked = sum(1 for s in sites if s["done"])
        return page(
            request,
            "field/walk.html",
            d,
            **ctx,
            tab="walks",
            tz=ctx["prop"]["time_zone"] if ctx["prop"] else "UTC",
            w=w,
            checks=checks,
            sites=sites,
            now_site=now_site,
            walked=walked,
            notes=sum(s["notes"] for s in sites),
        )


def _site_or_404(d, walk_id: uuid.UUID, code: str) -> dict:
    s = next((s for s in _walk_sites(d, walk_id) if s["code"] == code), None)
    if s is None:
        raise HTTPException(404, "That home site is not on this walk.")
    return s


@router.post("/walks/{walk_id}/ok")
async def walk_ok(request: Request, walk_id: uuid.UUID):
    """One check OK, or every check not yet marked at the home site when none is named."""
    from upp.service import walk as ws

    with team_door(request) as d:
        form = await form_of(request, d)
        w = _walk_or_404(d, walk_id)
        s = _site_or_404(d, walk_id, form.get("site", ""))
        back = f"/field/walks/{walk_id}?site={s['code']}"
        if w["completed_at"]:
            return go(back)
        checks = ws.walk_checks(d.session, walk_id)
        have = ws.marks(d.session, walk_id)
        named = form.get("check")
        if named:
            ids = [c["id"] for c in checks if str(c["id"]) == named]
        else:
            ids = [c["id"] for c in checks if (s["id"], c["id"]) not in have]
        if not ids:
            return go(back)
        try:
            at = _once(d, request, w["started_at"])
        except Duplicate:
            return go(back)
        done = ws.mark_ok(d.session, walk_id, s["id"], ids, by_party=d.party_id, at=at)
    return go(back, "walk_done" if done else "walk_marked")


@router.post("/walks/{walk_id}/note")
async def walk_note(request: Request, walk_id: uuid.UUID):
    from upp.service import walk as ws

    with team_door(request) as d:
        form = await form_of(request, d)
        w = _walk_or_404(d, walk_id)
        s = _site_or_404(d, walk_id, form.get("site", ""))
        back = f"/field/walks/{walk_id}?site={s['code']}"
        if w["completed_at"]:
            return go(back)
        check = next(
            (c for c in ws.walk_checks(d.session, walk_id) if str(c["id"]) == form.get("check")),
            None,
        )
        upload = form.get("photo")
        content = b""
        media_type = ""
        if upload is not None and not isinstance(upload, str):
            content = await upload.read()
            media_type = (upload.content_type or "").lower()
        words = (form.get("words") or "").strip()
        follow_up = form.get("follow_up", "")
        if (
            check is None
            or not words
            or follow_up not in ("request", "office")
            or not content
            or len(content) > fs.MAX_PHOTO
            or media_type not in fs.PHOTO_TYPES
        ):
            return go(back, "walk_refused")
        try:
            at = _once(d, request, w["started_at"])
        except Duplicate:
            return go(back)
        issue_id, done = ws.mark_note(
            d.session,
            walk_id,
            s["id"],
            check["id"],
            words=words,
            photo=content,
            media_type=media_type,
            follow_up=follow_up,
            agreement_id=s["agreement_id"],
            by_party=d.party_id,
            at=at,
        )
    return go(back, "walk_done" if done else ("walk_requested" if issue_id else "walk_marked"))


@router.get("/walks/photos/{mark_id}")
def walk_photo(request: Request, mark_id: uuid.UUID):
    with team_door(request) as d:
        p = d.row(
            "SELECT m.media_type, m.photo FROM service.walk_mark m JOIN service.walk w "
            "ON w.id = m.walk_id WHERE m.id = :m AND w.property_id = ANY(:p) "
            "AND m.photo IS NOT NULL",
            m=mark_id,
            p=d.team_properties,
        )
        if p is None:
            raise HTTPException(404)
        return Response(
            bytes(p["photo"]),
            media_type=p["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


# Move-in punch list (decision 0024) ---------------------------------------------------------


def _punch_or_404(d, inspection_id: uuid.UUID) -> dict:
    p = d.row(
        "SELECT i.id, i.due_by, i.completed_at, i.items_total, i.items_complete, i.agreement_id, "
        "sp.code AS site, (SELECT occurs_on FROM agreement.move_event m WHERE m.agreement_id = "
        "i.agreement_id AND m.kind = 'move_in') AS moved_in, "
        "coalesce((SELECT string_agg(concat_ws(' ', pa.given_name, pa.family_name), ' & ' "
        "ORDER BY ap.id) FROM agreement.agreement_party ap JOIN identity.party pa "
        "ON pa.id = ap.party_id WHERE ap.agreement_id = i.agreement_id AND ap.role = 'lessee'), "
        "'') AS household FROM service.inspection i JOIN inventory.space sp ON sp.id = i.space_id "
        "WHERE i.id = :i AND i.kind = 'move_in_punch_list' AND i.property_id = ANY(:p)",
        i=inspection_id,
        p=d.team_properties,
    )
    if p is None:
        raise HTTPException(404, "No such punch list at your community.")
    return dict(p)


@router.get("/punch/{inspection_id}")
def punch_list(request: Request, inspection_id: uuid.UUID):
    """The move-in punch list, area by area. Keys are handed over only at 100%."""
    from upp.service import punch as ps

    with team_door(request) as d:
        ctx = _base(d, "field")
        p = _punch_or_404(d, inspection_id)
        rows = ps.items(d.session, inspection_id)
        p = _punch_or_404(d, inspection_id)
        areas: dict[str, list] = {}
        for r in rows:
            areas.setdefault(r["area"], []).append(r)
        now = datetime.now(UTC)
        left = p["due_by"] - now if p["due_by"] else None
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        return page(
            request,
            "field/punch.html",
            d,
            **ctx,
            tab="today",
            tz=tz,
            p=p,
            areas=areas,
            done=sum(1 for r in rows if r["done"]),
            total=len(rows),
            late=left is not None and left.total_seconds() < 0 and not p["completed_at"],
            left=left,
            move_in_on=(p["due_by"] + timedelta(hours=48)).astimezone(ZoneInfo(tz)).date()
            if p["due_by"]
            else None,
        )


@router.post("/punch/{inspection_id}/mark")
async def punch_mark(request: Request, inspection_id: uuid.UUID):
    from upp.service import punch as ps

    with team_door(request) as d:
        form = await form_of(request, d)
        p = _punch_or_404(d, inspection_id)
        back = f"/field/punch/{inspection_id}"
        if p["completed_at"]:
            return go(back)
        try:
            item = uuid.UUID(form.get("item", ""))
        except ValueError:
            return go(back)
        upload = form.get("photo")
        content, media_type = None, None
        if upload is not None and not isinstance(upload, str):
            content = await upload.read() or None
            media_type = (upload.content_type or "").lower()
        if content and (len(content) > fs.MAX_PHOTO or media_type not in fs.PHOTO_TYPES):
            return go(back, "photo_refused")
        try:
            at = _once(d, request)
        except Duplicate:
            return go(back)
        complete = ps.mark(
            d.session,
            inspection_id,
            item,
            done=form.get("done", "1") != "0",
            by_party=d.party_id,
            photo=content,
            media_type=media_type,
            at=at,
        )
    return go(back, "punch_complete" if complete else "punch_marked")


@router.post("/punch/{inspection_id}/keys")
async def punch_keys(request: Request, inspection_id: uuid.UUID):
    from sqlalchemy.exc import DBAPIError

    from upp.service import punch as ps

    with team_door(request) as d:
        await form_of(request, d)
        p = _punch_or_404(d, inspection_id)
        back = f"/field/punch/{inspection_id}"
        if p["moved_in"]:
            return go(back)
        if not p["completed_at"] or p["items_complete"] != p["items_total"]:
            return go(back, "keys_refused")
        try:
            at = _once(d, request)
        except Duplicate:
            return go(back)
        try:
            with d.session.begin_nested():
                ps.hand_over_keys(d.session, inspection_id, at=at)
        except DBAPIError:
            return go(back, "keys_refused")
    return go(back, "keys_handed")


@router.get("/punch/photos/{mark_id}")
def punch_photo(request: Request, mark_id: uuid.UUID):
    with team_door(request) as d:
        p = d.row(
            "SELECT m.media_type, m.photo FROM service.punch_mark m JOIN service.punch_item it "
            "ON it.id = m.item_id JOIN service.inspection i ON i.id = it.inspection_id "
            "WHERE m.id = :m AND i.property_id = ANY(:p) AND m.photo IS NOT NULL",
            m=mark_id,
            p=d.team_properties,
        )
        if p is None:
            raise HTTPException(404)
        return Response(
            bytes(p["photo"]),
            media_type=p["media_type"],
            headers={"Cache-Control": "private, max-age=86400"},
        )


# Recovery in the field (decision 0024) ------------------------------------------------------

# Field mode carries the maintenance technician's gesture guideline (FieldOperationsAudit,
# screen 3). The guideline is shown, never enforced: above it, the judgment goes to the log.
FIELD_AUTHORITY = "authority.maintenance_technician"
GESTURE_KINDS = {"gift_card": "Gift card", "credit": "Credit on account", "other": "Other"}

RECOVERY_SQL = """
SELECT rc.*, concat_ws(' ', o.given_name, o.family_name) AS owner_name,
       g.description AS gesture_description, g.amount AS gesture_amount,
       g.over_guideline AS gesture_over, g.guideline AS gesture_guideline
  FROM service.recovery_case rc
  LEFT JOIN identity.party o ON o.id = rc.owner_party
  LEFT JOIN service.gesture g ON g.id = rc.gesture_id
 WHERE rc.issue_id = :i ORDER BY rc.opened_at DESC LIMIT 1
"""


def _guideline(d, prop_id) -> object:
    return d.value(
        "SELECT (governance.standard_at(:c, (now() AT TIME ZONE "
        "service.property_time_zone(:p))::date)).amount",
        c=FIELD_AUTHORITY,
        p=prop_id,
    )


@router.get("/requests/{issue_id}/recovery")
def recovery(request: Request, issue_id: uuid.UUID):
    """The Recovery Sequence on the phone: five steps in order, the gesture guideline shown,
    complete only on the resident's own words (D02 §06 via decision 0008)."""
    with team_door(request) as d:
        ctx = _base(d, "field")
        i = _issue_or_404(d, issue_id)
        now = datetime.now(UTC)
        i["clock"], i["tone"] = clock_state(i, now)
        rc = d.row(RECOVERY_SQL, i=issue_id)
        tz = ctx["prop"]["time_zone"] if ctx["prop"] else "UTC"
        step = 0
        if rc:
            rc = dict(rc)
            for n, col in enumerate(
                (
                    "acknowledged_at",
                    "apologized_at",
                    "acted_at",
                    "gesture_id",
                    "satisfaction_confirmed_at",
                ),
                start=1,
            ):
                if rc[col] is None:
                    step = n
                    break
            else:
                step = 6
        return page(
            request,
            "field/recovery.html",
            d,
            **ctx,
            tab="today",
            tz=tz,
            i=i,
            rc=rc,
            step=step,
            guideline=_guideline(d, i["property_id"]),
            kinds=GESTURE_KINDS,
            by_default=(now + timedelta(hours=2))
            .astimezone(ZoneInfo(tz))
            .strftime("%Y-%m-%dT%H:%M"),
        )


@router.post("/requests/{issue_id}/recovery/{action}")
async def recovery_step(request: Request, issue_id: uuid.UUID, action: str):
    from decimal import Decimal, InvalidOperation

    from upp.service import service as sv

    with team_door(request) as d:
        form = await form_of(request, d)
        i = _issue_or_404(d, issue_id)
        back = f"/field/requests/{issue_id}/recovery"
        rc = d.row(RECOVERY_SQL, i=issue_id)
        tz = ZoneInfo(_base(d, "field")["prop"]["time_zone"])
        words = (form.get("words") or "").strip()
        if action == "open":
            if rc:
                return go(back)
            try:
                at = _once(d, request, i["reported_at"])
            except Duplicate:
                return go(back)
            sv.open_recovery(d.session, issue_id, at=at)
            return go(back, "recovery_opened")
        if rc is None:
            return go(back)
        expected = {
            "acknowledge": rc["acknowledged_at"] is None,
            "apologize": rc["acknowledged_at"] is not None and rc["apologized_at"] is None,
            "act": rc["apologized_at"] is not None and rc["acted_at"] is None,
            "gesture": rc["acted_at"] is not None and rc["gesture_id"] is None,
            "confirm": rc["gesture_id"] is not None and rc["satisfaction_confirmed_at"] is None,
        }
        if not expected.get(action):
            return go(back)
        gesture = None
        if action == "apologize" and len(words) < 10:
            return go(back, "recovery_incomplete")
        if action == "confirm" and not words:
            return go(back, "recovery_incomplete")
        if action == "act":
            try:
                by = datetime.fromisoformat(form.get("by", "")).replace(tzinfo=tz)
            except ValueError:
                return go(back, "recovery_incomplete")
        if action == "gesture":
            kind = form.get("kind", "")
            try:
                amount = Decimal(form.get("amount") or "0").quantize(Decimal("0.01"))
            except InvalidOperation:
                return go(back, "recovery_incomplete")
            judgment = (form.get("judgment") or "").strip()
            guideline = _guideline(d, i["property_id"])
            if (
                kind not in GESTURE_KINDS
                or amount < 0
                or (kind == "other" and len(words) < 5)
                or (guideline is not None and amount > guideline and len(judgment) < 10)
            ):
                return go(back, "gesture_incomplete")
            description = GESTURE_KINDS[kind] + (f": {words}" if words else "")
            gesture = (description, amount, judgment or None)
        try:
            at = _once(d, request, rc["opened_at"])
        except Duplicate:
            return go(back)
        if action == "acknowledge":
            sv.acknowledge(d.session, rc["id"], at=at)
        elif action == "apologize":
            sv.apologize(d.session, rc["id"], words, at=at)
        elif action == "act":
            sv.act(d.session, rc["id"], owner=d.party_id, by=by, at=at)
        elif action == "gesture":
            description, amount, judgment = gesture
            g = sv.give_gesture(
                d.session,
                property_id=i["property_id"],
                by_party=d.party_id,
                authority_code=FIELD_AUTHORITY,
                description=description,
                amount=amount,
                judgment=judgment,
                for_party=i.get("party_id"),
                issue_id=issue_id,
                at=at,
            )
            sv.leave_something_behind(d.session, rc["id"], g)
        elif action == "confirm":
            sv.confirm_satisfaction(d.session, rc["id"], words, at=at)
            return go(back, "recovery_complete")
    return go(back, "recovery_step")
