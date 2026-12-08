"""The Daily Digest in the resident's portal (decision 0047): how often, which kinds of
news and by which channel (D04 §05A Opt-Out Discipline), and the recent editions."""

from __future__ import annotations

from fastapi import APIRouter, Request

from upp.digest import service as dg
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, resident_door

router = APIRouter()

FLASHES.update({"digest_saved": ("ok", "Saved. The Digest will follow your choices.")})


def _render(request: Request, d, problem: str | None = None, code: int = 200):
    ctx = _ctx(d, "account")
    home = ctx["home"]
    conn = d.session.connection()
    response = page(
        request,
        "resident/digest.html",
        d,
        **ctx,
        pref=dg.my_preference(conn, d.party_id, home["property_id"]) if home else None,
        editions=dg.archive(conn, home["property_id"]) if home else [],
        categories=dg.CATEGORIES,
        category_words=dg.CATEGORY_WORDS,
        frequencies=dg.FREQUENCIES,
        channels=dg.CHANNELS,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/digest")
def digest(request: Request):
    with resident_door(request) as d:
        return _render(request, d)


@router.post("/digest")
async def save(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = _ctx(d, "account")["home"]
        if home is None:
            return go("/")
        try:
            dg.set_preference(
                d.session.connection(), d.party_id, home["property_id"],
                frequency=form.get("frequency", ""), channel=form.get("channel", ""),
                keep=(await request.form()).getlist("keep"),
            )  # fmt: skip
        except dg.DigestRefused as why:
            return _render(request, d, str(why), 422)
    return go("/digest", "digest_saved")
