"""The Daily Resident Digest in the console (decision 0047): write tomorrow's Digest with
the day's facts beside the editor, publish and send it, and see the last 30 days, with any
day it did not go out."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from upp.digest import service as dg
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import _as, sender
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "digest_entry": ("ok", "Entry added."),
        "digest_removed": ("ok", "Entry removed."),
        "digest_sent": ("ok", "The Digest went out."),
    }
)


def _day(raw: str | None, today: date) -> date:
    try:
        return date.fromisoformat(raw) if raw else today + timedelta(days=1)
    except ValueError:
        return today + timedelta(days=1)


def _render(request, d, day_raw=None, problem=None, code=200, draft=""):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    day = _day(day_raw, today)
    conn = d.session.connection()
    e = dg.edition(conn, prop["id"], day)
    hist = dg.history(conn, prop["id"], today + timedelta(days=1))
    last = next((h for h in hist if h["sent"]), None)
    response = page(
        request,
        "team/digest.html",
        d,
        **_base(d, "digest"),
        day=day,
        today=today,
        tomorrow=today + timedelta(days=1),
        pick=[today + timedelta(days=n) for n in (1, 2, 3)],
        e=e,
        entries=dg.items(conn, e["id"]) if e else [],
        facts=dg.facts(conn, prop["id"], day),
        hist=hist,
        missed=sum(1 for h in hist if h["missed"]),
        last=last,
        subs=dg.subscribers(conn, prop["id"]),
        categories=dg.CATEGORIES,
        category_words=dg.CATEGORY_WORDS,
        tz=prop["time_zone"],
        problem=problem,
        draft=draft,
    )
    response.status_code = code
    return response


@router.get("/digest")
def digest(request: Request, day: str | None = None):
    with team_door(request) as d:
        return _render(request, d, day)


@router.post("/digest/{day}/entries")
async def add_entry(request: Request, day: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        today = _today_at(prop)
        _as(d)
        try:
            dg.add_item(
                d.session.connection(), prop["id"], _day(day, today),
                category=form.get("category", ""), body=form.get("body", ""), today=today,
            )  # fmt: skip
        except dg.DigestRefused as why:
            return _render(request, d, day, f"Nothing was added. {why}", 422,
                           form.get("body", ""))  # fmt: skip
    return go(f"/team/digest?day={day}", "digest_entry")


@router.post("/digest/{day}/entries/{item_id}/remove")
async def remove_entry(request: Request, day: str, item_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            dg.remove_item(d.session.connection(), prop["id"], item_id)
        except dg.DigestRefused as why:
            return _render(request, d, day, f"Nothing was removed. {why}", 422)
    return go(f"/team/digest?day={day}", "digest_removed")


@router.post("/digest/{day}/send")
async def send_digest(request: Request, day: str):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            dg.publish_and_send(
                d.session, sender(request), prop["id"], _day(day, _today_at(prop)),
                datetime.now(ZoneInfo(prop["time_zone"])),
            )  # fmt: skip
        except dg.DigestRefused as why:
            return _render(request, d, day, f"The Digest did not go out. {why}", 422)
    return go(f"/team/digest?day={day}", "digest_sent")
