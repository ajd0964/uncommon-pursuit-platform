"""The Front Desk screen (decision 0041): packages waiting and their clocks, guests
expected and on site, check-in by pass code or as a walk-up, and the shift log."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from upp.frontdesk import service as fd
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import _as, sender
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team")

BACK = "/team/front-desk"
TABS = (("packages", "Packages"), ("guests", "Guests"), ("log", "Shift Log"))

FLASHES.update(
    {
        "package_logged": ("ok", "Package logged and the household told."),
        "package_logged_quiet": ("ok", "Package logged. The household has not been told yet."),
        "package_untold": ("guidance", "Package logged, but no one on the lease could be reached."),
        "package_told": ("ok", "The household was told."),
        "package_followed": ("ok", "Follow-up sent."),
        "package_closed": ("ok", "Package marked as gone from the desk."),
        "pass_added": ("ok", "Guest pass registered."),
        "pass_withdrawn": ("ok", "Guest pass withdrawn."),
        "guest_in": ("ok", "Guest checked in and the household told."),
        "guest_out": ("ok", "Guest checked out."),
        "entry_added": ("ok", "Added to the shift log."),
    }
)


def _now(prop) -> datetime:
    return datetime.now(ZoneInfo(prop["time_zone"]))


def _render(request: Request, d, tab: str = "packages", problem: str | None = None, code=200):
    prop = _prop_or_404(d)
    now, today = _now(prop), _today_at(prop)
    conn = d.session.connection()
    tab = tab if tab in dict(TABS) else "packages"
    waiting = fd.waiting(conn, prop["id"], now)
    expected = fd.expected(conn, prop["id"], today)
    here = fd.on_site(conn, prop["id"])
    homes = fd.households(conn, prop["id"])
    ids = [r["agreement_id"] for r in waiting + expected + here]
    response = page(
        request,
        "team/frontdesk.html",
        d,
        **_base(d, "frontdesk"),
        tab=tab,
        tabs=TABS,
        f=fd.figures(conn, prop["id"], now),
        waiting=waiting,
        recent=fd.recent(conn, prop["id"], now),
        expected=expected,
        here=here,
        log=fd.entries(conn, prop["id"], now),
        homes=homes,
        reach=fd.reach(conn, ids),
        carriers=fd.CARRIERS,
        carrier_words=fd.CARRIER_WORDS,
        kinds=fd.KINDS,
        kind_words=fd.KIND_WORDS,
        outcomes=fd.OUTCOMES,
        outcome_words=fd.OUTCOME_WORDS,
        entry_kinds=fd.ENTRY_KINDS,
        entry_words=fd.ENTRY_WORDS,
        weekdays=fd.WEEKDAYS,
        tz=prop["time_zone"],
        now=now,
        today=today,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/front-desk")
def desk(request: Request, tab: str = "packages"):
    with team_door(request) as d:
        return _render(request, d, tab)


def _id(raw) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        raise fd.DeskRefused("That record was not found.") from None


def _day(raw) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        raise fd.DeskRefused("Please give the dates.") from None


@router.post("/front-desk/packages")
async def log_package(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        notify = form.get("notify", "yes") == "yes"
        try:
            package_id, told = fd.log_package(
                d.session,
                sender(request),
                prop["id"],
                agreement_id=form.get("agreement_id"),
                carrier=form.get("carrier", ""),
                held_at=form.get("held_at", ""),
                tracking=form.get("tracking"),
                description=form.get("description"),
                perishable=form.get("perishable") == "yes",
                now=_now(prop),
                notify=notify,
            )
        except fd.DeskRefused as why:
            return _render(request, d, problem=f"The package was not logged. {why}", code=422)
        from upp.notify import events

        events.package_arrived(d.session, sender(request), prop["id"], package_id)
    if not notify:
        return go(BACK, "package_logged_quiet")
    return go(BACK, "package_logged" if told and told.told else "package_untold")


async def _package_act(request: Request, package_id: uuid.UUID, act: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            if act == "notify":
                fd.notify_package(d.session, sender(request), prop["id"], package_id, _now(prop))
                done = "package_told"
            elif act == "follow-up":
                fd.follow_up(d.session, sender(request), prop["id"], package_id, _now(prop))
                done = "package_followed"
            else:
                fd.close_package(
                    d.session.connection(), prop["id"], package_id,
                    outcome=form.get("outcome", ""), handed_to=form.get("handed_to"),
                )  # fmt: skip
                done = "package_closed"
        except fd.DeskRefused as why:
            return _render(request, d, problem=f"Nothing was changed. {why}", code=422)
    return go(BACK, done)


@router.post("/front-desk/packages/{package_id}/notify")
async def notify(request: Request, package_id: uuid.UUID):
    return await _package_act(request, package_id, "notify")


@router.post("/front-desk/packages/{package_id}/follow-up")
async def follow_up(request: Request, package_id: uuid.UUID):
    return await _package_act(request, package_id, "follow-up")


@router.post("/front-desk/packages/{package_id}/close")
async def close(request: Request, package_id: uuid.UUID):
    return await _package_act(request, package_id, "close")


@router.post("/front-desk/passes")
async def add_pass(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fd.register_pass(
                d.session.connection(),
                prop["id"],
                agreement_id=form.get("agreement_id"),
                guest_name=form.get("guest_name", ""),
                kind=form.get("kind", ""),
                starts_on=_day(form.get("starts_on")),
                ends_on=_day(form.get("ends_on") or form.get("starts_on")),
                weekdays=[
                    int(x) for x in (await request.form()).getlist("weekdays") if x.isdigit()
                ],
                vehicle=form.get("vehicle"),
                note=form.get("note"),
                today=_today_at(prop),
            )
        except fd.DeskRefused as why:
            return _render(request, d, "guests", f"The pass was not registered. {why}", 422)
    return go(BACK + "?tab=guests", "pass_added")


@router.post("/front-desk/passes/{pass_id}/withdraw")
async def withdraw(request: Request, pass_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        _as(d)
        try:
            fd.withdraw_pass(d.session.connection(), pass_id)
        except fd.DeskRefused as why:
            return _render(request, d, "guests", f"Nothing was changed. {why}", 422)
    return go(BACK + "?tab=guests", "pass_withdrawn")


@router.post("/front-desk/check-in")
async def check_in(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fd.check_in(
                d.session,
                sender(request),
                prop["id"],
                now=_now(prop),
                today=_today_at(prop),
                code=(form.get("code") or "").strip() or None,
                agreement_id=form.get("agreement_id"),
                guest_name=form.get("guest_name"),
                kind=form.get("kind", "guest"),
            )
        except fd.DeskRefused as why:
            return _render(request, d, "guests", f"The guest was not checked in. {why}", 422)
    return go(BACK + "?tab=guests", "guest_in")


@router.post("/front-desk/visits/{visit_id}/out")
async def check_out(request: Request, visit_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        try:
            fd.check_out(d.session.connection(), prop["id"], visit_id)
        except fd.DeskRefused as why:
            return _render(request, d, "guests", f"Nothing was changed. {why}", 422)
    return go(BACK + "?tab=guests", "guest_out")


@router.post("/front-desk/log")
async def add_entry(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fd.add_entry(
                d.session.connection(), prop["id"], kind=form.get("kind", ""),
                body=form.get("body", ""),
            )  # fmt: skip
        except fd.DeskRefused as why:
            return _render(request, d, "log", f"Nothing was added. {why}", 422)
    return go(BACK + "?tab=log", "entry_added")
