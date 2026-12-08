"""Promise to Pay in the console (decision 0026): record a household's promise from the
household record, withdraw one with its reason. Kept or broken is read from the ledger."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Request

from upp.agreement.promise import PromiseRefused, record, withdraw
from upp.web.core import form_of, go
from upp.web.team import _agreement_or_404, _today, properties, team_door

router = APIRouter(prefix="/team/residents")


def _money(raw: str | None) -> Decimal | None:
    try:
        v = Decimal((raw or "").replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01")) if v > 0 else None


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


@router.post("/{agreement_id}/promise")
async def promise(request: Request, agreement_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        a = _agreement_or_404(d, agreement_id)
        prop = next(p for p in properties(d) if p["id"] == a["property_id"])
        try:
            with d.session.begin_nested():
                record(
                    d.session,
                    agreement_id,
                    amount=_money(form.get("amount")),
                    promised_on=_day(form.get("promised_on")),
                    channel=form.get("channel", ""),
                    their_words=form.get("their_words"),
                    by_party=d.party_id,
                    today=_today(prop["time_zone"]),
                    pay_by=form.get("pay_by") or None,
                )
        except PromiseRefused as refused:
            return go(back, str(refused))
    return go(back, "promise_recorded")


@router.post("/{agreement_id}/promise/{promise_id}/withdraw")
async def promise_withdraw(request: Request, agreement_id: uuid.UUID, promise_id: uuid.UUID):
    back = f"/team/residents/{agreement_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _agreement_or_404(d, agreement_id)
        try:
            with d.session.begin_nested():
                withdraw(d.session, promise_id, agreement_id, form.get("why", ""))
        except PromiseRefused as refused:
            return go(back, str(refused))
    return go(back, "promise_withdrawn")
