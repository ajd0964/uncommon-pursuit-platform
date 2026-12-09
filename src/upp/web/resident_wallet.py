"""Payment methods and autopay in the resident portal (decision 0053).

Payment Methods: the household's saved cards and bank accounts, adding a bank account (sealed
in the vault the moment it is sent), confirming the two small deposits, and removing either.
Autopay: set it up in three steps (choose, read the authorization, sign with your name), see it
and its draws, and end it at any time. Every word on these screens is the household's: no
token, no code, no ledger term (D16 §03 Rule 1).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from upp.payables.bank import BankRefused
from upp.payments import autopay as ap
from upp.payments import wallet
from upp.payments.vault import remove as remove_card
from upp.payments.vault import saved_cards
from upp.web.core import FLASHES, form_of, go, page
from upp.web.resident import _ctx, demo_payments, my_home, resident_door

router = APIRouter()

FLASHES.update(
    {
        "bank_added": (
            "ok",
            "Account added. Two small deposits are on their way; confirm them below to use it.",
        ),
        "bank_verified": ("ok", "Account confirmed. It is ready to use."),
        "bank_wrong": (
            "guidance",
            "Those amounts don't match. Please check your bank and try again.",
        ),
        "bank_failed": (
            "guidance",
            "We couldn't confirm that account after three tries. Please add it again or call "
            "the community office.",
        ),
        "bank_removed": ("ok", "That bank account is no longer on file."),
        "autopay_on": (
            "ok",
            "Autopay is set up. A copy of your authorization is on its way by email.",
        ),
        "autopay_off": ("ok", "Autopay has ended. Nothing more will be drawn."),
        "autopay_ended_with_method": (
            "ok",
            "Removed. Your autopay drew on it, so autopay has ended too.",
        ),
    }
)

DAYS = list(range(1, 29))


def _today(home: dict):
    return datetime.now(ZoneInfo(home["time_zone"])).date()


def _methods(d) -> tuple[list[dict], list[dict]]:
    conn = d.session.connection()
    return saved_cards(conn, d.party_id), wallet.bank_accounts(conn, d.party_id)


# Payment Methods ---------------------------------------------------------------------------


@router.get("/pay/methods")
def methods(request: Request):
    with resident_door(request) as d:
        return _methods_page(request, d)


def _methods_page(request: Request, d, problem: str | None = None):
    cards, banks = _methods(d)
    ctx = _ctx(d, "pay")
    current = None
    if ctx["home"]:
        with request.app.state.ledger.connect() as c:
            current = ap.current(c, ctx["home"]["agreement_id"])
    return page(
        request,
        "resident/methods.html",
        d,
        **ctx,
        cards=cards,
        banks=banks,
        demo=demo_payments(),
        amounts={b["token"]: wallet.demonstration_amounts(b["token"]) for b in banks},
        autopay_token=current["token"] if current else None,
        problem=problem,
    )


@router.post("/pay/methods/bank")
async def bank_add(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = my_home(d)
        if home is None or not demo_payments():
            raise HTTPException(404)
        party = d.party_id
        typed = "".join(ch for ch in form.get("account", "") if ch.isdigit())
        again = "".join(ch for ch in form.get("account_again", "") if ch.isdigit())
        if typed != again:
            return _methods_page(
                request, d, "The two account numbers don't match. Please type them again."
            )
    try:
        wallet.add_bank_account(
            request.app.state.ledger,
            property_id=home["property_id"],
            party_id=party,
            routing=form.get("routing", ""),
            account=form.get("account", ""),
            account_type=form.get("account_type", ""),
            holder_name=form.get("holder", ""),
            today=_today(home),
        )
    except BankRefused as refused:
        with resident_door(request) as d:
            return _methods_page(request, d, str(refused))
    return go("/pay/methods", "bank_added")


@router.post("/pay/methods/bank/{token}/confirm")
async def bank_confirm(request: Request, token: str):
    with resident_door(request) as d:
        form = await form_of(request, d)
        party = d.party_id
    try:
        status = wallet.confirm(
            request.app.state.ledger, token, party, form.get("first", ""), form.get("second", "")
        )
    except BankRefused:
        raise HTTPException(404) from None
    return go(
        "/pay/methods",
        {"verified": "bank_verified", "pending": "bank_wrong", "failed": "bank_failed"}[status],
    )


@router.post("/pay/methods/bank/{token}/remove")
async def bank_remove(request: Request, token: str):
    with resident_door(request) as d:
        await form_of(request, d)
        party = d.party_id
        mine = {b["token"] for b in wallet.bank_accounts(d.session.connection(), party)}
    if token not in mine:
        raise HTTPException(404)
    ended = ap.end_for_method(
        request.app.state.ledger, token, "You removed the bank account it drew on"
    )
    removed = wallet.remove_bank_account(
        request.app.state.ledger, token, party, "Removed by the household"
    )
    if removed is None:
        raise HTTPException(404)
    return go("/pay/methods", "autopay_ended_with_method" if ended else "bank_removed")


@router.post("/pay/methods/cards/{token}/remove")
async def card_remove(request: Request, token: str):
    with resident_door(request) as d:
        await form_of(request, d)
        party = d.party_id
        mine = {c["token"] for c in saved_cards(d.session.connection(), party)}
    if token not in mine:
        raise HTTPException(404)
    ended = ap.end_for_method(request.app.state.ledger, token, "You removed the card it drew on")
    remove_card(request.app.state.ledger, token, party)
    return go("/pay/methods", "autopay_ended_with_method" if ended else "card_removed")


# Autopay -----------------------------------------------------------------------------------


@router.get("/pay/autopay")
def autopay_page(request: Request):
    with resident_door(request) as d:
        return _autopay_page(request, d)


def _usable(cards: list[dict], banks: list[dict]) -> list[tuple[str, str]]:
    out = [(b["token"], f"{b['words']} (bank account)") for b in banks if b["status"] == "verified"]
    out += [(c["token"], f"{c['brand']} ending {c['last4']}") for c in cards]
    return out


def _autopay_page(request: Request, d, problem: str | None = None, form: dict | None = None):
    ctx = _ctx(d, "pay")
    home = ctx["home"]
    cards, banks = _methods(d)
    current = runs = None
    if home:
        with request.app.state.ledger.connect() as c:
            current = ap.current(c, home["agreement_id"])
            runs = ap.history(c, home["agreement_id"])
    return page(
        request,
        "resident/autopay.html",
        d,
        **ctx,
        current=current,
        runs=runs or [],
        next_draw=ap.next_draw(current, _today(home)) if current else None,
        usable=_usable(cards, banks),
        pending_banks=[b for b in banks if b["status"] == "pending"],
        demo=demo_payments(),
        days=DAYS,
        rule_words=ap.RULE_WORDS,
        problem=problem,
        form=form or {},
        suggested=home["monthly_total"] if home else None,
    )


def _choice(form: dict) -> ap.Choice:
    try:
        limit = Decimal((form.get("limit") or "0").replace(",", "").replace("$", ""))
        limit = limit.quantize(Decimal("0.01"))
    except InvalidOperation:
        limit = Decimal(0)
    try:
        day = int(form.get("day") or 0)
    except ValueError:
        day = 0
    return ap.Choice(
        token=form.get("method", ""), rule=form.get("rule", ""), limit_amount=limit, pay_day=day
    )


@router.post("/pay/autopay/review")
async def autopay_review(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = my_home(d)
        if home is None or not demo_payments():
            raise HTTPException(404)
        choice = _choice(form)
        try:
            with request.app.state.ledger.connect() as c:
                words, method_words, starts = ap.preview(
                    c,
                    agreement_id=home["agreement_id"],
                    party_id=d.party_id,
                    household=d.name,
                    choice=choice,
                    today=_today(home),
                )
        except ap.AutopayRefused as refused:
            return _autopay_page(request, d, str(refused), dict(form))
        return page(
            request,
            "resident/autopay_sign.html",
            d,
            **_ctx(d, "pay"),
            choice=choice,
            words=words,
            sha=hashlib.sha256(words.encode()).hexdigest(),
            method_words=method_words,
            starts=starts,
            rule_words=ap.RULE_WORDS,
            problem=None,
        )


@router.post("/pay/autopay")
async def autopay_sign(request: Request):
    with resident_door(request) as d:
        form = await form_of(request, d)
        home = my_home(d)
        if home is None or not demo_payments():
            raise HTTPException(404)
        party, name = d.party_id, d.name
    if form.get("agree") != "yes":
        with resident_door(request) as d:
            return _autopay_page(
                request, d, "Please tick the box to agree to the authorization.", dict(form)
            )
    try:
        ap.enroll(
            request.app.state.ledger,
            agreement_id=home["agreement_id"],
            party_id=party,
            household=name,
            choice=_choice(form),
            shown_sha256=form.get("sha", ""),
            signed_name=form.get("signed_name", ""),
            today=_today(home),
            signed_from=request.client.host if request.client else None,
            agent=request.headers.get("user-agent"),
        )
    except ap.AutopayRefused as refused:
        with resident_door(request) as d:
            return _autopay_page(request, d, str(refused), dict(form))
    return go("/pay/autopay", "autopay_on")


@router.post("/pay/autopay/{autopay_id}/end")
async def autopay_end(request: Request, autopay_id: uuid.UUID):
    with resident_door(request) as d:
        await form_of(request, d)
        party, name = d.party_id, d.name
    if not ap.end(
        request.app.state.ledger,
        autopay_id,
        by=name,
        reason="Ended by the household in the resident portal",
        party_id=party,
    ):
        raise HTTPException(404)
    return go("/pay/autopay", "autopay_off")
