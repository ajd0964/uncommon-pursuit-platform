"""The Reviews tab on every property record (decision 0036): resident and online reviews
with the property's replies, the headline rating on each public site over time, and the
forms to reply, bring in an online review and record a site's rating. Residents write
their reviews in the portal (resident_reviews)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Request

from upp.reputation import service as rep
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "review_replied": ("ok", "Reply recorded beside the review."),
        "review_added": ("ok", "Online review brought onto the record."),
        "rating_recorded": ("ok", "Site rating recorded."),
    }
)

BACK = "/team/community/reviews"


def _render(request: Request, d, show: str = "all", problem: str | None = None, code=200):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    conn = d.session.connection()
    response = page(
        request,
        "team/reviews.html",
        d,
        **_base(d, "community"),
        s=rep.summary(conn, prop["id"], today),
        items=rep.reviews(conn, prop["id"], show),
        sites=rep.platform_ratings(conn, prop["id"], today),
        show=show if show in dict(rep.SHOWS) else "all",
        shows=rep.SHOWS,
        source_words=rep.SOURCE_WORDS,
        platforms=rep.PLATFORMS,
        min_reviews=rep.MIN_REVIEWS,
        fresh_days=rep.FRESH_DAYS,
        low=rep.LOW,
        today=today,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/community/reviews")
def reviews_page(request: Request, show: str = "all"):
    with team_door(request) as d:
        return _render(request, d, show)


def _day(raw: str | None) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        raise rep.ReviewRefused("Please give the date.") from None


@router.post("/community/reviews/{review_id}/reply")
async def reply(request: Request, review_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            rep.reply(d.session.connection(), prop["id"], review_id, form.get("response", ""))
        except rep.ReviewRefused as why:
            return _render(request, d, problem=f"The reply was not recorded. {why}", code=422)
    return go(f"{BACK}#r-{review_id}", "review_replied")


@router.post("/community/reviews/online")
async def add_online(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            rep.add_online_review(
                d.session.connection(),
                prop["id"],
                source=form.get("source", ""),
                rating=form.get("rating"),
                reviewed_on=_day(form.get("reviewed_on")),
                today=_today_at(prop),
                reviewer=form.get("reviewer"),
                title=form.get("title"),
                body=form.get("body"),
                link=form.get("link"),
            )
        except rep.ReviewRefused as why:
            return _render(request, d, problem=f"The review was not added. {why}", code=422)
    return go(BACK, "review_added")


@router.post("/community/reviews/ratings")
async def add_rating(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            rep.record_rating(
                d.session.connection(),
                prop["id"],
                platform=form.get("platform", ""),
                rating=(form.get("rating") or "").strip(),
                review_count=(form.get("review_count") or "").replace(",", "").strip(),
                observed_on=_day(form.get("observed_on")),
                today=_today_at(prop),
                source_note=form.get("source_note"),
            )
        except rep.ReviewRefused as why:
            return _render(request, d, problem=f"The rating was not recorded. {why}", code=422)
    return go(BACK, "rating_recorded")
