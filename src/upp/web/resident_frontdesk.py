"""Packages and guests in the resident's portal (decision 0041): what is waiting at the desk
and where, a request to bring it to the door, guests registered ahead with the code the desk
will ask for, and recent visits. A resident sees their own household only."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from upp.frontdesk import service as fd
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, resident_door
from upp.web.team import _today

router = APIRouter()

FLASHES.update(
    {
        "door_asked": ("ok", "Thank you. The team will bring it to your home."),
        "guest_added": ("ok", "Your guest is registered. Share the code with them."),
        "guest_withdrawn": ("ok", "That pass is withdrawn."),
    }
)


def _render(request: Request, d, problem: str | None = None, code: int = 200):
    ctx = _ctx(d, "packages")
    home = ctx["home"]
    conn = d.session.connection()
    mine = {"waiting": [], "recent": []}
    passes, visits, today = [], [], None
    if home:
        now = datetime.now(ZoneInfo(home["time_zone"]))
        today = now.date()
        mine = fd.my_packages(conn, home["agreement_id"], now)
        passes = fd.household_passes(conn, home["agreement_id"], today)
        visits = fd.household_visits(conn, home["agreement_id"])
    response = page(
        request,
        "resident/packages.html",
        d,
        **ctx,
        mine=mine,
        passes=passes,
        visits=visits,
        today=today,
        carrier_words=fd.CARRIER_WORDS,
        outcome_words=fd.OUTCOME_WORDS,
        kinds=fd.KINDS,
        kind_words=fd.KIND_WORDS,
        weekdays=fd.WEEKDAYS,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/packages")
def packages(request: Request):
    with resident_door(request) as d:
        return _render(request, d)


@router.post("/packages/{package_id}/door")
async def door_delivery(request: Request, package_id: uuid.UUID):
    with resident_door(request) as d:
        await form_of(request, d)
        try:
            fd.ask_delivery(d.session.connection(), package_id)
        except fd.DeskRefused as why:
            return _render(request, d, str(why), 422)
    return go("/packages", "door_asked")


@router.post("/guests")
async def add_guest(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = _ctx(d, "packages")["home"]
        if home is None:
            return go("/")
        try:
            try:
                starts = date.fromisoformat(form.get("starts_on") or "")
                ends = date.fromisoformat(form.get("ends_on") or form.get("starts_on") or "")
            except ValueError:
                raise fd.DeskRefused("Please give the dates.") from None
            fd.register_pass(
                d.session.connection(),
                home["property_id"],
                agreement_id=home["agreement_id"],
                guest_name=form.get("guest_name", ""),
                kind=form.get("kind", "guest"),
                starts_on=starts,
                ends_on=ends,
                weekdays=[
                    int(x) for x in (await request.form()).getlist("weekdays") if x.isdigit()
                ],
                vehicle=form.get("vehicle"),
                note=form.get("note"),
                today=_today(home["time_zone"]),
                by_party=d.party_id,
            )
        except fd.DeskRefused as why:
            return _render(request, d, str(why), 422)
    return go("/packages#guests", "guest_added")


@router.post("/guests/{pass_id}/withdraw")
async def withdraw_guest(request: Request, pass_id: uuid.UUID):
    with resident_door(request) as d:
        await form_of(request, d)
        try:
            fd.withdraw_pass(d.session.connection(), pass_id)
        except fd.DeskRefused as why:
            return _render(request, d, str(why), 422)
    return go("/packages#guests", "guest_withdrawn")
