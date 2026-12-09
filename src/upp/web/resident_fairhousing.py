"""Fair housing in the portal and in public (decision 0053).

A resident asks for a reasonable accommodation, a modification or an assistance animal in
their own words, sees each request's response date and outcome, and never meets a form
that asks about a disability. The public page states the policy and every way to ask.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from upp.fairhousing import service as fh
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, resident_door

router = APIRouter()

FLASHES.update(
    {
        "fh_asked": (
            "ok",
            "Thank you. Your request reached the community's leadership. You will hear back "
            "by the date shown.",
        )
    }
)

ASK_WORDS = (
    ("accommodation", "A change in a rule, policy or the way we do something"),
    ("modification", "A change to my home or a shared space"),
    ("animal", "An assistance animal"),
)


def _render(request: Request, d, problem: str | None = None, code: int = 200, form=None):
    ctx = _ctx(d, "account")
    response = page(
        request,
        "resident/accommodation.html",
        d,
        **ctx,
        mine=fh.my_requests(d.session.connection(), d.party_id),
        asks=ASK_WORDS,
        status_words=fh.STATUS_WORDS,
        problem=problem,
        form=form or {},
    )
    response.status_code = code
    return response


@router.get("/accommodation")
def accommodation(request: Request):
    with resident_door(request) as d:
        return _render(request, d)


@router.post("/accommodation")
async def accommodation_ask(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = _ctx(d, "account")["home"]
        if home is None:
            return go("/")
        try:
            fh.resident_request(d.session.connection(), d.party_id, home,
                                kind=form.get("kind", ""), asked=form.get("asked", ""))  # fmt: skip
        except fh.FairHousingRefused as why:
            return _render(request, d, str(why), 422, form)
    return go("/accommodation", "fh_asked")


@router.get("/fair-housing")
def fair_housing_policy(request: Request):
    """The policy, open to anyone, signed in or not."""
    return page(request, "fair_housing_policy.html")
