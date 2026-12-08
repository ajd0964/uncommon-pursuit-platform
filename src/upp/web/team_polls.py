"""Polls in the team console (decision 0045): draft one question, send it to a group, watch
the answers arrive, close it; and answer the polls the team itself is asked."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request

from upp.comms.broadcast import streets
from upp.comms.providers import Sender
from upp.fairhousing import service as fh
from upp.survey import poll as pl
from upp.survey import service as sv
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import sender
from upp.web.team_detail import _prop_or_404, _today_at
from upp.web.team_surveys import base_url

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "poll_saved": ("ok", "Draft saved. Nothing has been sent."),
        "poll_sent": ("ok", "Sent. Answers appear here as they arrive."),
        "poll_closed": ("ok", "Closed. Its answers stay on the record."),
        "poll_discarded": ("ok", "Draft discarded."),
        "poll_answered": ("ok", "Thank you. Your answer is counted."),
    }
)

HOME = "/team/polls"


def _list(request: Request, d, problem: str | None = None, given=None, code: int = 200):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    items = pl.polls(d.session, [prop["id"]], today)
    response = page(
        request,
        "team/polls.html",
        d,
        **_base(d, "polls"),
        today=today,
        items=items,
        open_n=sum(1 for p in items if p["state"] == "open"),
        asked_of_me=pl.mine(d.session, d.party_id, today),
        asks=pl.ASKS,
        state_words=pl.STATE_WORDS,
        problem=problem,
        given=given or {},
    )
    response.status_code = code
    return response


@router.get("/polls")
def polls_page(request: Request):
    with team_door(request) as d:
        return _list(request, d)


@router.post("/polls/new")
async def new(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            fh.guard(d.session.connection(), prop["id"], "poll", form.get("question"),
                     form.get("choices"))  # fmt: skip
        except fh.WordingHeld as why:
            return _list(request, d, problem=str(why), given=form, code=422)
        try:
            with d.session.begin_nested():
                pid = pl.save_draft(
                    d.session.connection(),
                    prop["id"],
                    question=form.get("question", ""),
                    ask=form.get("ask", ""),
                    choices=form.get("choices", ""),
                    audience_kind=form.get("for", "resident"),
                )
        except sv.SurveyRefused as why:
            return _list(request, d, problem=str(why), given=form, code=422)
    return go(f"{HOME}/{pid}")


@router.post("/polls/answer/{invitation_id}")
async def answer(request: Request, invitation_id: uuid.UUID):
    """A team member answering a poll the team was asked."""
    with team_door(request) as d:
        form = await form_of(request, d)
        inv = sv.my_invitation(d.session, invitation_id, d.party_id)
        if inv is None:
            raise HTTPException(404, "No such poll for you.")
        q = pl.question_of(d.session.connection(), inv["survey_id"])
        try:
            sv.submit_mine(d.session, invitation_id, sv.answers_from_form(form, [q]))
        except sv.SurveyRefused as why:
            return _list(request, d, problem=str(why), code=422)
        # From Today the answer stays on Today; anyone may answer, not everyone sees results.
        back = form.get("back") or ""
        if not back.startswith("/team"):
            back = f"{HOME}/{inv['survey_id']}" if d.can("insight.polls") else "/team"
    return go(back, "poll_answered")


# One poll ------------------------------------------------------------------------------------


def _mine(d, poll_id: uuid.UUID) -> dict:
    prop = _prop_or_404(d)
    p = pl.poll(d.session.connection(), poll_id)
    if p is None or p["property_id"] != prop["id"]:
        raise HTTPException(404, "No such poll at this community.")
    return p


def _detail(
    request: Request, d, poll_id: uuid.UUID, problem=None, given=None, code=200, everyone=False
):
    p = _mine(d, poll_id)
    prop = _prop_or_404(d)
    today = _today_at(prop)
    conn = d.session.connection()
    st = pl.state(p, today)
    q = pl.question_of(conn, poll_id)
    preview = None
    if st == "draft" and q:
        preview = pl.text_body(
            prop["name"], q["prompt"], q["kind"], q["choices"] or [], "https://…/s/…"
        )
    response = page(
        request,
        "team/poll.html",
        d,
        **_base(d, "polls"),
        p=p,
        ques=q,
        st=st,
        state_words=pl.STATE_WORDS,
        today=today,
        tally=pl.tally(d.session, poll_id) if st != "draft" else None,
        reach=pl.reach(d.session, poll_id) if st != "draft" else None,
        answers=pl.answers(d.session, poll_id, limit=1000 if everyone else 25)
        if st != "draft"
        else [],
        streets=streets(d.session, prop["id"]),
        channels=pl.CHANNELS,
        asks=pl.ASKS,
        via_words=pl.VIA_WORDS,
        preview=preview,
        default_close=today + timedelta(days=pl.DEFAULT_OPEN_DAYS),
        last_close=today + timedelta(days=pl.LONGEST_OPEN_DAYS),
        min_shown=pl.MIN_SHOWN,
        live=type(sender(request)) is not Sender,
        problem=problem,
        given=given or {},
    )
    response.status_code = code
    return response


@router.get("/polls/{poll_id}")
def detail(request: Request, poll_id: uuid.UUID, all: str = ""):
    with team_door(request) as d:
        return _detail(request, d, poll_id, everyone=all == "1")


@router.post("/polls/{poll_id}/save")
async def save(request: Request, poll_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        p = _mine(d, poll_id)
        try:
            fh.guard(d.session.connection(), p["property_id"], "poll", form.get("question"),
                     form.get("choices"))  # fmt: skip
        except fh.WordingHeld as why:
            return _detail(request, d, poll_id, problem=str(why), given=form, code=422)
        try:
            with d.session.begin_nested():
                pid = pl.save_draft(
                    d.session.connection(),
                    p["property_id"],
                    question=form.get("question", ""),
                    ask=form.get("ask", ""),
                    choices=form.get("choices", ""),
                    audience_kind=form.get("for", p["audience"]),
                    poll_id=poll_id,
                )
        except sv.SurveyRefused as why:
            return _detail(request, d, poll_id, problem=str(why), given=form, code=422)
    return go(f"{HOME}/{pid}", "poll_saved")


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


@router.post("/polls/{poll_id}/send")
async def send_it(request: Request, poll_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        p = _mine(d, poll_id)
        prop = _prop_or_404(d)
        try:
            with d.session.begin_nested():
                pl.send_poll(
                    d.session,
                    sender(request),
                    poll_id=poll_id,
                    property_id=p["property_id"],
                    community=prop["name"],
                    audience_key=form.get("to", "all"),
                    sites=form.get("sites", ""),
                    channel=form.get("channel", "sms"),
                    closes_on=_date(form.get("closes_on")),
                    show_results=form.get("show_results") == "yes",
                    today=_today_at(prop),
                    base_url=base_url(request),
                )
        except sv.SurveyRefused as why:
            return _detail(request, d, poll_id, problem=str(why), given=form, code=422)
    return go(f"{HOME}/{poll_id}", "poll_sent")


@router.post("/polls/{poll_id}/retire")
async def close(request: Request, poll_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _mine(d, poll_id)
        try:
            with d.session.begin_nested():
                pl.close(d.session.connection(), poll_id)
        except sv.SurveyRefused as why:
            return _detail(request, d, poll_id, problem=str(why), code=422)
    return go(f"{HOME}/{poll_id}", "poll_closed")


@router.post("/polls/{poll_id}/withdraw")
async def discard(request: Request, poll_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _mine(d, poll_id)
        try:
            with d.session.begin_nested():
                pl.discard(d.session.connection(), poll_id)
        except sv.SurveyRefused as why:
            return _detail(request, d, poll_id, problem=str(why), code=422)
    return go(HOME, "poll_discarded")
