"""Card payments and settlement deposits in the console (decision 0033): what is waiting to
settle, each deposit the acquirer made and how its lines matched, exceptions for the office,
and refunds."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text
from starlette.datastructures import UploadFile

from upp.payments import merchant as onboarding
from upp.payments.risk import metrics as risk_metrics
from upp.payments.risk import rules as risk_rules
from upp.payments.service import (
    STATUS_WORDS,
    PaymentRefused,
    import_settlement,
    recent_card_payments,
    return_payment,
    settlement_detail,
    settlements,
    waiting_to_settle,
)
from upp.receivables.methods import words as method_words
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, properties, team_door

router = APIRouter()

FLASHES.update(
    {
        "settlement_imported": ("ok", "Deposit imported and posted to the books."),
        "settlement_exceptions": (
            "guidance",
            "Deposit imported and posted. Some lines did not match a card payment; they are "
            "listed first for the office.",
        ),
        "settlement_empty": ("guidance", "Please choose a settlement file or paste its rows."),
        "payment_refunded": (
            "ok",
            "Refund recorded. The household's balance reopened by the amount.",
        ),
        "refund_refused": (
            "guidance",
            "Only a card payment that was taken, and not already refunded or charged back, "
            "can be refunded.",
        ),
    }
)

LONGEST_FILE = 2_000_000


@router.get("/team/card-payments")
def card_payments(request: Request):
    with team_door(request) as d:
        return _render(request, d)


def _render(request: Request, d, problem: str | None = None):
    props = properties(d)
    prop = props[0] if props else None
    conn = d.session.connection()
    waiting = waiting_to_settle(conn, prop["id"]) if prop else (0, 0)
    deposits = settlements(conn, prop["id"]) if prop else []
    recent = recent_card_payments(conn, prop["id"]) if prop else []
    m = onboarding.merchant(conn, prop["id"]) if prop else None
    return page(
        request,
        "team/card_payments.html",
        d,
        **_base(d, "card_payments"),
        waiting=waiting,
        deposits=deposits,
        recent=recent,
        exceptions=sum(x["exceptions"] for x in deposits),
        status_words=STATUS_WORDS,
        method_words=method_words,
        problem=problem,
        merchant=m,
        gaps=onboarding.missing(conn, prop["id"]) if prop else [],
        risk=risk_metrics(conn, prop["id"]) if prop else None,
        rules=risk_rules(conn),
    )


@router.post("/team/card-payments/settlements")
async def settlement_import(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        prop = props[0]
    upload = form.get("file")
    raw, name = (form.get("rows") or "").strip(), None
    if isinstance(upload, UploadFile) and upload.filename:
        data = await upload.read(LONGEST_FILE + 1)
        if len(data) > LONGEST_FILE:
            return _refused(request, "The file was not imported. It can be at most 2 MB.")
        raw, name = data.decode("utf-8-sig", errors="replace"), upload.filename
    if not raw:
        return go("/team/card-payments", "settlement_empty")
    try:
        sid = import_settlement(request.app.state.ledger, prop["id"], raw, file_name=name)
    except PaymentRefused as refused:
        return _refused(request, f"The file was not imported. {refused}")
    with team_door(request) as d:
        _, lines = settlement_detail(d.session.connection(), sid)
    flash = "settlement_exceptions" if any(x["exception"] for x in lines) else "settlement_imported"
    return go(f"/team/card-payments/settlements/{sid}", flash)


@router.get("/team/card-payments/settlements/{settlement_id}")
def settlement_page(request: Request, settlement_id: uuid.UUID):
    with team_door(request) as d:
        head, lines = settlement_detail(d.session.connection(), settlement_id)
        if head is None:
            raise HTTPException(404, "No such deposit.")
        return page(
            request,
            "team/settlement.html",
            d,
            **_base(d, "card_payments"),
            s=head,
            lines=lines,
            status_words=STATUS_WORDS,
        )


@router.post("/team/card-payments/{intent_id}/refund")
async def refund(request: Request, intent_id: uuid.UUID):
    with team_door(request) as d:
        form = await form_of(request, d)
        i = d.row(
            "SELECT i.id, p.time_zone FROM payments.intent i JOIN inventory.property_profile p "
            "ON p.entity_id = i.property_id WHERE i.id = :i",
            i=intent_id,
        )
        if i is None:
            raise HTTPException(404, "No such card payment.")
        actor = d.name
    reason = (form.get("reason") or "").strip() or None
    today = datetime.now(ZoneInfo(i["time_zone"])).date()
    try:
        return_payment(
            request.app.state.ledger,
            intent_id,
            kind="refunded",
            on=today,
            reason=f"{reason} ({actor})" if reason else f"By {actor}",
        )
    except PaymentRefused:
        return go("/team/card-payments", "refund_refused")
    return go("/team/card-payments", "payment_refunded")


def _refused(request: Request, problem: str):
    """Show the page again with why the file was refused (the reason is the platform's own
    text, never the file's)."""
    with team_door(request) as d:
        return _render(request, d, problem)


# Onboarding as a sponsored merchant (decision 0034) -----------------------------------------

FLASHES.update(
    {
        "merchant_saved": ("ok", "Saved. The list on the right shows anything still needed."),
        "merchant_owner_added": ("ok", "Person added."),
        "owner_removed": ("ok", "Person removed."),
        "cards_on": ("ok", "Card payments are on. Residents can pay by card from the portal."),
        "cards_off": ("ok", "Card payments are off. Bank transfer and the office still work."),
        "rule_saved": ("ok", "Risk rule saved."),
    }
)


def _onboarding_page(request: Request, d, problem: str | None = None):
    props = properties(d)
    if not props:
        raise HTTPException(404)
    prop = props[0]
    conn = d.session.connection()
    return page(
        request,
        "team/merchant.html",
        d,
        **_base(d, "card_payments"),
        m=onboarding.merchant(conn, prop["id"]) or {},
        owners=onboarding.owners(conn, prop["id"]),
        gaps=onboarding.missing(conn, prop["id"]),
        accounts=d.rows(
            "SELECT id, name, institution, account_last4 FROM ledger.bank_account "
            "WHERE entity_id = :p AND purpose = 'operating' AND closed_on IS NULL ORDER BY name",
            p=prop["id"],
        ),
        threshold=onboarding.DIRECT_AGREEMENT_ABOVE,
        problem=problem,
    )


@router.get("/team/card-payments/onboarding")
def onboarding_page(request: Request):
    with team_door(request) as d:
        return _onboarding_page(request, d)


def _act(d) -> None:
    d.session.execute(text("SELECT set_config('upp.actor', :n, true)"), {"n": d.name})


async def _onboarding_post(request: Request, action, done: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        _act(d)
        try:
            with d.session.begin_nested():
                action(d.session.connection(), props[0]["id"], form)
        except onboarding.OnboardingRefused as refused:
            return _onboarding_page(request, d, str(refused))
    return go("/team/card-payments/onboarding", done)


@router.post("/team/card-payments/onboarding")
async def onboarding_save(request: Request):
    return await _onboarding_post(request, onboarding.save, "merchant_saved")


@router.post("/team/card-payments/onboarding/owners")
async def owner_add(request: Request):
    return await _onboarding_post(request, onboarding.add_owner, "merchant_owner_added")


@router.post("/team/card-payments/onboarding/owners/{owner_id}/remove")
async def owner_remove(request: Request, owner_id: uuid.UUID):
    return await _onboarding_post(
        request, lambda c, p, f: onboarding.remove_owner(c, p, owner_id), "owner_removed"
    )


@router.post("/team/card-payments/onboarding/cards")
async def cards_toggle(request: Request):
    form_on = {}

    def act(c, p, f):
        form_on["on"] = f.get("on") == "yes"
        onboarding.set_accepting(c, p, form_on["on"])

    resp = await _onboarding_post(request, act, "cards_on")
    if form_on.get("on") is False:
        return go("/team/card-payments/onboarding", "cards_off")
    return resp


@router.post("/team/card-payments/rules/{code}")
async def rule_save(request: Request, code: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        _act(d)
        try:
            value = Decimal((form.get("threshold") or "").strip())
        except InvalidOperation:
            value = Decimal(0)
        if value <= 0:
            return _refused(request, "A threshold must be a number above zero.")
        d.session.execute(
            text("UPDATE payments.risk_rule SET threshold = :t, active = :a WHERE code = :c"),
            {"t": value, "a": form.get("active") == "yes", "c": code},
        )
    return go("/team/card-payments", "rule_saved")
