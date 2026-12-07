"""Field mode (decision 0021): the phone-first screens for the team on site. The same
records, clocks and history as the console, laid out for one hand: the holder's own day,
clocks first, and each service request worked through on site, one tap per step."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.service import field as fs
from upp.service.service import next_standard_of_the_day
from upp.web.core import form_of, go, page
from upp.web.team import REQUEST_SQL, SERVICE_SQL, _base, clock_state, team_door

router = APIRouter(prefix="/field")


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
        fs.arrive(d.session, issue_id, by_party=d.party_id)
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
        fs.note(d.session, issue_id, kind, words, by_party=d.party_id)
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
            fs.add_photo(
                d.session,
                issue_id,
                stage=stage,
                content=content,
                media_type=(upload.content_type or "").lower(),
                by_party=d.party_id,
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
            fs.resolve_on_site(
                d.session, issue_id, words=form.get("words") or "", by_party=d.party_id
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
