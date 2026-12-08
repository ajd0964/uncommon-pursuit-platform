"""Surveys in the team console (decision 0039): the survey set and its builder, sending what
is owed, the follow-ups the answers open, and each response as it came in."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.config import get_secret
from upp.fairhousing import service as fh
from upp.survey import service as sv
from upp.survey import standard as std
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import sender
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "surveys_adopted": ("ok", "The standard survey set is live."),
        "survey_saved": ("ok", "Saved."),
        "survey_published": ("ok", "Published. It goes out when it is owed."),
        "survey_retired": ("ok", "Retired. Its answers stay on the record."),
        "survey_discarded": ("ok", "Draft discarded."),
        "follow_up_closed": ("ok", "Follow-up closed and kept on the record."),
    }
)

HOME = "/team/surveys"


def base_url(request: Request) -> str:
    return get_secret("PUBLIC_URL") or str(request.base_url)


def _overview(request: Request, d, problem: str | None = None, run=None, code: int = 200):
    ctx = _base(d, "surveys")
    prop = _prop_or_404(d)
    today = _today_at(prop)
    conn = d.session.connection()
    response = page(
        request,
        "team/surveys.html",
        d,
        **ctx,
        today=today,
        s=sv.summary(d.session, [prop["id"]], today),
        items=sv.surveys(conn, prop["id"]),
        follow=sv.follow_ups(d.session, [prop["id"]]),
        recent=sv.responses(d.session, [prop["id"]], limit=12),
        kinds=std.KIND_WORDS,
        reason_words=sv.REASON_WORDS,
        follow_words=sv.FOLLOW_UP_WORDS,
        outcomes=sv.OUTCOMES,
        min_nps=sv.MIN_NPS,
        min_ratings=sv.MIN_RATINGS,
        rules=std,
        problem=problem,
        run=run,
    )
    response.status_code = code
    return response


@router.get("/surveys")
def surveys_page(request: Request):
    with team_door(request) as d:
        return _overview(request, d)


@router.post("/surveys/standard")
async def adopt(request: Request):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        sv.adopt_standard(d.session.connection(), prop["id"], prop["name"])
    return go(HOME, "surveys_adopted")


@router.post("/surveys/run")
async def run(request: Request):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        result = sv.run_due(
            d.session,
            sender(request),
            property_id=prop["id"],
            community=prop["name"],
            time_zone=prop["time_zone"],
            base_url=base_url(request),
        )
        return _overview(request, d, run=result)


@router.post("/surveys/new")
async def new(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            sid = sv.new_survey(d.session.connection(), prop["id"], form.get("name", ""))
        except sv.SurveyRefused as why:
            return _overview(request, d, problem=str(why), code=422)
    return go(f"{HOME}/{sid}")


# The builder ---------------------------------------------------------------------------------


def _mine(d, survey_id: uuid.UUID) -> dict:
    prop = _prop_or_404(d)
    s = sv.survey(d.session.connection(), survey_id)
    if s is None or s["property_id"] != prop["id"]:
        raise HTTPException(404, "No such survey at this community.")
    return s


def _builder(request: Request, d, survey_id: uuid.UUID, problem=None, code=200, run=None):
    s = _mine(d, survey_id)
    conn = d.session.connection()
    response = page(
        request,
        "team/survey.html",
        d,
        **_base(d, "surveys"),
        sv_=s,
        qs=sv.questions(conn, survey_id),
        kinds=std.KIND_WORDS,
        qkinds=std.QUESTION_KINDS,
        qwords=std.QUESTION_WORDS,
        standards=std.STANDARDS,
        standard_words=std.STANDARD_WORDS,
        signatures=std.SIGNATURES,
        signature_words=std.SIGNATURE_WORDS,
        trace=std.STANDARD_BY_KIND.get(s["kind"]),
        rules=std,
        draft_revision=next(
            (
                x["draft_revision"]
                for x in sv.surveys(conn, s["property_id"])
                if x["id"] == survey_id
            ),
            None,
        ),
        revises=sv.survey(conn, s["revises"]) if s["revises"] else None,
        problem=problem,
        run=run,
    )
    response.status_code = code
    return response


@router.get("/surveys/{survey_id}")
def builder(request: Request, survey_id: uuid.UUID):
    with team_door(request) as d:
        if (_mine(d, survey_id))["kind"] == "poll":
            return go(f"/team/polls/{survey_id}")
        return _builder(request, d, survey_id)


async def _act(
    request: Request,
    survey_id: uuid.UUID,
    act,
    done: str | None = "survey_saved",
    to: str | None = None,
):
    with team_door(request) as d:
        form = await form_of(request, d)
        s = _mine(d, survey_id)
        try:  # read and logged before the save, so a held question stays on the record
            fh.guard(
                d.session.connection(),
                s["property_id"],
                "survey",
                *(form.get(k) for k in ("name", "intro", "prompt", "hint", "choices")),
            )
        except fh.WordingHeld as why:
            return _builder(request, d, survey_id, problem=str(why), code=422)
        try:
            with d.session.begin_nested():
                out = act(d, form)
        except sv.SurveyRefused as why:
            return _builder(request, d, survey_id, problem=str(why), code=422)
    return go(to(out) if callable(to) else (to or f"{HOME}/{survey_id}"), done)


@router.post("/surveys/{survey_id}/words")
async def words(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.save_words(
            d.session.connection(), survey_id, f.get("name", ""), f.get("intro")
        ),
    )


@router.post("/surveys/{survey_id}/questions")
async def add(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.add_question(
            d.session.connection(),
            survey_id,
            kind=f.get("kind", ""),
            prompt=f.get("prompt", ""),
            hint=f.get("hint"),
            choices=f.get("choices"),
            required=f.get("required") == "yes",
            standard=f.get("standard"),
            signature=f.get("signature"),
        ),
    )


@router.post("/surveys/{survey_id}/questions/{question_id}/{step}")
async def arrange(request: Request, survey_id: uuid.UUID, question_id: uuid.UUID, step: str):
    if step not in ("up", "down", "remove"):
        raise HTTPException(404)

    def act(d, f):
        conn = d.session.connection()
        if step == "remove":
            sv.remove_question(conn, survey_id, question_id)
        else:
            sv.move_question(conn, survey_id, question_id, 1 if step == "down" else -1)

    return await _act(request, survey_id, act, None)


@router.post("/surveys/{survey_id}/publish")
async def publish(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.publish(d.session.connection(), survey_id),
        "survey_published",
    )


@router.post("/surveys/{survey_id}/revise")
async def revise(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.revise(d.session.connection(), survey_id),
        None,
        lambda new: f"{HOME}/{new}",
    )


@router.post("/surveys/{survey_id}/retire")
async def retire(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.retire(d.session.connection(), survey_id),
        "survey_retired",
        HOME,
    )


@router.post("/surveys/{survey_id}/discard")
async def discard(request: Request, survey_id: uuid.UUID):
    return await _act(
        request,
        survey_id,
        lambda d, f: sv.discard(d.session.connection(), survey_id),
        "survey_discarded",
        HOME,
    )


@router.post("/surveys/{survey_id}/send")
async def send_now(request: Request, survey_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _mine(d, survey_id)
        prop = _prop_or_404(d)
        try:
            with d.session.begin_nested():
                result = sv.send_custom(
                    d.session,
                    sender(request),
                    survey_id=survey_id,
                    community=prop["name"],
                    base_url=base_url(request),
                    today=_today_at(prop),
                )
        except sv.SurveyRefused as why:
            return _builder(request, d, survey_id, problem=str(why), code=422)
        return _builder(request, d, survey_id, run=result)


# Follow-ups and responses --------------------------------------------------------------------


@router.post("/surveys/follow-ups/{follow_up_id}/close")
async def close(request: Request, follow_up_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        back = form.get("back") or HOME
        if not back.startswith("/team/"):
            back = HOME
        try:
            with d.session.begin_nested():
                sv.close_follow_up(
                    d.session.connection(),
                    follow_up_id,
                    form.get("outcome", ""),
                    form.get("note"),
                )
        except sv.SurveyRefused as why:
            return _overview(request, d, problem=f"The follow-up was not closed. {why}", code=422)
    return go(back, "follow_up_closed")


@router.get("/survey-responses/{response_id}")
def response_page(request: Request, response_id: uuid.UUID):
    with team_door(request) as d:
        r = sv.response_detail(d.session, response_id)
        if r is None:
            raise HTTPException(404, "No such response at this community.")
        return page(
            request,
            "team/survey_response.html",
            d,
            **_base(d, "surveys"),
            r=r,
            reason_words=sv.REASON_WORDS,
            standard_words=std.STANDARD_WORDS,
            signature_words=std.SIGNATURE_WORDS,
            follow_words=sv.FOLLOW_UP_WORDS,
            outcome_words=sv.OUTCOME_WORDS,
            outcomes=sv.OUTCOMES,
        )
