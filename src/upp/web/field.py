"""Field mode (decision 0021): the phone-first screens for the team on site. The same
records, clocks and history as the console, laid out for one hand: the holder's own day,
clocks first, and each service request worked through on site, one tap per step."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text

from upp.service import field as fs
from upp.service.service import next_standard_of_the_day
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
        return page(
            request,
            "field/request.html",
            d,
            **ctx,
            i=i,
            v=v,
            tz=tz,
            now=now,
            open_=i["status"] in ("open", "responded"),
            tab="today",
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
    return go("/field", "resolved")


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
