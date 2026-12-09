"""Autopay and household bank debits in the console (decision 0053): who is enrolled and how,
this month's draws with failures first, each bank debit and its file, and the office's three
actions: record a return the bank reports, end an autopay at the household's request, and (in
a demonstration) run the day's autopay and bank file, which a scheduled job does in production.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from upp.payments import ach
from upp.payments import autopay as ap
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import demo_payments
from upp.web.team import _base, properties, team_door

router = APIRouter()

FLASHES.update(
    {
        "autopay_ran": ("ok", "Today's autopay draws are made. Failures are listed first."),
        "ach_sent": ("ok", "Today's bank file is built and sent. Only its fingerprint is kept."),
        "ach_nothing": ("guidance", "No bank debits are waiting for a file."),
        "ach_settled": ("ok", "Debits two business days past their file are marked settled."),
        "ach_returned": (
            "ok",
            "Return recorded. The household's balance reopened by the amount, nothing added, "
            "and the household has been told.",
        ),
        "autopay_ended_office": (
            "ok",
            "Autopay ended at the household's request. The household has been sent confirmation.",
        ),
        "autopay_reason": ("guidance", "Please say how the household asked to end its autopay."),
        "ach_return_refused": (
            "guidance",
            "Only a debit sent to the bank can be returned, with the reason code the bank gave.",
        ),
    }
)


def _today(d, prop) -> datetime:
    tz = d.value(
        "SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p", p=prop["id"]
    )
    return datetime.now(ZoneInfo(tz or "America/Detroit"))


@router.get("/team/autopay")
def autopay_page(request: Request):
    with team_door(request) as d:
        props = properties(d)
        prop = props[0] if props else None
        conn = d.session.connection()
        enrolled = ap.enrollments(conn, prop["id"]) if prop else []
        runs = ap.recent_runs(conn, prop["id"]) if prop else []
        debits = ach.debits(conn, prop["id"]) if prop else []
        now = _today(d, prop) if prop else datetime.now()
        month = now.date().replace(day=1)
        this_month = [r for r in runs if r["period"] == month]
        return page(
            request,
            "team/autopay.html",
            d,
            **_base(d, "autopay"),
            enrolled=enrolled,
            runs=runs,
            debits=debits,
            drawn=sum((r["amount"] for r in this_month if r["outcome"] == "paid"), Decimal(0)),
            failed=sum(1 for r in this_month if r["outcome"] == "failed"),
            returned=sum(1 for x in debits if x["status"] == "returned"),
            waiting=sum(1 for x in debits if x["status"] == "pending"),
            rule_words=ap.RULE_WORDS,
            status_words=ach.STATUS_WORDS,
            return_codes=ach.RETURN_CODES,
            demo=demo_payments(),
            today=now.date(),
        )


async def _prop(request: Request, right: str = "A"):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        if not d.can("pay.autopay", right):
            raise HTTPException(403)
        return form, props[0], _today(d, props[0]), d.name


@router.post("/team/autopay/run")
async def run_today(request: Request):
    form, prop, now, _ = await _prop(request)
    if not demo_payments():
        raise HTTPException(404)
    ap.remind(request.app.state.ledger, on=now.date())
    ap.run(request.app.state.ledger, on=now.date(), property_id=prop["id"])
    return go("/team/autopay", "autopay_ran")


@router.post("/team/autopay/file")
async def send_file(request: Request):
    form, prop, now, _ = await _prop(request)
    if not demo_payments():
        raise HTTPException(404)
    fid = ach.send_file(request.app.state.ledger, prop["id"], now=now.replace(tzinfo=None))
    return go("/team/autopay", "ach_sent" if fid else "ach_nothing")


@router.post("/team/autopay/settle")
async def settle(request: Request):
    form, prop, now, _ = await _prop(request, "E")
    ach.settle(request.app.state.ledger, prop["id"], through=now.date())
    return go("/team/autopay", "ach_settled")


@router.post("/team/autopay/debits/{debit_id}/return")
async def record_return(request: Request, debit_id: uuid.UUID):
    form, prop, now, _ = await _prop(request, "E")
    with team_door(request) as d:
        owner = d.value("SELECT property_id FROM payments.ach_debit WHERE id = :i", i=debit_id)
    if owner != prop["id"]:
        raise HTTPException(404)
    try:
        ach.record_return(
            request.app.state.ledger, debit_id, code=form.get("code", ""), on=now.date()
        )
    except ach.DebitRefused:
        return go("/team/autopay", "ach_return_refused")
    return go("/team/autopay", "ach_returned")


@router.post("/team/autopay/{autopay_id}/end")
async def end(request: Request, autopay_id: uuid.UUID):
    form, prop, now, name = await _prop(request, "D")
    with team_door(request) as d:
        owner = d.value("SELECT property_id FROM payments.autopay WHERE id = :i", i=autopay_id)
    if owner != prop["id"]:
        raise HTTPException(404)
    how = (form.get("reason") or "").strip()
    if not how:
        return go("/team/autopay", "autopay_reason")
    ap.end(
        request.app.state.ledger,
        autopay_id,
        by=name,
        reason=f"The household asked the office: {how}",
    )
    return go("/team/autopay", "autopay_ended_office")
