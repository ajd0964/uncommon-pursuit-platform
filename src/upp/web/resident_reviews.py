"""A resident's review of their community, in the portal (decision 0036). They see their
own review and the community's reply; never another household's."""

from __future__ import annotations

from fastapi import APIRouter, Request

from upp.reputation import service as rep
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, resident_door
from upp.web.team import _today

router = APIRouter()

FLASHES.update({"review_thanks": ("ok", "Thank you. Your review reached the community team.")})


def _render(request: Request, d, problem: str | None = None, code: int = 200):
    ctx = _ctx(d, "account")
    response = page(
        request,
        "resident/review.html",
        d,
        **ctx,
        mine=rep.last_resident_review(d.session.connection(), d.party_id),
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/review")
def review_page(request: Request):
    with resident_door(request) as d:
        return _render(request, d)


@router.post("/review")
async def review_submit(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = _ctx(d, "account")["home"]
        if home is None:
            return go("/")
        try:
            rep.resident_review(
                d.session.connection(),
                property_id=home["property_id"],
                agreement_id=home["agreement_id"],
                party_id=d.party_id,
                rating=form.get("rating"),
                title=form.get("title"),
                body=form.get("body"),
                today=_today(home["time_zone"]),
            )
        except rep.ReviewRefused as why:
            return _render(request, d, problem=str(why), code=422)
    return go("/review", "review_thanks")
