"""The team copilot in the console (decision 0057). First answer: the brief before an
interaction, on the household screen (register A07)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.ai import brief as briefing
from upp.ai import service as ai
from upp.web.core import form_of, page
from upp.web.team import _agreement_or_404, _base, team_door
from upp.web.team_comms import _as
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team")


@router.post("/residents/{agreement_id}/brief")
async def brief(request: Request, agreement_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        prop = _prop_or_404(d, a["property_id"])
        facts, names = briefing.gather(d, prop, agreement_id, _today_at(prop))
        _as(d)
        try:
            got = ai.insight(
                d.session,
                briefing.FEATURE,
                prop["id"],
                briefing.ASK,
                facts,
                names=names,
                subject=("household", agreement_id),
                canon_section="D04 §03 (consulted before every interaction); D24 §11",
            )
        except ai.AIOff as e:
            raise HTTPException(409, str(e)) from e
        except ai.AIRefused as e:
            raise HTTPException(400, str(e)) from e
        return page(
            request,
            "team/brief.html",
            d,
            **_base(d, "residents"),
            a=a,
            got=got,
            tz=prop["time_zone"],
        )
