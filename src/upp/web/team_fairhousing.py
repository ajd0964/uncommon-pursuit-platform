"""Fair Housing in the console (decision 0053).

One screen per community: the reasonable accommodation log with each request's response
date, the household animals register, the words the wording check held or flagged,
housing-for-older-persons verification, the published screening criteria, the fair
housing poster and each team member's annual training (D17 S-17). Anyone at the property
can write down a request the moment it is made; the log is the General Manager's and the
decision the Principal's, with counsel (D02).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request

from upp.fairhousing import service as fh
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, team_door
from upp.web.team_comms import _as
from upp.web.team_detail import _prop_or_404, _today_at

router = APIRouter(prefix="/team/fair-housing")
HOME = "/team/fair-housing"

FLASHES.update(
    {
        "fh_recorded": (
            "ok",
            "Written down. The request is on the Principal's list with its response date.",
        ),
        "fh_step": ("ok", "Recorded on the request."),
        "fh_decided": ("ok", "Decision recorded. Tell the person in the way they asked."),
        "fh_animal": ("ok", "Added to the animals register."),
        "fh_animal_gone": ("ok", "Taken off the animals register."),
        "fh_age": ("ok", "Age verification recorded."),
        "fh_policy": ("ok", "Saved."),
        "fh_places": ("ok", "Saved. The registry now shows this place's protected classes."),
        "fh_training": ("ok", "Training recorded."),
        "fh_criteria": ("ok", "Screening criteria published. Every applicant meets these."),
    }
)


def _uuid(v) -> uuid.UUID | None:
    try:
        return uuid.UUID(v) if v else None
    except ValueError:
        return None


def _render(request: Request, d, problem: str | None = None, code: int = 200, form=None):
    prop = _prop_or_404(d)
    today = _today_at(prop)
    conn = d.session.connection()
    log = d.can("compliance.accommodations")
    reqs = fh.requests(conn, [prop["id"]], today) if log else []
    training = fh.training_status(conn, prop["id"], today)
    response = page(
        request,
        "team/fair_housing.html",
        d,
        **_base(d, "fairhousing"),
        today=today,
        log=log,
        decides=d.can("compliance.accommodations", "E"),
        reqs=reqs,
        open_reqs=[r for r in reqs if r["status"] == "open"],
        overdue=sum(1 for r in reqs if r["overdue"]),
        granted_animals=[
            r
            for r in reqs
            if r["kind"] == "animal" and r["status"] in ("granted", "granted_alternative")
        ],  # fmt: skip
        animals=fh.animals(conn, prop["id"]) if log else [],
        held=fh.wording_log(conn, prop["id"]),
        age=fh.age_status(conn, prop["id"], today),
        criteria=fh.current_criteria(conn, prop["id"], today),
        history=fh.criteria_history(conn, prop["id"]),
        training=training,
        registry=fh.protections(conn, prop["id"], today),
        trained=sum(1 for t in training if t["current"]),
        homes=fh.households(conn, prop["id"]),
        fh=fh,
        problem=problem,
        form=form or {},
    )
    response.status_code = code
    return response


@router.get("")
def overview(request: Request):
    with team_door(request) as d:
        return _render(request, d)


# Requests -----------------------------------------------------------------------------------


def _intake(request: Request, d, problem=None, code=200, form=None):
    prop = _prop_or_404(d)
    response = page(
        request,
        "team/fair_housing_intake.html",
        d,
        **_base(d, "fairhousing"),
        homes=fh.households(d.session.connection(), prop["id"]),
        fh=fh,
        problem=problem,
        form=form or {},
        log=d.can("compliance.accommodations"),
    )
    response.status_code = code
    return response


@router.get("/requests/new")
def intake(request: Request):
    """Opened blank, or from a call or an email with how it came in, who, and the words
    already filled (decision 0055): the team confirms and records."""
    with team_door(request) as d:
        q = request.query_params
        given = {k: q[k][:2000] for k in ("household", "name", "channel", "asked") if q.get(k)}
        return _intake(request, d, form=given)


@router.post("/requests/new")
async def intake_save(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            rid = fh.record_request(
                d.session.connection(),
                prop["id"],
                kind=form.get("kind", ""),
                asked=form.get("asked", ""),
                channel=form.get("channel", ""),
                agreement_id=_uuid(form.get("household")),
                requester_name=form.get("name"),
            )
        except fh.FairHousingRefused as why:
            return _intake(request, d, f"Nothing was recorded. {why}", 422, form)
        from upp.notify import events

        events.accommodation_asked(d.session, events.sender_of(request), prop["id"], rid)
        if d.can("compliance.accommodations"):
            return go(f"{HOME}/requests/{rid}", "fh_recorded")
    return go(f"{HOME}/requests/new", "fh_recorded")


def _detail(request: Request, d, request_id: uuid.UUID, problem=None, code=200):
    prop = _prop_or_404(d)
    conn = d.session.connection()
    r = fh.request(conn, request_id, prop["id"])
    if r is None:
        raise HTTPException(404, "No such request at this community.")
    response = page(
        request,
        "team/fair_housing_request.html",
        d,
        **_base(d, "fairhousing"),
        r=r,
        events=fh.events(conn, request_id),
        decides=d.can("compliance.accommodations", "E"),
        today=_today_at(prop),
        fh=fh,
        problem=problem,
    )
    response.status_code = code
    return response


@router.get("/requests/{request_id}")
def request_page(request: Request, request_id: uuid.UUID):
    with team_door(request) as d:
        return _detail(request, d, request_id)


@router.post("/requests/{request_id}/step")
async def request_step(request: Request, request_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.step(d.session.connection(), request_id, prop["id"], form.get("step", ""),
                    on=form.get("on"), body=form.get("body"))  # fmt: skip
        except fh.FairHousingRefused as why:
            return _detail(request, d, request_id, f"Nothing was recorded. {why}", 422)
    return go(f"{HOME}/requests/{request_id}", "fh_step")


@router.post("/requests/{request_id}/decide")
async def request_decide(request: Request, request_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        # The decision is the Principal's, with counsel; the property records, it does not
        # decide (D02: no preliminary determination at the property level).
        if not d.can("compliance.accommodations", "E"):
            raise HTTPException(403, "The decision on a request is the Principal's.")
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.decide(d.session.connection(), request_id, prop["id"],
                      status=form.get("status", ""), decision=form.get("decision", ""),
                      denial_ground=form.get("ground") or None)  # fmt: skip
        except fh.FairHousingRefused as why:
            return _detail(request, d, request_id, f"Nothing was decided. {why}", 422)
    return go(f"{HOME}/requests/{request_id}", "fh_decided")


# Animals ------------------------------------------------------------------------------------


@router.post("/animals")
async def animal_add(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        kind = form.get("kind", "pet")
        try:
            fh.add_animal(
                d.session.connection(),
                prop["id"],
                _uuid(form.get("household")),
                name=form.get("name"),
                species=form.get("species"),
                description=form.get("description"),
                kind=kind,
                request_id=_uuid(form.get("request")) if kind == "assistance" else None,
                monthly_fee=form.get("monthly_fee") if kind == "pet" else None,
                one_time_fee=form.get("one_time_fee") if kind == "pet" else None,
                deposit=form.get("deposit") if kind == "pet" else None,
            )
        except fh.FairHousingRefused as why:
            return _render(request, d, f"The animal was not added. {why}", 422, form)
    return go(f"{HOME}#animals", "fh_animal")


@router.post("/animals/{animal_id}/retire")
async def animal_retire(request: Request, animal_id: uuid.UUID):
    with team_door(request) as d:
        await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.retire_animal(d.session.connection(), prop["id"], animal_id)
        except fh.FairHousingRefused as why:
            return _render(request, d, str(why), 422)
    return go(f"{HOME}#animals", "fh_animal_gone")


# Older persons, poster, training, criteria --------------------------------------------------


@router.post("/age")
async def age_record(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.record_age(d.session.connection(), prop["id"], _uuid(form.get("household")),
                          verified_on=form.get("verified_on"), method=form.get("method", ""),
                          occupant_55_plus=form.get("occupant_55_plus") == "yes")  # fmt: skip
        except fh.FairHousingRefused as why:
            return _render(request, d, f"Nothing was recorded. {why}", 422, form)
    return go(f"{HOME}#age", "fh_age")


@router.post("/policy")
async def policy_save(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.save_policy(d.session.connection(), prop["id"],
                           older_persons_policy_on=form.get("older_persons_policy_on"),
                           poster_displayed_on=form.get("poster_displayed_on"),
                           note=form.get("note"))  # fmt: skip
        except fh.FairHousingRefused as why:
            return _render(request, d, f"Nothing was saved. {why}", 422, form)
    return go(HOME, "fh_policy")


@router.post("/places")
async def places_save(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            for level in fh.PLACE_LEVELS:
                fh.set_place(d.session.connection(), prop["id"], level, form.get(level))
        except fh.FairHousingRefused as why:
            d.session.rollback()
            return _render(request, d, f"Nothing was saved. {why}", 422, form)
    return go(HOME, "fh_places")


@router.post("/training")
async def training_record(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.record_training(d.session.connection(), prop["id"], _uuid(form.get("member")),
                               completed_on=form.get("completed_on"),
                               provider=form.get("provider"))  # fmt: skip
        except fh.FairHousingRefused as why:
            return _render(request, d, f"Nothing was recorded. {why}", 422, form)
    return go(f"{HOME}#training", "fh_training")


@router.post("/criteria")
async def criteria_publish(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        prop = _prop_or_404(d)
        _as(d)
        try:
            fh.publish_criteria(d.session.connection(), prop["id"], form, _today_at(prop))
        except (fh.FairHousingRefused, fh.WordingHeld) as why:
            return _render(request, d, f"The criteria were not published. {why}", 422, form)
    return go(f"{HOME}#criteria", "fh_criteria")
