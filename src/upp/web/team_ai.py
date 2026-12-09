"""AI in the console (decision 0054): the drafts waiting for a person, the AI ledger, and
the kill switches over the AI Strategy Register.

Every draft an AI feature writes lands here first. The team member approves it as written,
edits it, or discards it, and the record keeps the draft, the decision and who made it.
Escalated matters never get a draft; they show here as gone to a person."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.ai import service as ai
from upp.ai.register import BY_CODE, LEVEL_WORDS, REGISTER
from upp.close.assist import close_path
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import _as
from upp.web.team_detail import _prop_or_404

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "ai_approved": ("ok", "Draft approved. It is ready to send in your name."),
        "ai_edited": ("ok", "Your edit is recorded with the draft."),
        "ai_discarded": ("ok", "Draft discarded. The record keeps it."),
        "ai_switched": ("ok", "Switch recorded."),
        "ai_stopped": ("ok", "All AI is stopped. Nothing runs until the stop is lifted."),
        "ai_resumed": ("ok", "The stop is lifted. Each feature runs only where it is on."),
    }
)


def _uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as e:
        raise HTTPException(404, "No such draft.") from e


@router.get("/ai")
def drafts(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        props = d.team_properties
        waiting = ai.queue(d.session, props)
        # A close draft is decided inside the close, beside its task (decision 0060).
        for w in waiting:
            w["decide_at"] = close_path(d.session.connection(), w["subject_kind"], w["subject_id"])
        return page(
            request,
            "team/ai.html",
            d,
            **_base(d, "ai"),
            waiting=waiting,
            log=ai.ledger(d.session, props, 40),
            figs=ai.figures(d.session, props),
            broken=ai.broken_link(d.session),
            tz=prop["time_zone"],
        )


@router.post("/ai/{action_id}/review")
async def review(request: Request, action_id: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        decision = form.get("decision", "")
        _as(d)
        try:
            ai.review(
                d.session, _uuid(action_id), decision, form.get("final_text"), form.get("note")
            )
        except ai.AIRefused as e:
            raise HTTPException(400, str(e)) from e
        return go(
            "/team/ai",
            {"approved": "ai_approved", "edited": "ai_edited"}.get(decision, "ai_discarded"),
        )


@router.get("/ai/controls")
def controls(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        return page(
            request,
            "team/ai_controls.html",
            d,
            **_base(d, "ai_controls"),
            register=REGISTER,
            level_words=LEVEL_WORDS,
            sw=ai.switches(d.session, prop["id"]),
            tz=prop["time_zone"],
            counts={lv: sum(1 for f in REGISTER if f.level == lv) for lv in LEVEL_WORDS},
        )


@router.post("/ai/controls/switch")
async def switch(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        form = await form_of(request, d)
        code = form.get("feature") or None
        if code is not None and code not in BY_CODE:
            raise HTTPException(400, "That AI feature is not in the register.")
        state = form.get("state")
        if state not in ("on", "off"):
            raise HTTPException(400, "On or off.")
        where = None if form.get("where") == "everywhere" else prop["id"]
        # Off is a manager's to pull at once; on is the Principal's to authorize (D16 §11).
        if (state == "on" or where is None) and not d.can("admin.ai", "A"):
            raise HTTPException(
                403, "Switching AI on, or for every property, is the Principal's to authorize."
            )
        _as(d)
        try:
            ai.set_switch(d.session, code, where, state, form.get("reason", ""))
        except ai.AIRefused as e:
            raise HTTPException(400, str(e)) from e
        if code is None:
            return go("/team/ai/controls", "ai_stopped" if state == "off" else "ai_resumed")
        return go("/team/ai/controls", "ai_switched")
