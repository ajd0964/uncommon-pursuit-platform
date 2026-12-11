"""Bank accounts (decision 0082).

Before this screen a property opened in the console had books but no bank account, so it
could not take a payment, hold a security deposit or reconcile a statement: only the
demonstration setup wrote ledger.bank_account. Here a person holding Bank Accounts And
Reconciliation (Add) puts a property's bank account on the register: what it is for, the
bank, the last four digits and the day it opened. Each bank account has its own cash
account in the chart, so it reconciles on its own: the first operating account takes the
chart's Operating Bank, the first trust account Trust Bank, and any further one a cash
account of its own name. A security deposit account is always a trust account (the
database refuses otherwise). Only the last four digits are kept here; full numbers belong
in the vault (decision 0050).
"""

from __future__ import annotations

import re
import uuid
from datetime import date

from fastapi import APIRouter, Request
from python_accounting.models import Account
from sqlalchemy import text

from upp.ledger import unit_of_work
from upp.ledger.books import use_books
from upp.web.core import FLASHES, Door, form_of, go, page
from upp.web.entry import Refused, day_of, need
from upp.web.team import _base, portfolio_properties, team_door

router = APIRouter(prefix="/team/ledger")

FLASHES.update(
    {"bank_added": ("ok", "Bank account added, with its own cash account in the chart.")}
)

PURPOSES = (
    ("operating", "Operating"),
    ("security_deposits", "Security Deposits (Trust)"),
    ("escrow", "Escrow"),
    ("reserve", "Reserve"),
)
PURPOSE_WORDS = dict(PURPOSES) | {"card_clearing": "Card Clearing"}
# The chart's own cash account for the first account of each purpose.
FIRST_ACCOUNT = {"operating": "Operating bank", "security_deposits": "Trust bank"}
LAST4 = re.compile(r"^[0-9]{4}$")


def _banks(d: Door) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT b.*, e.shortcode, coalesce(e.display_name, e.legal_name) AS place, "
            "a.name AS gl_name, a.account_code AS gl_code "
            "FROM ledger.bank_account b JOIN entity.entity e ON e.id = b.entity_id "
            "LEFT JOIN ledger.account a ON a.id = b.ledger_account_id "
            "WHERE b.entity_id = ANY(:p) ORDER BY b.closed_on IS NOT NULL, e.shortcode, "
            "b.opened_on",
            p=d.team_properties,
        )
    ]


def _page(request, d: Door, *, problem=None, f=None, status=200):
    props = [p for p in portfolio_properties(d) if p["id"] in d.team_properties]
    resp = page(
        request,
        "team/banks.html",
        d,
        banks=_banks(d),
        purposes=PURPOSES,
        purpose_words=PURPOSE_WORDS,
        places=[(p["id"], f"{p['name']} ({p['shortcode']})") for p in props],
        problem=problem,
        f=f or {},
        today=date.today(),
        **_base(d, "banks"),
    )
    resp.status_code = status
    return resp


@router.get("/banks")
def banks_page(request: Request):
    with team_door(request) as d:
        return _page(request, d)


def _read(d: Door, form: dict) -> dict:
    try:
        entity = uuid.UUID(form.get("entity_id") or "")
    except ValueError:
        raise Refused("Choose the property whose account this is.") from None
    if entity not in d.team_properties:
        raise Refused("Choose the property whose account this is.")
    purpose = form.get("purpose") or ""
    if purpose not in dict(PURPOSES):
        raise Refused("Choose what the account is for.")
    last4 = (form.get("account_last4") or "").strip()
    if not LAST4.match(last4):
        raise Refused("Give the last four digits of the account number.")
    return {
        "entity": entity,
        "purpose": purpose,
        "name": need(form, "name", "account name", 80),
        "institution": need(form, "institution", "bank", 120),
        "last4": last4,
        "opened_on": day_of(form, "opened_on", "opening date", required=True),
        "is_trust": purpose == "security_deposits" or form.get("is_trust") == "yes",
    }


@router.post("/banks")
async def add_bank(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        try:
            v = _read(d, form)
        except Refused as why:
            return _page(request, d, problem=str(why), f=form, status=422)
    # The ledger's own writer opens the cash account and the bank account together, after
    # the team door has checked the caller's right and the property is theirs.
    with unit_of_work(request.app.state.ledger) as ls:
        conn = ls.connection()
        books = use_books(ls, v["entity"])
        taken = {
            r[0]
            for r in conn.execute(
                text("SELECT ledger_account_id FROM ledger.bank_account WHERE entity_id = :e"),
                {"e": v["entity"]},
            )
        }
        first = FIRST_ACCOUNT.get(v["purpose"])
        gl = books.accounts.get(first) if first else None
        if gl is None or gl.id in taken:
            gl = Account(
                name=f"{v['name']} bank, {v['institution']} {v['last4']}"[:255],
                account_type=Account.AccountType.BANK,
                currency_id=books.currency.id,
                entity_id=books.ledger_entity.id,
            )
            ls.add(gl)
            ls.flush()
        conn.execute(
            text(
                "INSERT INTO ledger.bank_account (entity_id, ledger_account_id, name, "
                "institution, account_last4, is_trust, purpose, opened_on) VALUES (:e, :l, "
                ":n, :i, :d, :t, :p, :o)"
            ),
            {
                "e": v["entity"],
                "l": gl.id,
                "n": v["name"],
                "i": v["institution"],
                "d": v["last4"],
                "t": v["is_trust"],
                "p": v["purpose"],
                "o": v["opened_on"],
            },
        )
    return go("/team/ledger/banks", "bank_added")
