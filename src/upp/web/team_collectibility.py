"""Collectibility, write-offs and security deposits on the household record (decision 0084).

- A controller assesses whether a lease's payments are probable of collection; while they
  are not, its lease income waits for the cash (ASC 842-30-25-13).
- A controller writes off what cannot be collected, with the reason.
- The team receives a lease's security deposit into the trust account, against the deposit
  the lease calls for.
"""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Request

from upp.receivables import collectibility
from upp.receivables.service import DepositRefused, receive_deposit
from upp.web.core import form_of, go
from upp.web.team import _agreement_or_404, _today, properties, team_door

router = APIRouter(prefix="/team/residents")

# Refusals shown on the household page, by key: fixed words, never the exception's text.
PROBLEMS = {
    "collect_why": "Say why the payments are, or are not, probable of collection.",
    "collect_same": "That is already the assessment on file.",
    "collect_lease": "Collectibility is assessed on a lease.",
    "writeoff_why": "Say why the balance cannot be collected.",
    "writeoff_nothing": "Nothing is open to write off.",
    "writeoff_live": "Lease charges are written off once the lease is assessed not probable of "
    "collection or has ended. Forgiving rent on a live lease is a concession.",
    "deposit_amount": "Enter the deposit received.",
    "deposit_cap": "That deposit is more than the law allows for this lease.",
    "deposit_trust": "No trust account is open for security deposits at this community.",
}


def _money(raw: str | None) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v > 0 else None


def _local_today(d, a) -> object:
    return _today(next(p for p in properties(d) if p["id"] == a["property_id"])["time_zone"])


@router.post("/{agreement_id}/collectibility")
async def assess(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        on = _local_today(d, a)
        party = d.party_id
    probable = form.get("probable") == "yes"
    try:
        collectibility.assess(
            request.app.state.ledger,
            agreement_id,
            probable=probable,
            on=on,
            why=form.get("why", ""),
            by_party=party,
        )
    except collectibility.Refused as why:
        words = str(why)
        key = (
            "collect_why"
            if "Say why" in words
            else "collect_lease"
            if "on a lease" in words
            else "collect_same"
        )
        return go(f"{back}?problem={key}#balance")
    return go(back + "#balance", "collect_probable" if probable else "collect_not_probable")


@router.post("/{agreement_id}/write-off")
async def write_off(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        on = _local_today(d, a)
        party = d.party_id
    try:
        collectibility.write_off(
            request.app.state.ledger,
            agreement_id,
            on=on,
            why=form.get("why", ""),
            by_party=party,
        )
    except collectibility.Refused as why:
        words = str(why)
        key = (
            "writeoff_why"
            if "Say why" in words
            else "writeoff_nothing"
            if "Nothing" in words
            else "writeoff_live"
        )
        return go(f"{back}?problem={key}#balance")
    return go(back + "#balance", "written_off")


@router.post("/{agreement_id}/deposit")
async def deposit(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        on = _local_today(d, a)
        trust = d.value(
            "SELECT b.id FROM ledger.bank_account b JOIN agreement.agreement a "
            "ON a.issuing_entity_id = b.entity_id WHERE a.id = :a AND b.is_trust "
            "AND b.purpose = 'security_deposits' AND b.closed_on IS NULL "
            "ORDER BY b.opened_on LIMIT 1",
            a=agreement_id,
        )
    amount = _money(form.get("amount"))
    if amount is None:
        return go(f"{back}?problem=deposit_amount#balance")
    if trust is None:
        return go(f"{back}?problem=deposit_trust#balance")
    try:
        receive_deposit(
            request.app.state.ledger,
            agreement_id,
            amount=amount,
            received_on=on,
            bank_account_id=trust,
        )
    except DepositRefused:
        return go(f"{back}?problem=deposit_cap#balance")
    return go(back + "#balance", "deposit_received")
