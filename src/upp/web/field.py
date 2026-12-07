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
