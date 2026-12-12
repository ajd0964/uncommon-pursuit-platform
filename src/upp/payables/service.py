"""Accounts payable and vendor payment runs (decision 0050; F05.02, F05.07; D07 v68 §06,
§12; D17 v94 §11; D02 v157 §06).

Every invoice passes seven stages, in order, each recorded with who and when (Ara,
2026-12-08):

1. Receipt of invoice (receive_invoice): logged and acknowledged to the vendor at once (D07
   §06: "Invoices acknowledged within 48 hours"); due by the vendor's agreed terms, net 30
   unless agreed otherwise. The same vendor and invoice number cannot be received twice.
2. Approval of invoice (approve_invoice): by someone other than the person who received it.
   Within the General Manager's authority (governance standard authority.general_manager,
   D02 §06) anyone holding Accounts Payable may approve; above it, only the Principal (D17
   §11: "Spending above the General Manager's authority requires the Principal's approval").
3. Entry of invoice (enter_invoice): coded to the books, lines equal to the invoice, and
   posted: each line's account debited, Vendor payables credited.
4. Request for payment (request_payment): entered invoices due within the window gathered
   into a payment run, one payment per vendor.
5. Approval of payment (approve_payment): by someone other than the person who requested it.
6. Payment issued (issue_payment): the Nacha file goes to the bank, or the payments to the
   network; Vendor payables debited, Vendor payments in transit credited; a remittance
   advice goes to each vendor.
7. Invoice marked paid (mark_paid): the money has left the funding account; in transit
   debited, the funding bank credited.

An invoice that will not be paid on time is held, and the vendor is told the reason and the
new date at once (D07 §06). A returned payment puts its invoices back at stage 3 and retires a
closed or invalid account. A purchase order invoice arrives at stage 3, its first three
stages done by the order and its three-way match.

Rulings held for the owner's veto (decision 0050):
- A bill falls due counted from the invoice date.
- A payment request takes entered invoices falling due within 7 days of its pay date.
- Approving an invoice and entering it may be the same person; receiving and approving may
  not, nor requesting and approving a payment.
- A new or changed vendor bank account is usable 72 hours after it is verified.
- A vendor is paid only with a W-9 on file.
- A vendor with no email on the register is still paid; the notice is recorded as not sent.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from upp.comms.providers import Sender
from upp.db import set_context
from upp.ledger import unit_of_work
from upp.ledger.books import draft, ensure_account, open_date, record_context, use_books
from upp.payables import bank as vault_bank
from upp.payables import nacha, treasury
from upp.payables.rails import (
    RETIRES_ACCOUNT,
    RETURN_CODES,
    NetworkLink,
    NetworkPayment,
    OdfiLink,
    SimulatedNetwork,
    SimulatedOdfi,
)

PAYABLE = "Vendor payables"
IN_TRANSIT = "Vendor payments in transit"
DISCOUNTS = "Purchase discounts"
LATE_CHARGES = "Vendor late charges and interest"
# Where a bill line may be coded, in the order the form offers them.
CODING = (
    "Repairs and maintenance",
    "Contract services",
    "Landscaping and grounds",
    "Utilities",
    "Common area expense",
    "Professional fees",
    "Insurance expense",
    "Office and administrative",
    "Parts and supplies inventory",
    "Capital improvements",
    LATE_CHARGES,
)
DEFAULT_NET_DAYS = 30
COOLING = timedelta(hours=72)
GM_AUTHORITY = "authority.general_manager"
STANDARD = "payables.invoice_processing"
# The seven stages, in order (Ara, 2026-12-08).
STAGES = (
    ("received", "Received"),
    ("approved", "Invoice Approved"),
    ("entered", "Entered"),
    ("requested", "Payment Requested"),
    ("payment_approved", "Payment Approved"),
    ("issued", "Payment Issued"),
    ("paid", "Paid"),
)
STATUS_WORDS = dict(STAGES) | {"held": "Held", "voided": "Voided"}
RUN_WORDS = {
    "requested": "Waiting for approval",
    "approved": "Approved, ready to issue",
    "issued": "Issued",
    "paid": "Paid",
    "cancelled": "Cancelled",
}
RAIL_WORDS = {"ach": "Direct ACH", "network": "Payables network"}
METHOD_WORDS = {"ach": "ACH", "virtual_card": "Virtual card", "check": "Check"}


class Refused(ValueError):
    """The step cannot be taken as asked; the message says why."""


@dataclass(frozen=True)
class Line:
    account: str
    amount: Decimal
    description: str | None = None
    # The service the line pays for, first and last day. A service over more than one month
    # is a prepaid expense, amortized over it (ASC 340-10; decision 0083).
    service_from: date | None = None
    service_to: date | None = None


PREPAID = "Prepaid expenses"
# Accounts a service period can spread: expenses, never stock, capital or goods received.
SPREADABLE = (
    "Repairs and maintenance",
    "Contract services",
    "Landscaping and grounds",
    "Utilities",
    "Common area expense",
    "Professional fees",
    "Insurance expense",
    "Office and administrative",
)


def _spread(ln: Line) -> bool:
    """Whether a line is a prepaid expense: its service runs into a later month."""
    if ln.service_from is None and ln.service_to is None:
        return False
    if ln.service_from is None or ln.service_to is None or ln.service_to < ln.service_from:
        raise Refused("A service period has a first day and a last day, in order.")
    if ln.account not in SPREADABLE:
        raise Refused(f"{ln.account} is not spread over a service period.")
    return (ln.service_from.year, ln.service_from.month) != (
        ln.service_to.year,
        ln.service_to.month,
    )


@dataclass(frozen=True)
class Issued:
    run_id: uuid.UUID
    file_body: str | None
    file_sha256: str | None
    acknowledgment: str | None


def _noon(d: date) -> datetime:
    return datetime.combine(d, time(12))


def _actor(party) -> str | None:
    return f"party:{party}" if party else None


# Reading -----------------------------------------------------------------------------------


def _one(conn, sql: str, **params) -> dict | None:
    row = conn.execute(text(sql), params).mappings().first()
    return dict(row) if row else None


def _all(conn, sql: str, **params) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def vendor(conn, vendor_id) -> dict:
    v = _one(
        conn,
        "SELECT v.*, p.organization_name AS name, coalesce(t.net_days, :n) AS net_days, "
        "coalesce(t.network_enrolled, false) AS network_enrolled, t.discount_pct, "
        "t.discount_days, coalesce(t.accepts_card, false) AS accepts_card, "
        "coalesce(t.card_surcharge_pct, 0) AS card_surcharge_pct FROM service.vendor v "
        "JOIN identity.party p ON p.id = v.party_id "
        "LEFT JOIN payables.vendor_terms t ON t.vendor_id = v.id WHERE v.id = :v",
        v=vendor_id,
        n=DEFAULT_NET_DAYS,
    )
    if v is None:
        raise Refused("No such vendor.")
    return v


def gm_authority(conn, on: date) -> Decimal:
    return conn.execute(
        text("SELECT amount FROM governance.standard_at(:c, :d)"), {"c": GM_AUTHORITY, "d": on}
    ).scalar_one()


def origination(conn, property_id) -> dict | None:
    return _one(conn, "SELECT * FROM payables.origination WHERE property_id = :p", p=property_id)


def terms_of(v: dict) -> treasury.Terms:
    return treasury.Terms(
        net_days=v["net_days"],
        discount_pct=v["discount_pct"],
        discount_days=v["discount_days"],
        accepts_card=v["accepts_card"],
        card_surcharge_pct=v["card_surcharge_pct"],
    )


def settings_of(o: dict | None) -> treasury.Settings:
    if o is None:
        return treasury.Settings()
    return treasury.Settings(
        cash_yield_pct=o["cash_yield_pct"],
        card_reward_pct=o["card_reward_pct"],
        card_program=o["card_program"],
    )


def plan_for(conn, b: dict, today: date, v: dict | None = None, o: dict | None = None):
    """The treasury plan for one invoice: the date it is paid and by what, and why."""
    v = v or vendor(conn, b["vendor_id"])
    o = o if o is not None else origination(conn, b["property_id"])
    return treasury.plan(
        bill_date=b["bill_date"],
        due_on=b["due_on"],
        amount=b["amount"],
        terms=terms_of(v),
        settings=settings_of(o),
        today=today,
    )


def current_bank(conn, vendor_id) -> dict | None:
    b = _one(
        conn,
        "SELECT * FROM payables.vendor_bank WHERE vendor_id = :v AND retired_at IS NULL",
        v=vendor_id,
    )
    if b:
        b.update(vault_bank.facts(conn, b["token"]) or {})
    return b


def bank_state(b: dict | None, now: datetime) -> str:
    if b is None:
        return "none"
    if b["verified_at"] is None:
        return "unverified"
    if b["usable_from"] > now:
        return "cooling"
    return "ready"


def bill(conn, bill_id) -> dict:
    b = _one(
        conn,
        "SELECT b.*, b.status::text AS status, p.organization_name AS vendor_name, "
        "v.party_id AS vendor_party, v.phone AS vendor_phone, v.email AS vendor_email "
        "FROM payables.bill b JOIN service.vendor v ON v.id = b.vendor_id "
        "JOIN identity.party p ON p.id = v.party_id WHERE b.id = :b",
        b=bill_id,
    )
    if b is None:
        raise Refused("No such bill.")
    return b


def bill_lines(conn, bill_id) -> list[dict]:
    return _all(conn, "SELECT * FROM payables.bill_line WHERE bill_id = :b ORDER BY id", b=bill_id)


def run(conn, run_id) -> dict:
    r = _one(
        conn, "SELECT r.*, r.status::text AS status FROM payables.run r WHERE r.id = :r", r=run_id
    )
    if r is None:
        raise Refused("No such payment run.")
    return r


def run_payments(conn, run_id) -> list[dict]:
    rows = _all(
        conn,
        "SELECT pay.*, p.organization_name AS vendor_name, "
        "(SELECT string_agg(b.number, ', ' ORDER BY b.number) FROM payables.payment_bill pb "
        " JOIN payables.bill b ON b.id = pb.bill_id WHERE pb.payment_id = pay.id) AS invoices, "
        "(SELECT count(*) FROM payables.payment_bill pb WHERE pb.payment_id = pay.id) AS bills "
        "FROM payables.payment pay JOIN service.vendor v ON v.id = pay.vendor_id "
        "JOIN identity.party p ON p.id = v.party_id WHERE pay.run_id = :r "
        "ORDER BY p.organization_name",
        r=run_id,
    )
    for r in rows:
        if r["bank_id"]:
            token = conn.execute(
                text("SELECT token FROM payables.vendor_bank WHERE id = :b"), {"b": r["bank_id"]}
            ).scalar()
            f = vault_bank.facts(conn, token) or {}
            r["bank_last4"] = f.get("last4")
        else:
            r["bank_last4"] = None
    return rows


def where_it_stands(conn, bill_id, today: date) -> str:
    """The answer for a vendor who calls about an invoice (D17 §11: connect them to
    accounting and confirm), in words a person can read out."""
    b = bill(conn, bill_id)
    due = f"due {b['due_on']:%B} {b['due_on'].day}"
    late = (
        " It is past due."
        if b["due_on"] < today and b["status"] in ("received", "approved", "entered")
        else ""
    )
    if b["status"] == "received":
        got = b["received_at"]
        return f"Received {got:%B} {got.day}, waiting for approval; {due}.{late}"
    if b["status"] == "approved":
        return f"Approved, waiting to be entered for payment; {due}.{late}"
    if b["status"] == "entered":
        return f"Entered and ready for the next payment request; {due}.{late}"
    if b["status"] == "held":
        return (
            f"Held: {b['held_why']} We expect to pay by {b['held_until']:%B} {b['held_until'].day}."
        )
    if b["status"] == "voided":
        return f"Voided: {b['voided_why']}"
    p = _one(
        conn,
        "SELECT pay.*, r.pay_on, r.issued_at, r.paid_on FROM payables.payment_bill pb "
        "JOIN payables.payment pay ON pay.id = pb.payment_id JOIN payables.run r "
        "ON r.id = pay.run_id WHERE pb.bill_id = :b AND pay.status NOT IN ('returned', "
        "'cancelled') ORDER BY r.requested_at DESC LIMIT 1",
        b=bill_id,
    )
    if b["status"] == "requested":
        return f"Requested for payment on {p['pay_on']:%B} {p['pay_on'].day}, waiting for approval."
    if b["status"] == "payment_approved":
        return f"Payment approved for {p['pay_on']:%B} {p['pay_on'].day}."
    how = METHOD_WORDS.get(p["method"] or "ach", "ACH")
    if b["status"] == "issued":
        return (
            f"Paid by {how} on {p['issued_at']:%B} {p['issued_at'].day}, "
            f"{_money(p['amount'])} with this payment."
        )
    return (
        f"Paid by {how} on {p['issued_at']:%B} {p['issued_at'].day} and cleared "
        f"{p['paid_on']:%B} {p['paid_on'].day}."
    )


def _money(v: Decimal) -> str:
    return f"${v:,.2f}"


# Notices to the vendor -------------------------------------------------------------------------


def _office_phone(conn, property_id) -> str:
    return (
        conn.execute(
            text("SELECT office_phone FROM inventory.property_profile WHERE entity_id = :p"),
            {"p": property_id},
        ).scalar()
        or "the community office"
    )


def _notify(
    conn,
    sender: Sender | None,
    *,
    v: dict,
    property_id,
    kind: str,
    subject: str,
    body: str,
    bill_id=None,
    payment_id=None,
) -> None:
    """Email the vendor at the address on the register and keep the words. A vendor with no
    email is recorded as not reached, so the office can call."""
    sender = sender or Sender()
    to = v.get("email")
    if to:
        outcome = sender.send("email", to, body, subject)
        status, reason = outcome.status, outcome.reason
        provider, provider_id, from_value = (
            outcome.provider,
            outcome.provider_id,
            outcome.from_value,
        )
    else:
        status, reason, provider, provider_id, from_value = (
            "suppressed",
            "No email on the vendor register; call the vendor.",
            None,
            None,
            None,
        )
    message_id = conn.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, channel, direction, purpose, "
            "to_value, from_value, subject, body, status, status_reason, provider, provider_id) "
            "VALUES (:prop, :p, 'email', 'out', 'account', :to, :fr, :sub, :b, :st, :why, :pv, "
            ":pid) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": v["party_id"],
            "to": to,
            "fr": from_value,
            "sub": subject,
            "b": body,
            "st": status,
            "why": reason,
            "pv": provider,
            "pid": provider_id,
        },
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO payables.notice (vendor_id, bill_id, payment_id, kind, message_id) "
            "VALUES (:v, :b, :p, :k, :m)"
        ),
        {"v": v["id"], "b": bill_id, "p": payment_id, "k": kind, "m": message_id},
    )


# Settings ----------------------------------------------------------------------------------


def set_origination(
    engine: Engine,
    *,
    property_id,
    rail: str,
    funding_account_id,
    odfi_routing: str | None = None,
    odfi_name: str | None = None,
    company_id: str | None = None,
    company_name: str | None = None,
    network_customer_ref: str | None = None,
    actor: str | None = None,
) -> None:
    if rail not in RAIL_WORDS:
        raise Refused("A property pays by direct ACH or through the payables network.")
    if odfi_routing and not nacha.routing_ok(odfi_routing):
        raise Refused("The bank's routing number is not right.")
    with engine.begin() as conn:
        set_context(conn, actor=actor)
        own = conn.execute(
            text(
                "SELECT 1 FROM ledger.bank_account WHERE id = :f AND entity_id = :p "
                "AND purpose = 'operating' AND closed_on IS NULL"
            ),
            {"f": funding_account_id, "p": property_id},
        ).first()
        if own is None:
            raise Refused("Pay from an open operating account of this property.")
        conn.execute(
            text(
                "INSERT INTO payables.origination (property_id, rail, funding_account_id, "
                "odfi_routing, odfi_name, company_id, company_name, network_customer_ref) "
                "VALUES (:p, :r, :f, :or, :on, :ci, :cn, :nc) ON CONFLICT (property_id) DO "
                "UPDATE SET rail = :r, funding_account_id = :f, odfi_routing = :or, "
                "odfi_name = :on, company_id = :ci, company_name = :cn, "
                "network_customer_ref = :nc, updated_at = clock_timestamp()"
            ),
            {
                "p": property_id,
                "r": rail,
                "f": funding_account_id,
                "or": odfi_routing,
                "on": odfi_name,
                "ci": company_id,
                "cn": company_name,
                "nc": network_customer_ref,
            },
        )


def set_terms(
    engine: Engine,
    vendor_id,
    *,
    net_days: int,
    network_enrolled: bool,
    discount_pct: Decimal | None = None,
    discount_days: int | None = None,
    accepts_card: bool = False,
    card_surcharge_pct: Decimal = Decimal("0"),
    actor=None,
) -> None:
    if not 0 <= net_days <= 90:
        raise Refused("Terms run from 0 to 90 days.")
    if (discount_pct is None) != (discount_days is None):
        raise Refused("An early-pay discount has both a percent and a number of days.")
    if discount_pct is not None and not 0 < discount_pct < 10:
        raise Refused("An early-pay discount is above 0% and below 10%.")
    if discount_days is not None and not 0 <= discount_days < net_days:
        raise Refused("The discount days fall inside the terms.")
    if not 0 <= card_surcharge_pct < 10:
        raise Refused("A card surcharge is from 0% to below 10%.")
    with engine.begin() as conn:
        set_context(conn, actor=actor)
        conn.execute(
            text(
                "INSERT INTO payables.vendor_terms (vendor_id, net_days, network_enrolled, "
                "discount_pct, discount_days, accepts_card, card_surcharge_pct) "
                "VALUES (:v, :n, :e, :dp, :dd, :ac, :cs) ON CONFLICT (vendor_id) DO UPDATE "
                "SET net_days = :n, network_enrolled = :e, discount_pct = :dp, "
                "discount_days = :dd, accepts_card = :ac, card_surcharge_pct = :cs, "
                "updated_at = clock_timestamp()"
            ),
            {
                "v": vendor_id,
                "n": net_days,
                "e": network_enrolled,
                "dp": discount_pct,
                "dd": discount_days,
                "ac": accepts_card,
                "cs": card_surcharge_pct,
            },
        )


def set_treasury(
    engine: Engine,
    property_id,
    *,
    cash_yield_pct: Decimal,
    card_reward_pct: Decimal,
    actor=None,
) -> None:
    """What the property's cash earns and what a card would return. The card program itself
    is not set here: it follows the Principal's authorization of a card program."""
    if not 0 <= cash_yield_pct < 25:
        raise Refused("The cash yield is from 0% to below 25%.")
    if not 0 <= card_reward_pct < 10:
        raise Refused("The card reward is from 0% to below 10%.")
    with engine.begin() as conn:
        set_context(conn, actor=actor)
        n = conn.execute(
            text(
                "UPDATE payables.origination SET cash_yield_pct = :y, card_reward_pct = :c, "
                "updated_at = clock_timestamp() WHERE property_id = :p"
            ),
            {"y": cash_yield_pct, "c": card_reward_pct, "p": property_id},
        ).rowcount
        if not n:
            raise Refused("Set how this property pays its vendors first.")


# Vendor bank accounts -----------------------------------------------------------------------

SOURCES = {
    "vendor_form": "The vendor's signed form",
    "phone": "By phone",
    "email": "By email",
    "letter": "By letter",
    "portal": "The vendor portal",
}


def add_bank(
    engine: Engine,
    *,
    vendor_id,
    property_id,
    routing: str,
    account: str,
    account_type: str,
    holder_name: str,
    source: str,
    by_party,
    sender: Sender | None = None,
) -> uuid.UUID:
    """Put a vendor's bank account on file, replacing the one there. It cannot be paid until a
    second person verifies it by calling the vendor at the number on the register. The vendor
    is told at the email on the register, so a change it did not ask for is caught."""
    if source not in SOURCES:
        raise Refused("Say how the account details arrived.")
    with engine.connect() as c:
        v = vendor(c, vendor_id)
    token = vault_bank.tokenize(
        engine,
        party_id=v["party_id"],
        routing=routing,
        account=account,
        account_type=account_type,
        holder_name=holder_name,
    )
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        old = conn.execute(
            text(
                "UPDATE payables.vendor_bank SET retired_at = clock_timestamp(), "
                "retired_why = 'Replaced by a new account' WHERE vendor_id = :v "
                "AND retired_at IS NULL RETURNING token"
            ),
            {"v": vendor_id},
        ).scalar()
        new = conn.execute(
            text(
                "INSERT INTO payables.vendor_bank (vendor_id, token, source, added_by_party) "
                "VALUES (:v, :t, :s, :b) RETURNING id"
            ),
            {"v": vendor_id, "t": token, "s": source, "b": by_party},
        ).scalar_one()
        f = vault_bank.facts(conn, token)
        _notify(
            conn,
            sender,
            v=v,
            property_id=property_id,
            kind="bank_added",
            subject="A bank account was added for your payments",
            body=(
                f"Hello {v['name']},\n\nWe have put a bank account ending {f['last4']} on file "
                f"for your payments. Before we use it, a member of our team will call you at "
                f"{v['phone'] or 'the number we have for you'} to confirm it.\n\nIf you did not "
                f"ask for this change, please call us at {_office_phone(conn, property_id)} "
                f"right away."
            ),
        )
    if old:
        vault_bank.remove(engine, old, "replaced by a new account")
    return new


def verify_bank(engine: Engine, bank_id, *, by_party, note: str, now: datetime) -> None:
    """Record the call that confirmed the account. The number called is the one already on
    the vendor register; a person other than the one who entered the account makes it."""
    note = (note or "").strip()
    if len(note) < 3:
        raise Refused("Say who confirmed the account on the call.")
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        b = _one(conn, "SELECT * FROM payables.vendor_bank WHERE id = :b FOR UPDATE", b=bank_id)
        if b is None or b["retired_at"] is not None:
            raise Refused("That bank account is no longer on file.")
        if b["verified_at"] is not None:
            raise Refused("That account is already verified.")
        if b["added_by_party"] == by_party:
            raise Refused("Someone other than the person who entered the account verifies it.")
        v = vendor(conn, b["vendor_id"])
        if not v["phone"]:
            raise Refused(
                "The vendor register has no phone number to call. Add it from a source you "
                "already trust, not from the request."
            )
        conn.execute(
            text(
                "UPDATE payables.vendor_bank SET verified_by_party = :p, verified_at = :n, "
                "verified_phone = :ph, verify_note = :w, usable_from = :u WHERE id = :b"
            ),
            {
                "p": by_party,
                "n": now,
                "ph": v["phone"],
                "w": note,
                "u": now + COOLING,
                "b": bank_id,
            },
        )


# 1 to 3. The invoice ----------------------------------------------------------------------


def receive_invoice(
    engine: Engine,
    *,
    property_id,
    vendor_id,
    number: str,
    bill_date: date,
    received_on: date,
    amount: Decimal,
    by_party,
    memo: str | None = None,
    sender: Sender | None = None,
) -> uuid.UUID:
    """Stage 1. Log the invoice and acknowledge it to the vendor."""
    number = (number or "").strip()
    if not number:
        raise Refused("An invoice has the vendor's invoice number.")
    if amount is None or amount <= 0:
        raise Refused("An invoice has an amount above zero.")
    if received_on < bill_date:
        raise Refused("An invoice is received on or after its date.")
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        v = vendor(conn, vendor_id)
        if v["retired_at"] is not None:
            raise Refused("That vendor is retired.")
        if conn.execute(
            text("SELECT 1 FROM payables.bill WHERE vendor_id = :v AND number = :n"),
            {"v": vendor_id, "n": number},
        ).first():
            raise Refused(f"Invoice {number} from {v['name']} is already received.")
        due = bill_date + timedelta(days=v["net_days"])
        bill_id = conn.execute(
            text(
                "INSERT INTO payables.bill (property_id, vendor_id, number, bill_date, "
                "received_on, due_on, amount, memo, received_by_party, acknowledged_at) "
                "VALUES (:p, :v, :n, :d, :r, :due, :a, :m, :b, clock_timestamp()) RETURNING id"
            ),
            {
                "p": property_id,
                "v": vendor_id,
                "n": number,
                "d": bill_date,
                "r": received_on,
                "due": due,
                "a": amount,
                "m": (memo or "").strip() or None,
                "b": by_party,
            },
        ).scalar_one()
        _notify(
            conn,
            sender,
            v=v,
            property_id=property_id,
            bill_id=bill_id,
            kind="acknowledged",
            subject=f"We received invoice {number}",
            body=(
                f"Hello {v['name']},\n\nThank you. We received invoice {number} for "
                f"{_money(amount)}. It is due {due:%B} {due.day}, and we will pay it by then. "
                f"If anything changes we will tell you before the date, not after."
            ),
        )
    return bill_id


def approve_invoice(engine: Engine, bill_id, *, by_party, is_principal: bool, today: date) -> str:
    """Stage 2. Returns the basis of the approval in words."""
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        b = bill(conn, bill_id)
        if b["status"] != "received":
            raise Refused("Only an invoice just received can be approved.")
        if b["received_by_party"] == by_party:
            raise Refused("Someone other than the person who received the invoice approves it.")
        limit = gm_authority(conn, today)
        if b["amount"] > limit and not is_principal:
            raise Refused(
                f"This invoice is above the General Manager's authority of {_money(limit)}; "
                f"the Principal approves it (D17 §11)."
            )
        basis = (
            f"Above {_money(limit)}: approved by the Principal (D17 §11)"
            if b["amount"] > limit
            else f"Within the General Manager's authority of {_money(limit)} (D02 §06)"
        )
        conn.execute(
            text(
                "UPDATE payables.bill SET status = 'approved', approved_by_party = :p, "
                "approved_at = clock_timestamp(), approval_basis = :w WHERE id = :b"
            ),
            {"p": by_party, "w": basis, "b": bill_id},
        )
    return basis


def enter_invoice(engine: Engine, bill_id, *, lines: list[Line], by_party) -> int:
    """Stage 3. Code the approved invoice to the books and post it. A purchase order invoice
    is coded by its order: purchase orders post it, and `lines` is not used."""
    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=_actor(by_party))
        b = bill(conn, bill_id)
        if b["status"] != "approved":
            raise Refused("Only an approved invoice can be entered.")
        if b["po_invoice_id"] is not None:
            from upp.supply.orders import enter_invoice as enter_po_invoice

            tx = enter_po_invoice(s, b["po_invoice_id"])
            conn.execute(
                text(
                    "INSERT INTO payables.bill_line (bill_id, account_name, description, amount) "
                    "VALUES (:b, 'Received not invoiced', :d, :a)"
                ),
                {"b": bill_id, "d": b["memo"], "a": b["amount"]},
            )
            conn.execute(
                text(
                    "UPDATE payables.bill SET status = 'entered', entered_by_party = :p, "
                    "entered_at = clock_timestamp(), posted_tx = :t WHERE id = :b"
                ),
                {"p": by_party, "t": tx, "b": bill_id},
            )
            return tx
        if not lines or any(ln.amount <= 0 or ln.account not in CODING for ln in lines):
            raise Refused("Each line has an account and an amount above zero.")
        total = sum((ln.amount for ln in lines), Decimal("0"))
        if total != b["amount"]:
            raise Refused(
                f"The lines come to {_money(total)}; the invoice is {_money(b['amount'])}."
            )
        for ln in lines:
            conn.execute(
                text(
                    "INSERT INTO payables.bill_line (bill_id, account_name, description, amount) "
                    "VALUES (:b, :a, :d, :m)"
                ),
                {"b": bill_id, "a": ln.account, "d": ln.description, "m": ln.amount},
            )
        books = use_books(s, b["property_id"])
        spread = [_spread(ln) for ln in lines]
        for ln in lines:
            ensure_account(s, books, ln.account)
        if any(spread):
            ensure_account(s, books, PREPAID)
        t = draft(
            s,
            JournalEntry,
            books[PAYABLE],
            [
                (books[PREPAID if sp else ln.account], ln.amount)
                for ln, sp in zip(lines, spread, strict=True)
            ],
            narration=f"Invoice {b['number']} from {b['vendor_name']}",
            when=_noon(b["bill_date"]),
            credited=True,
        )
        for ln, sp in zip(lines, spread, strict=True):
            if sp:
                conn.execute(
                    text(
                        "INSERT INTO payables.prepaid (bill_id, property_id, account_name, "
                        "description, total, service) VALUES (:b, :p, :a, :d, :t, "
                        "daterange(:f, :u, '[]'))"
                    ),
                    {
                        "b": bill_id,
                        "p": b["property_id"],
                        "a": ln.account,
                        "d": ln.description,
                        "t": ln.amount,
                        "f": ln.service_from,
                        "u": ln.service_to,
                    },
                )
        record_context(
            s, t.id, "payables", property_id=b["property_id"], party_id=b["vendor_party"]
        )
        t.post(s)
        conn.execute(
            text(
                "UPDATE payables.bill SET status = 'entered', entered_by_party = :p, "
                "entered_at = clock_timestamp(), posted_tx = :t WHERE id = :b"
            ),
            {"p": by_party, "t": t.id, "b": bill_id},
        )
        return t.id


def bill_from_po_invoice(
    conn: Connection, vendor_invoice_id, *, received_by=None
) -> uuid.UUID | None:
    """A purchase order invoice that matched three ways, or whose difference a manager
    accepted, is received here at stage 1 with the match as its evidence, and goes through
    approval and entry like any other invoice. Its entry is posted by purchase orders
    (upp.supply.orders.enter_invoice): Received not invoiced debited, Vendor payables
    credited. Called by purchase orders when the invoice is recorded or accepted."""
    inv = _one(
        conn,
        "SELECT i.id, i.invoice_number, i.invoice_date, i.received_on, i.amount, i.match, "
        "i.accepted_at, o.property_id, o.requested_by, o.vendor_id, o.number AS po_number, "
        "coalesce(t.net_days, :n) AS net_days FROM supply.vendor_invoice i "
        "JOIN supply.purchase_order o ON o.id = i.po_id "
        "LEFT JOIN payables.vendor_terms t ON t.vendor_id = o.vendor_id WHERE i.id = :i",
        i=vendor_invoice_id,
        n=DEFAULT_NET_DAYS,
    )
    if inv is None:
        raise Refused("No such purchase order invoice.")
    if inv["match"] != "matched" and inv["accepted_at"] is None:
        raise Refused("An invoice with a difference is billed once a manager accepts it.")
    if inv["amount"] == 0:
        return None  # a zero invoice has nothing to pay and is not billed
    received_by = received_by or inv["requested_by"]
    if received_by is None:
        raise Refused("Say who received the invoice.")
    bill_id = conn.execute(
        text(
            "INSERT INTO payables.bill (property_id, vendor_id, number, bill_date, received_on, "
            "due_on, amount, po_invoice_id, memo, received_by_party, acknowledged_at) VALUES "
            "(:p, :v, :n, :d, :r, :due, :a, :i, :m, :by, clock_timestamp()) RETURNING id"
        ),
        {
            "p": inv["property_id"],
            "v": inv["vendor_id"],
            "n": inv["invoice_number"],
            "d": inv["invoice_date"],
            "r": inv["received_on"] or inv["invoice_date"],
            "due": inv["invoice_date"] + timedelta(days=inv["net_days"]),
            "a": inv["amount"],
            "i": vendor_invoice_id,
            "m": f"Purchase order {inv['po_number']}, "
            + ("three-way matched" if inv["match"] == "matched" else "difference accepted"),
            "by": received_by,
        },
    ).scalar_one()
    return bill_id


def hold_bill(
    engine: Engine,
    bill_id,
    *,
    why: str,
    until: date,
    by_party,
    today: date,
    sender: Sender | None = None,
) -> None:
    """Hold an invoice that will not be paid on time, and tell the vendor why and when."""
    why = (why or "").strip()
    if len(why) < 5:
        raise Refused("Say why the payment is delayed, in words the vendor will read.")
    if until < today:
        raise Refused("The new date is today or later.")
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        b = bill(conn, bill_id)
        if b["status"] not in ("received", "approved", "entered", "held"):
            raise Refused("Only an invoice not yet requested for payment can be held.")
        conn.execute(
            text(
                "UPDATE payables.bill SET held_from = CASE WHEN status = 'held' THEN held_from "
                "ELSE status END, status = 'held', held_why = :w, held_until = :u WHERE id = :b"
            ),
            {"w": why, "u": until, "b": bill_id},
        )
        v = vendor(conn, b["vendor_id"])
        _notify(
            conn,
            sender,
            v=v,
            property_id=b["property_id"],
            bill_id=bill_id,
            kind="delayed",
            subject=f"Invoice {b['number']}: a new payment date",
            body=(
                f"Hello {v['name']},\n\nWe will not pay invoice {b['number']} for "
                f"{_money(b['amount'])} by {b['due_on']:%B} {b['due_on'].day} as agreed, and "
                f"we want you to hear it from us first. {why}\n\nWe will pay it by "
                f"{until:%B} {until.day}. If you have any question, call us at "
                f"{_office_phone(conn, b['property_id'])}."
            ),
        )


def release_hold(engine: Engine, bill_id, *, by_party) -> None:
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        b = bill(conn, bill_id)
        if b["status"] != "held":
            raise Refused("That invoice is not held.")
        conn.execute(
            text(
                "UPDATE payables.bill SET status = held_from, held_from = NULL, held_why = NULL, "
                "held_until = NULL WHERE id = :b"
            ),
            {"b": bill_id},
        )


def void_bill(engine: Engine, bill_id, *, why: str, by_party, today: date) -> None:
    """Void an invoice not yet requested for payment. An entered one is reversed in the books."""
    why = (why or "").strip()
    if len(why) < 3:
        raise Refused("Say why the invoice is voided.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=_actor(by_party))
        b = bill(conn, bill_id)
        if b["status"] not in ("received", "approved", "entered", "held"):
            raise Refused("Only an invoice not yet requested for payment can be voided.")
        if b["po_invoice_id"] is not None:
            raise Refused("A purchase order invoice is corrected on its order, not voided here.")
        if b["posted_tx"]:
            books = use_books(s, b["property_id"])
            lines = bill_lines(conn, bill_id)
            spread = (
                conn.execute(
                    text(
                        "SELECT p.account_name, p.total, (SELECT count(*) FROM "
                        "payables.prepaid_posting x WHERE x.prepaid_id = p.id) AS amortized "
                        "FROM payables.prepaid p WHERE p.bill_id = :b"
                    ),
                    {"b": bill_id},
                )
                .mappings()
                .all()
            )
            if any(r["amortized"] for r in spread):
                raise Refused(
                    "Part of this invoice's prepaid service is already expensed: ask the "
                    "vendor for a credit memo rather than voiding it."
                )
            # Each prepaid row came from one line; lines carry no service dates, so a prepaid
            # row is matched to one line of the same account and amount, never to two.
            unmatched = Counter((r["account_name"], r["total"]) for r in spread)
            reversal = []
            for ln in lines:
                key = (ln["account_name"], ln["amount"])
                if unmatched[key]:
                    unmatched[key] -= 1
                    reversal.append((books[PREPAID], ln["amount"]))
                else:
                    reversal.append((books[ln["account_name"]], ln["amount"]))
            t = draft(
                s,
                JournalEntry,
                books[PAYABLE],
                reversal,
                narration=f"Invoice {b['number']} from {b['vendor_name']} voided",
                when=_noon(today),
                credited=False,
            )
            record_context(
                s, t.id, "payables", property_id=b["property_id"], party_id=b["vendor_party"]
            )
            t.post(s)
        conn.execute(
            text(
                "UPDATE payables.bill SET status = 'voided', voided_why = :w, held_from = NULL "
                "WHERE id = :b"
            ),
            {"w": why, "b": bill_id},
        )


# 4 to 7. Paying ---------------------------------------------------------------------------


def candidates(conn, property_id, pay_on: date, rail: str, now: datetime) -> list[dict]:
    """Entered invoices whose treasury date falls on or before `pay_on` (decision 0067),
    grouped by vendor, each vendor with what stops it from being paid, if anything. Each
    invoice carries its plan and the discount a payment settling on `pay_on` earns."""
    rows = _all(
        conn,
        "SELECT b.*, b.status::text AS status, p.organization_name AS vendor_name "
        "FROM payables.bill b JOIN service.vendor v ON v.id = b.vendor_id "
        "JOIN identity.party p ON p.id = v.party_id WHERE b.property_id = :p "
        "AND b.status = 'entered' ORDER BY p.organization_name, b.due_on",
        p=property_id,
    )
    o = origination(conn, property_id)
    settings = settings_of(o)
    vendors: dict = {}
    out: dict = {}
    for b in rows:
        v = vendors.get(b["vendor_id"]) or vendors.setdefault(
            b["vendor_id"], vendor(conn, b["vendor_id"])
        )
        b["plan"] = plan_for(conn, b, now.date(), v, o)
        if b["plan"].pay_on > pay_on:
            continue
        b["discount"] = treasury.discount_if_paid(
            bill_date=b["bill_date"],
            amount=b["amount"],
            terms=terms_of(v),
            settings=settings,
            pay_on=pay_on,
        )
        g = out.get(b["vendor_id"])
        if g is None:
            bank = current_bank(conn, b["vendor_id"])
            state = bank_state(bank, now)
            stop = None
            if not v["w9_on_file"]:
                stop = "No W-9 on file"
            elif rail == "ach" and state == "none":
                stop = "No bank account on file"
            elif rail == "ach" and state == "unverified":
                stop = "Bank account not yet verified by a call"
            elif rail == "ach" and state == "cooling":
                stop = (
                    f"New bank account usable from {bank['usable_from']:%B} "
                    f"{bank['usable_from'].day}"
                )
            g = out[b["vendor_id"]] = {
                "vendor_id": b["vendor_id"],
                "vendor_name": b["vendor_name"],
                "bank": bank,
                "network_enrolled": v["network_enrolled"],
                "stop": stop,
                "bills": [],
                "total": Decimal("0"),
                "discount": Decimal("0"),
            }
        g["bills"].append(b)
        g["total"] += b["amount"] - b["discount"]
        g["discount"] += b["discount"]
    return list(out.values())


def request_payment(
    engine: Engine, *, property_id, pay_on: date, by_party, now: datetime
) -> uuid.UUID:
    """Stage 4. Gather the entered invoices that can be paid into a request for payment."""
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        o = origination(conn, property_id)
        if o is None:
            raise Refused("Set how this property pays its vendors first.")
        groups = [g for g in candidates(conn, property_id, pay_on, o["rail"], now) if not g["stop"]]
        if not groups:
            raise Refused("No entered invoice is ready to pay in this window.")
        run_id = conn.execute(
            text(
                "INSERT INTO payables.run (property_id, rail, pay_on, requested_by_party) "
                "VALUES (:p, :r, :d, :b) RETURNING id"
            ),
            {"p": property_id, "r": o["rail"], "d": pay_on, "b": by_party},
        ).scalar_one()
        for g in groups:
            pay_id = conn.execute(
                text(
                    "INSERT INTO payables.payment (run_id, vendor_id, bank_id, amount) "
                    "VALUES (:r, :v, :b, :a) RETURNING id"
                ),
                {
                    "r": run_id,
                    "v": g["vendor_id"],
                    "b": g["bank"]["id"] if o["rail"] == "ach" else None,
                    "a": g["total"],
                },
            ).scalar_one()
            for b in g["bills"]:
                conn.execute(
                    text(
                        "INSERT INTO payables.payment_bill (payment_id, bill_id, amount, "
                        "discount) VALUES (:p, :b, :a, :d)"
                    ),
                    {"p": pay_id, "b": b["id"], "a": b["amount"], "d": b["discount"]},
                )
        _bills_to(conn, run_id, "requested", "entered")
    return run_id


def _payment_discount(conn, payment_id) -> Decimal:
    return conn.execute(
        text("SELECT coalesce(sum(discount), 0) FROM payables.payment_bill WHERE payment_id = :p"),
        {"p": payment_id},
    ).scalar_one()


def _run_bills(conn, run_id) -> list[uuid.UUID]:
    return list(
        conn.execute(
            text(
                "SELECT pb.bill_id FROM payables.payment_bill pb JOIN payables.payment p "
                "ON p.id = pb.payment_id WHERE p.run_id = :r AND p.status <> 'returned'"
            ),
            {"r": run_id},
        ).scalars()
    )


def _bills_to(conn, run_id, status: str, current: str, paid: bool = False) -> None:
    for b in _run_bills(conn, run_id):
        conn.execute(
            text(
                "UPDATE payables.bill SET status = CAST(:s AS payables.bill_status)"
                + (", paid_at = clock_timestamp()" if paid else "")
                + " WHERE id = :b AND status = CAST(:c AS payables.bill_status)"
            ),
            {"s": status, "c": current, "b": b},
        )


def _ready_banks(conn, run_id, now: datetime) -> None:
    for p in run_payments(conn, run_id):
        if p["status"] == "cancelled" or p["bank_id"] is None:
            continue
        bnk = _one(conn, "SELECT * FROM payables.vendor_bank WHERE id = :b", b=p["bank_id"])
        if bnk["retired_at"] is not None or bank_state(bnk, now) != "ready":
            raise Refused(
                f"The bank account for {p['vendor_name']} changed after payment was requested. "
                f"Cancel the request and make it again."
            )


def approve_payment(engine: Engine, run_id, *, by_party, now: datetime) -> None:
    """Stage 5. A second person approves the request for payment."""
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        r = run(conn, run_id)
        if r["status"] != "requested":
            raise Refused("Only a request for payment waiting for approval can be approved.")
        if r["requested_by_party"] == by_party:
            raise Refused("Someone other than the person who requested payment approves it.")
        _ready_banks(conn, run_id, now)
        conn.execute(
            text(
                "UPDATE payables.run SET status = 'approved', approved_by_party = :p, "
                "approved_at = clock_timestamp() WHERE id = :r"
            ),
            {"p": by_party, "r": run_id},
        )
        _bills_to(conn, run_id, "payment_approved", "requested")


def cancel_run(engine: Engine, run_id, *, why: str, by_party) -> None:
    why = (why or "").strip()
    if len(why) < 3:
        raise Refused("Say why the request is cancelled.")
    with engine.begin() as conn:
        set_context(conn, actor=_actor(by_party))
        r = run(conn, run_id)
        if r["status"] not in ("requested", "approved"):
            raise Refused("Only a request for payment not yet issued can be cancelled.")
        for b in _run_bills(conn, run_id):
            conn.execute(
                text("UPDATE payables.bill SET status = 'entered' WHERE id = :b"), {"b": b}
            )
        conn.execute(
            text("UPDATE payables.payment SET status = 'cancelled' WHERE run_id = :r"),
            {"r": run_id},
        )
        conn.execute(
            text("UPDATE payables.run SET status = 'cancelled', cancelled_why = :w WHERE id = :r"),
            {"w": why, "r": run_id},
        )


def _ach_credits(engine: Engine, conn, run_id, payments: list[dict]) -> list[nacha.Credit]:
    credits = []
    for p in payments:
        b = _one(conn, "SELECT * FROM payables.vendor_bank WHERE id = :b", b=p["bank_id"])
        f = vault_bank.facts(conn, b["token"])
        numbers = [
            n
            for (n,) in conn.execute(
                text(
                    "SELECT b.number FROM payables.payment_bill pb JOIN payables.bill b "
                    "ON b.id = pb.bill_id WHERE pb.payment_id = :p ORDER BY b.number"
                ),
                {"p": p["id"]},
            )
        ]
        account = vault_bank.open_account(engine, b["token"], f"ACH file for run {run_id}")
        credits.append(
            nacha.Credit(
                routing=f["routing"],
                account=account,
                account_type=f["account_type"],
                amount=p["amount"],
                name=p["vendor_name"],
                vendor_ref=str(p["vendor_id"]).replace("-", "")[:15],
                remittance=nacha.remittance_line(numbers),
            )
        )
    return credits


def _ach_origin(o: dict) -> nacha.Origin:
    if not (o["odfi_routing"] and o["company_id"] and o["company_name"]):
        raise Refused(
            "Direct ACH needs the originating bank's routing number, the company "
            "identification it assigned and the company name."
        )
    return nacha.Origin(o["odfi_routing"], o["odfi_name"] or "", o["company_id"], o["company_name"])


def ach_file(engine: Engine, run_id) -> str:
    """Build an issued run's Nacha file again, from the vault, and prove it is the file that
    was sent by its SHA-256."""
    with engine.begin() as conn:
        r = run(conn, run_id)
        if r["rail"] != "ach" or r["issued_at"] is None:
            raise Refused("Only an issued direct ACH payment has a file.")
        o = origination(conn, r["property_id"])
        payments = [p for p in run_payments(conn, run_id) if p["trace_number"] is not None]
        body, _ = nacha.build(
            _ach_origin(o),
            _ach_credits(engine, conn, run_id, payments),
            effective=r["pay_on"],
            created=r["issued_at"],
            file_id_modifier=r["file_id_modifier"],
        )
    if nacha.sha256(body) != r["file_sha256"]:
        raise Refused("The file built from the vault does not match the file sent.")
    return body


def issue_payment(
    engine: Engine,
    run_id,
    *,
    by_party,
    now: datetime,
    odfi: OdfiLink | None = None,
    network: NetworkLink | None = None,
    sender: Sender | None = None,
) -> Issued:
    """Stage 6. Send the approved payments to the bank or the network; the books move each
    payment from Vendor payables to in transit; each vendor gets its remittance advice."""
    odfi = odfi or SimulatedOdfi()
    network = network or SimulatedNetwork()
    now = now.replace(second=0, microsecond=0)
    body = sha = ack = None
    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=_actor(by_party))
        r = _one(
            conn,
            "SELECT *, status::text AS status FROM payables.run WHERE id = :r FOR UPDATE",
            r=run_id,
        )
        if r is None or r["status"] != "approved":
            raise Refused("Only an approved payment can be issued.")
        o = origination(conn, r["property_id"])
        payments = [p for p in run_payments(conn, run_id) if p["status"] == "pending"]
        if r["rail"] == "ach":
            _ready_banks(conn, run_id, now)
            modifier = chr(
                ord("A")
                + conn.execute(
                    text(
                        "SELECT count(*) FROM payables.run WHERE property_id = :p "
                        "AND rail = 'ach' AND issued_at::date = :d"
                    ),
                    {"p": r["property_id"], "d": now.date()},
                ).scalar_one()
                % 26
            )
            body, traces = nacha.build(
                _ach_origin(o),
                _ach_credits(engine, conn, run_id, payments),
                effective=r["pay_on"],
                created=now,
                file_id_modifier=modifier,
            )
            sha = nacha.sha256(body)
            ack = odfi.submit(body, sha)
            for p, trace in zip(payments, traces, strict=True):
                conn.execute(
                    text(
                        "UPDATE payables.payment SET method = 'ach', trace_number = :t, "
                        "provider_ref = :a, status = 'issued' WHERE id = :p"
                    ),
                    {"t": trace, "a": ack, "p": p["id"]},
                )
                p["method"] = "ach"
            conn.execute(
                text(
                    "UPDATE payables.run SET file_sha256 = :h, file_id_modifier = :m, "
                    "acknowledgment = :a WHERE id = :r"
                ),
                {"h": sha, "m": modifier, "a": ack, "r": run_id},
            )
        else:
            sent = []
            for p in payments:
                v = vendor(conn, p["vendor_id"])
                sent.append(
                    NetworkPayment(
                        payment_id=str(p["id"]),
                        vendor_name=p["vendor_name"],
                        vendor_ref=str(p["vendor_id"]),
                        enrolled=v["network_enrolled"],
                        amount=p["amount"],
                        invoices=tuple((p["invoices"] or "").split(", ")),
                    )
                )
            results = {x.payment_id: x for x in network.submit(str(run_id), sent)}
            for p in payments:
                res = results[str(p["id"])]
                conn.execute(
                    text(
                        "UPDATE payables.payment SET method = :m, provider_ref = :ref, "
                        "status = 'issued' WHERE id = :p"
                    ),
                    {"m": res.method, "ref": res.provider_ref, "p": p["id"]},
                )
                p["method"] = res.method
        books = use_books(s, r["property_id"])
        ensure_account(s, books, IN_TRANSIT)
        for p in payments:
            v = vendor(conn, p["vendor_id"])
            lines = [(books[IN_TRANSIT], p["amount"])]
            disc = _payment_discount(conn, p["id"])
            if disc:
                lines.append((ensure_account(s, books, DISCOUNTS), disc))
            t = draft(
                s,
                JournalEntry,
                books[PAYABLE],
                lines,
                narration=f"Payment to {p['vendor_name']}: {p['invoices']}",
                when=_at_property(conn, r["property_id"], now),
                credited=False,
            )
            record_context(
                s, t.id, "payables", property_id=r["property_id"], party_id=v["party_id"]
            )
            t.post(s)
            conn.execute(
                text("UPDATE payables.payment SET issue_tx = :t WHERE id = :p"),
                {"t": t.id, "p": p["id"]},
            )
            lines = _all(
                conn,
                "SELECT b.number, b.bill_date, pb.amount, pb.discount "
                "FROM payables.payment_bill pb "
                "JOIN payables.bill b ON b.id = pb.bill_id WHERE pb.payment_id = :p "
                "ORDER BY b.number",
                p=p["id"],
            )
            listed = "\n".join(
                f"  Invoice {x['number']} of {x['bill_date']:%B} {x['bill_date'].day}: "
                f"{_money(x['amount'])}"
                + (
                    f", less the early-pay discount of {_money(x['discount'])}"
                    if x["discount"]
                    else ""
                )
                for x in lines
            )
            how = METHOD_WORDS[p["method"]]
            _notify(
                conn,
                sender,
                v=v,
                property_id=r["property_id"],
                payment_id=p["id"],
                kind="remittance",
                subject=f"Payment of {_money(p['amount'])} is on its way",
                body=(
                    f"Hello {v['name']},\n\nWe have sent {_money(p['amount'])} by {how}"
                    + (f" to your account ending {p['bank_last4']}" if p["bank_last4"] else "")
                    + f", for {r['pay_on']:%B} {r['pay_on'].day}. It pays:\n{listed}\n\n"
                    "Thank you for your work with us."
                ),
            )
        _bills_to(conn, run_id, "issued", "payment_approved")
        conn.execute(
            text(
                "UPDATE payables.run SET status = 'issued', issued_by_party = :p, "
                "issued_at = :n WHERE id = :r"
            ),
            {"p": by_party, "n": now, "r": run_id},
        )
    return Issued(run_id, body, sha, ack)


def _funding_account(s, conn, property_id) -> Account:
    o = origination(conn, property_id)
    ledger_account = conn.execute(
        text("SELECT ledger_account_id FROM ledger.bank_account WHERE id = :b"),
        {"b": o["funding_account_id"]},
    ).scalar_one()
    return s.get(Account, ledger_account)


def _at_property(conn: Connection, property_id, moment: datetime) -> datetime:
    """A moment as the property's wall clock, naive (as the ledger stores dates). Payments are
    timed in UTC; the books and the people who mark them paid read the property's day, so an
    evening payment on the last day of a month belongs to that month."""
    zone = conn.execute(
        text("SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p"),
        {"p": property_id},
    ).scalar()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(ZoneInfo(zone or "UTC")).replace(tzinfo=None)


def mark_paid(engine: Engine, run_id, *, on: date, by_party=None) -> int:
    """Stage 7. The bank or network took the money: in transit debited, the funding account
    credited, in one posting for the run, as it appears on the bank statement; every invoice
    in it is marked paid."""
    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=_actor(by_party))
        r = run(conn, run_id)
        if r["status"] != "issued":
            raise Refused("Only an issued payment can be marked paid.")
        if on < _at_property(conn, r["property_id"], r["issued_at"]).date():
            raise Refused("A payment is paid on or after the day it was issued.")
        total = conn.execute(
            text(
                "SELECT coalesce(sum(amount), 0) FROM payables.payment WHERE run_id = :r "
                "AND status = 'issued'"
            ),
            {"r": run_id},
        ).scalar_one()
        books = use_books(s, r["property_id"])
        ensure_account(s, books, IN_TRANSIT)
        t = draft(
            s,
            JournalEntry,
            books[IN_TRANSIT],
            [(_funding_account(s, conn, r["property_id"]), total)],
            narration=f"Vendor payments of {r['pay_on']:%B} {r['pay_on'].day} "
            f"({RAIL_WORDS[r['rail']]})",
            when=_noon(on),
            credited=False,
        )
        record_context(s, t.id, "payables", property_id=r["property_id"])
        t.post(s)
        conn.execute(
            text(
                "UPDATE payables.payment SET status = 'paid' WHERE run_id = :r "
                "AND status = 'issued'"
            ),
            {"r": run_id},
        )
        _bills_to(conn, run_id, "paid", "issued", paid=True)
        conn.execute(
            text(
                "UPDATE payables.run SET status = 'paid', paid_on = :d, funding_tx = :t "
                "WHERE id = :r"
            ),
            {"d": on, "t": t.id, "r": run_id},
        )
        return t.id


def return_payment(
    engine: Engine,
    payment_id,
    *,
    code: str,
    on: date,
    by_party=None,
    sender: Sender | None = None,
    run_id=None,
) -> None:
    """The vendor's bank sent a payment back. Its invoices return to stage 3 (entered), the
    books put the amount back in Vendor payables, the vendor is told, and a closed or invalid
    account is retired so it is not paid again."""
    if code not in RETURN_CODES:
        raise Refused("That is not a return reason the platform knows.")
    retire_token = None
    with unit_of_work(engine) as s:
        conn = s.connection()
        set_context(conn, actor=_actor(by_party))
        p = _one(conn, "SELECT * FROM payables.payment WHERE id = :p FOR UPDATE", p=payment_id)
        if p is None or (run_id is not None and p["run_id"] != run_id):
            raise Refused("That payment is not part of this payment request.")
        if p["status"] not in ("issued", "paid"):
            raise Refused("Only a payment that was issued can come back.")
        r = run(conn, p["run_id"])
        v = vendor(conn, p["vendor_id"])
        books = use_books(s, r["property_id"])
        ensure_account(s, books, IN_TRANSIT)
        other = (
            _funding_account(s, conn, r["property_id"])
            if p["status"] == "paid"
            else books[IN_TRANSIT]
        )
        back = [(other, p["amount"])]
        disc = _payment_discount(conn, payment_id)
        if disc:
            # The discount was earned by paying on time; the invoice is owed whole again.
            back.append((ensure_account(s, books, DISCOUNTS), disc))
        t = draft(
            s,
            JournalEntry,
            books[PAYABLE],
            back,
            narration=f"Payment to {v['name']} returned ({code})",
            when=_noon(on),
            credited=True,
        )
        record_context(s, t.id, "payables", property_id=r["property_id"], party_id=v["party_id"])
        t.post(s)
        conn.execute(
            text(
                "UPDATE payables.bill SET status = 'entered', paid_at = NULL WHERE id IN "
                "(SELECT bill_id FROM payables.payment_bill WHERE payment_id = :p)"
            ),
            {"p": payment_id},
        )
        conn.execute(
            text(
                "UPDATE payables.payment SET status = 'returned', return_code = :c, "
                "returned_at = clock_timestamp(), return_tx = :t WHERE id = :p"
            ),
            {"c": code, "t": t.id, "p": payment_id},
        )
        if code in RETIRES_ACCOUNT and p["bank_id"]:
            retire_token = conn.execute(
                text(
                    "UPDATE payables.vendor_bank SET retired_at = clock_timestamp(), "
                    "retired_why = :w WHERE id = :b AND retired_at IS NULL RETURNING token"
                ),
                {"w": f"Returned {code}: {RETURN_CODES[code]}", "b": p["bank_id"]},
            ).scalar()
        _notify(
            conn,
            sender,
            v=v,
            property_id=r["property_id"],
            payment_id=payment_id,
            kind="returned",
            subject=f"Your payment of {_money(p['amount'])} came back",
            body=(
                f"Hello {v['name']},\n\nOur payment of {_money(p['amount'])} came back from "
                f"your bank: {RETURN_CODES[code].lower()}. We will call you to confirm where "
                f"to send it and pay it again as soon as we can. You can also call us at "
                f"{_office_phone(conn, r['property_id'])}."
            ),
        )
    if retire_token:
        vault_bank.remove(engine, retire_token, f"returned {code}")


# What the office sees ---------------------------------------------------------------------------


def bills(conn, property_ids, status: str | None = None) -> list[dict]:
    sql = (
        "SELECT b.*, b.status::text AS status, p.organization_name AS vendor_name, "
        "e.shortcode FROM payables.bill b JOIN service.vendor v ON v.id = b.vendor_id "
        "JOIN identity.party p ON p.id = v.party_id JOIN entity.entity e "
        "ON e.id = b.property_id WHERE b.property_id = ANY(:ps)"
    )
    params: dict = {"ps": list(property_ids)}
    if status:
        sql += " AND b.status = CAST(:s AS payables.bill_status)"
        params["s"] = status
    return _all(conn, sql + " ORDER BY b.due_on, p.organization_name", **params)


def runs(conn, property_ids, limit: int = 25) -> list[dict]:
    return _all(
        conn,
        "SELECT r.*, r.status::text AS status, e.shortcode, "
        "(SELECT count(*) FROM payables.payment p WHERE p.run_id = r.id "
        " AND p.status <> 'cancelled') AS payments, "
        "(SELECT coalesce(sum(amount), 0) FROM payables.payment p WHERE p.run_id = r.id "
        " AND p.status <> 'cancelled') AS total FROM payables.run r JOIN entity.entity e "
        "ON e.id = r.property_id WHERE r.property_id = ANY(:ps) "
        "ORDER BY r.requested_at DESC LIMIT :n",
        ps=list(property_ids),
        n=limit,
    )


def measures(conn, property_ids, today: date) -> dict:
    """D07 §12: invoices acknowledged within 48 hours; payment 100% within agreed terms and
    90% within net-30. A payment counts from the day it was issued (stage 6)."""
    row = _one(
        conn,
        """
        WITH paid AS (
            SELECT b.id, b.bill_date, b.due_on, min(r.issued_at)::date AS paid_on
              FROM payables.bill b
              JOIN payables.payment_bill pb ON pb.bill_id = b.id
              JOIN payables.payment pay ON pay.id = pb.payment_id
               AND pay.status IN ('issued', 'paid')
              JOIN payables.run r ON r.id = pay.run_id
             WHERE b.property_id = ANY(:ps) AND b.status IN ('issued', 'paid')
             GROUP BY b.id
        )
        SELECT
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status <> 'voided') AS entered,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status <> 'voided' AND acknowledged_at IS NOT NULL
              AND acknowledged_at <= (received_on + 2)::timestamptz + interval '1 day')
              AS acknowledged,
          (SELECT count(*) FROM paid) AS paid,
          (SELECT count(*) FROM paid WHERE paid_on <= due_on) AS on_terms,
          (SELECT count(*) FROM paid WHERE paid_on <= bill_date + 30) AS within_30,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status NOT IN ('issued', 'paid', 'voided')) AS open,
          (SELECT coalesce(sum(amount), 0) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status NOT IN ('issued', 'paid', 'voided')) AS open_amount,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status = 'received') AS waiting,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status IN ('received', 'approved', 'entered') AND due_on < :t) AS past_due,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status IN ('received', 'approved', 'entered')
              AND due_on BETWEEN :t AND :t + 7) AS due_soon,
          (SELECT count(*) FROM payables.bill WHERE property_id = ANY(:ps)
              AND status = 'held') AS held,
          (SELECT coalesce(sum(pb.discount), 0) FROM payables.payment_bill pb
             JOIN payables.payment pay ON pay.id = pb.payment_id
              AND pay.status IN ('issued', 'paid')
             JOIN payables.run r ON r.id = pay.run_id
            WHERE r.property_id = ANY(:ps)) AS discounts_taken,
          (SELECT coalesce(sum(l.amount), 0) FROM payables.bill_line l
             JOIN payables.bill b ON b.id = l.bill_id
            WHERE b.property_id = ANY(:ps) AND b.status <> 'voided'
              AND l.account_name = :late) AS late_charges
        """,
        ps=list(property_ids),
        t=today,
        late=LATE_CHARGES,
    )

    def share(n, d):
        return None if not d else round(100 * n / d)

    row["acknowledged_pct"] = share(row["acknowledged"], row["entered"])
    row["on_terms_pct"] = share(row["on_terms"], row["paid"])
    row["within_30_pct"] = share(row["within_30"], row["paid"])
    return row


def calendar(conn, property_id, today: date, days: int = 45) -> list[dict]:
    """Cash needed by date (decision 0067): every open invoice at its treasury date, so the
    operating account holds what each day needs and the rest can earn until then."""
    rows = _all(
        conn,
        "SELECT b.*, b.status::text AS status, p.organization_name AS vendor_name "
        "FROM payables.bill b JOIN service.vendor v ON v.id = b.vendor_id "
        "JOIN identity.party p ON p.id = v.party_id WHERE b.property_id = :p "
        "AND b.status IN ('received', 'approved', 'entered') ORDER BY b.due_on",
        p=property_id,
    )
    o = origination(conn, property_id)
    settings = settings_of(o)
    vendors: dict = {}
    by_day: dict = {}
    horizon = today + timedelta(days=days)
    for b in rows:
        v = vendors.get(b["vendor_id"]) or vendors.setdefault(
            b["vendor_id"], vendor(conn, b["vendor_id"])
        )
        pl = plan_for(conn, b, today, v, o)
        if pl.pay_on > horizon:
            continue
        disc = treasury.discount_if_paid(
            bill_date=b["bill_date"],
            amount=b["amount"],
            terms=terms_of(v),
            settings=settings,
            pay_on=pl.pay_on,
        )
        d = by_day.setdefault(
            pl.pay_on,
            {
                "on": pl.pay_on,
                "bills": [],
                "gross": Decimal("0"),
                "discount": Decimal("0"),
                "net": Decimal("0"),
                "late": 0,
                "ready": 0,
            },
        )
        b["plan"] = pl
        d["bills"].append(b)
        d["gross"] += b["amount"]
        d["discount"] += disc
        d["net"] += b["amount"] - disc
        d["late"] += pl.late
        d["ready"] += b["status"] == "entered"
    return [by_day[k] for k in sorted(by_day)]


def next_pay_date(conn, property_id, today: date) -> date:
    """The first treasury date with an entered invoice, or the next bank day."""
    for d in calendar(conn, property_id, today):
        if d["ready"]:
            return max(d["on"], today)
    nxt = today + timedelta(days=1)
    while not treasury.bank_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def now_utc() -> datetime:
    return datetime.now(UTC)


# Prepaid expenses (decision 0083) ------------------------------------------------------------


def _months_of(service) -> list[tuple[date, int]]:
    """Each month a service period touches, with its days in that month."""
    first, last = service.lower, service.upper - timedelta(days=1)
    out = []
    m = first.replace(day=1)
    while m <= last:
        nxt = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        days = (min(nxt - timedelta(days=1), last) - max(m, first)).days + 1
        out.append((m, days))
        m = nxt
    return out


def amortization_for(total: Decimal, service) -> list[tuple[date, Decimal]]:
    """The expense of each month, by days of service, the last month taking the cents."""
    months = _months_of(service)
    days = sum(d for _, d in months)
    out, given = [], Decimal(0)
    for i, (m, d) in enumerate(months):
        amt = (
            total - given
            if i == len(months) - 1
            else (total * d / days).quantize(Decimal("0.01"), ROUND_HALF_UP)
        )
        given += amt
        out.append((m, amt))
    return out


def unamortized(conn, property_id, through: date) -> list[dict]:
    """Prepaid months up to `through` not yet expensed."""
    last = through.replace(day=1)
    out = []
    for p in conn.execute(
        text(
            "SELECT p.*, b.number, b.bill_date FROM payables.prepaid p "
            "JOIN payables.bill b ON b.id = p.bill_id "
            "WHERE p.property_id = :e AND b.status <> 'voided'"
        ),
        {"e": property_id},
    ).mappings():
        done = {
            r[0]
            for r in conn.execute(
                text("SELECT month FROM payables.prepaid_posting WHERE prepaid_id = :p"),
                {"p": p["id"]},
            )
        }
        for m, amt in amortization_for(Decimal(p["total"]), p["service"]):
            if m <= last and m not in done:
                out.append(
                    {
                        "id": p["id"],
                        "number": p["number"],
                        "month": m,
                        "amount": amt,
                        "account": p["account_name"],
                        "bill_date": p["bill_date"],
                    }
                )
    return out


def amortize(engine: Engine, property_id, through: date) -> int:
    """Expense every prepaid month up to `through` not yet expensed, each at its month end."""
    with engine.connect() as c:
        due = unamortized(c, property_id, through)
    for row in due:
        with unit_of_work(engine) as s:
            conn = s.connection()
            books = use_books(s, property_id)
            ensure_account(s, books, row["account"])
            ensure_account(s, books, PREPAID)
            end = (row["month"].replace(day=28) + timedelta(days=4)).replace(day=1)
            t = draft(
                s,
                JournalEntry,
                books[PREPAID],
                [(books[row["account"]], row["amount"])],
                narration=f"Prepaid {row['account'].lower()}, invoice {row['number']}, "
                f"{row['month']:%B %Y}",
                # A month of service before the invoice arrived is expensed when it arrives,
                # and a month already closed is never reopened for it (accrue at close).
                when=open_date(
                    s,
                    property_id,
                    max(
                        datetime.combine(end - timedelta(days=1), time(23, 30)),
                        datetime.combine(row["bill_date"], time(12)),
                    ),
                ),
                credited=True,
            )
            record_context(s, t.id, "payables", property_id=property_id)
            t.post(s)
            conn.execute(
                text(
                    "INSERT INTO payables.prepaid_posting (prepaid_id, month, amount, "
                    "transaction_id) VALUES (:p, :m, :a, :t)"
                ),
                {"p": row["id"], "m": row["month"], "a": row["amount"], "t": t.id},
            )
    return len(due)
