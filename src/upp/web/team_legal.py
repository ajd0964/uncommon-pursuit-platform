"""Eviction status in the console (decision 0025): open a matter when the notice is served,
record each step as it happens, close it with its outcome. Team only."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Request

from upp.agreement.legal import LegalRefused, close_matter, open_matter, record_step
from upp.web.core import form_of, go
from upp.web.team import _agreement_or_404, _today, properties, team_door

router = APIRouter(prefix="/team/residents")


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _local_today(d, a: dict) -> date:
    prop = next(p for p in properties(d) if p["id"] == a["property_id"])
    return _today(prop["time_zone"])


@router.post("/{agreement_id}/legal/{action}")
async def legal_action(request: Request, agreement_id: uuid.UUID, action: str):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        today = _local_today(d, a)
        on = _day(form.get("on_date"))
        try:
            with d.session.begin_nested():
                if action == "open":
                    if on is None:
                        raise LegalRefused("legal_incomplete")
                    open_matter(
                        d.session,
                        agreement_id,
                        reason=form.get("reason", ""),
                        served_on=on,
                        note=form.get("note"),
                        today=today,
                    )
                    done = "legal_opened"
                elif action == "step":
                    if on is None:
                        raise LegalRefused("legal_incomplete")
                    record_step(
                        d.session,
                        agreement_id,
                        stage=form.get("stage", ""),
                        on_date=on,
                        note=form.get("note"),
                        case_number=form.get("case_number"),
                        court=form.get("court"),
                        today=today,
                    )
                    done = "legal_step"
                elif action == "close":
                    close_matter(d.session, agreement_id, outcome=form.get("outcome", ""))
                    done = "legal_closed"
                else:
                    return go(back)
        except LegalRefused as refused:
            return go(back, str(refused))
    return go(back, done)
