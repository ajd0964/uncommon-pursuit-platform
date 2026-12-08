"""The survey as the person answers it (decision 0039): from the link in their email or
text, with no sign-in, or in their portal. Either way the answers are recorded once."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, HTTPException, Request

from upp.survey import poll as pl
from upp.survey import service as sv
from upp.web.core import form_of, go, page, transaction
from upp.web.resident import _ctx, resident_door
from upp.web.team import _today

router = APIRouter()


def _token_ok(token: str) -> bool:
    return 16 <= len(token) <= 64 and all(c.isalnum() or c in "-_" for c in token)


@router.get("/s/{token}")
def link_page(request: Request, token: str, done: str = ""):
    with transaction(request.app.state.engine, "upp_app") as s:
        survey = sv.open_link(s, token) if _token_ok(token) else None
        tally = None
        if survey and survey.get("kind") == "poll" and (done == "thanks" or survey["answered"]):
            tally = pl.shown_to_respondents(pl.tally_by_link(s, token))
    response = page(
        request,
        "survey/link.html",
        sv=survey,
        action=f"/s/{token}",
        thanks=done == "thanks",
        tally=tally,
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex"
    if survey is None:
        response.status_code = 404
    return response


@router.post("/s/{token}")
async def link_submit(request: Request, token: str):
    form = await form_of(request)
    if not _token_ok(token):
        raise HTTPException(404)
    with transaction(request.app.state.engine, "upp_app") as s:
        survey = sv.open_link(s, token)
        if survey is None:
            raise HTTPException(404)
        try:
            sv.submit_link(s, token, sv.answers_from_form(form, survey["questions"]))
        except sv.SurveyRefused as why:
            response = page(
                request,
                "survey/link.html",
                sv=survey,
                action=f"/s/{token}",
                problem=str(why),
                given=form,
            )
            response.status_code = 422
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
    return go(f"/s/{token}", "thanks")


def _questions(d, invitation: dict) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT id, kind, prompt, hint, choices, required FROM survey.question "
            "WHERE survey_id = :s ORDER BY position",
            s=invitation["survey_id"],
        )
    ]


def _render(request, d, invitation_id: uuid.UUID, problem=None, given=None, code=200):
    inv = sv.my_invitation(d.session, invitation_id, d.party_id)
    if inv is None:
        raise HTTPException(404, "No such survey on your account.")
    ctx = _ctx(d, "home")
    today = _today(ctx["tz"]) if ctx["tz"] else date.today()
    response = page(
        request,
        "resident/survey.html",
        d,
        **ctx,
        inv=inv,
        qs=_questions(d, inv),
        expired=inv["expires_on"] < today
        or (inv["kind"] == "poll" and inv["survey_status"] == "retired"),
        tally=pl.shown_to_respondents(pl.tally(d.session, inv["survey_id"]))
        if inv["kind"] == "poll" and inv["answered"]
        else None,
        problem=problem,
        given=given,
    )
    response.status_code = code
    return response


@router.get("/surveys/{invitation_id}")
def mine(request: Request, invitation_id: uuid.UUID):
    with resident_door(request) as d:
        return _render(request, d, invitation_id)


@router.post("/surveys/{invitation_id}")
async def mine_submit(request: Request, invitation_id: uuid.UUID):
    with resident_door(request) as d:
        form = await form_of(request, d)
        inv = sv.my_invitation(d.session, invitation_id, d.party_id)
        if inv is None:
            raise HTTPException(404, "No such survey on your account.")
        try:
            sv.submit_mine(d.session, invitation_id, sv.answers_from_form(form, _questions(d, inv)))
        except sv.SurveyRefused as why:
            return _render(request, d, invitation_id, problem=str(why), given=form, code=422)
    return go(f"/surveys/{invitation_id}")
