"""Rent drawn from a household's own bank account by ACH (decision 0053).

debit() records a payment from a validated account on file. The household is credited at
once, against the community's operating account, the way a card is credited at capture
(decision 0033); a return reopens the balance. send_file() gathers the day's debits into one
Nacha file (WEB, service class 225, decision 0053; upp.payables.nacha.build_debits), opens each
account number from the vault for that file only, hands it to the bank and keeps the file's
SHA-256, never its text. record_return() takes a return the bank reports, by its Nacha
reason code, and does what the code calls for.

The bank link is simulated until a bank originates for the community under its own D16 §03
evaluation and the Principal's authorization. No money moves.

Rulings held for the owner's veto (decision 0053):
- The household is credited when the debit is made, not when it settles.
- No returned-payment fee is added. The returned amount is reopened and nothing more.
- After R02, R03, R04, R16 or R20 the account is taken off file; after R05, R07, R10, R11 or
  R29 (the household says it did not authorize, or took the authorization back) any autopay
  drawing on it ends and the account is taken off file.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.comms.providers import Sender
from upp.ledger import unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.payables import bank as vault_bank
from upp.payables import nacha
from upp.payables.rails import SimulatedOdfi
from upp.payments.notices import notify
from upp.payments.wallet import event, verified_bank
from upp.receivables.service import record_payment_in

DESCRIPTION = "RENT"
# A bank that is not yet connected: the Federal Reserve's published routing number for
# test files, so the file is well formed. Used only while the rail is simulated.
SIMULATED_ORIGIN = nacha.Origin("011000015", "SIMULATED BANK", "1000000000", "UNCOMMON PURSUIT")

RETURN_CODES = {
    "R01": "Not enough funds in the account",
    "R02": "The account is closed",
    "R03": "No account, or the account cannot be found",
    "R04": "The account number is not valid",
    "R05": "The household's bank says this kind of debit was not authorized",
    "R07": "The household took back its authorization",
    "R08": "The household stopped this payment",
    "R09": "The funds were not yet available",
    "R10": "The household says it did not authorize this debit",
    "R11": "The household says the debit did not match its authorization",
    "R16": "The account is frozen",
    "R20": "The account cannot take debits",
    "R29": "The bank says the debit was not authorized",
}
RETIRES_ACCOUNT = {"R02", "R03", "R04", "R16", "R20"}
ENDS_AUTHORIZATION = {"R05", "R07", "R10", "R11", "R29"}
STATUS_WORDS = {
    "pending": "Waiting for today's bank file",
    "sent": "Sent to the bank",
    "settled": "Settled",
    "returned": "Returned",
}


class DebitRefused(ValueError):
    """The debit cannot be made as asked; the message says why in the household's words."""


@dataclass(frozen=True)
class DebitResult:
    debit_id: uuid.UUID
    payment_id: uuid.UUID


def business_days_after(d: date, n: int) -> date:
    """n weekdays after d. Federal Reserve holidays are not yet counted (named in decision
    0053); the bank's own calendar governs once it is connected."""
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _operating_bank(conn, agreement_id) -> uuid.UUID | None:
    return conn.execute(
        text(
            "SELECT b.id FROM ledger.bank_account b JOIN agreement.agreement a "
            "ON a.issuing_entity_id = b.entity_id WHERE a.id = :a "
            "AND b.purpose = 'operating' AND b.closed_on IS NULL ORDER BY b.opened_on LIMIT 1"
        ),
        {"a": agreement_id},
    ).scalar()


def debit(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    token: str,
    amount,
    today: date,
    party_id: uuid.UUID,
    recurring: bool = False,
) -> DebitResult:
    """Draw `amount` from a validated account on file and credit the household now."""
    if amount <= 0:
        raise DebitRefused("The amount must be more than zero.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        account = verified_bank(conn, token, party_id)
        if account is None:
            raise DebitRefused("Please choose a bank account that is on file and confirmed.")
        a = (
            conn.execute(
                text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": agreement_id}
            )
            .mappings()
            .one()
        )
        if account["property_id"] != a["property_id"]:
            raise DebitRefused("That bank account is on file for another community.")
        bank = _operating_bank(conn, agreement_id)
        if bank is None:
            raise DebitRefused("Bank transfers are not open at your community yet.")
        payment_id = record_payment_in(
            s,
            agreement_id,
            amount=amount,
            method="ach",
            received_on=today,
            bank_account_id=bank,
            party_id=party_id,
            reference=f"{account['account_type'].title()} ending {account['last4']}"
            + (" (autopay)" if recurring else ""),
            processor_token=token,
        )
        debit_id = conn.execute(
            text(
                "INSERT INTO payments.ach_debit (property_id, agreement_id, party_id, token, "
                "amount, recurring, created_on, payment_id) VALUES (:p, :a, :pa, :t, :amt, "
                ":r, :d, :pid) RETURNING id"
            ),
            {
                "p": a["property_id"],
                "a": agreement_id,
                "pa": party_id,
                "t": token,
                "amt": amount,
                "r": recurring,
                "d": today,
                "pid": payment_id,
            },
        ).scalar_one()
        event(
            conn,
            property_id=a["property_id"],
            party_id=party_id,
            subject="debit",
            ref=str(debit_id),
            kind="created",
            detail=f"{amount:.2f}" + (" autopay" if recurring else ""),
        )
    return DebitResult(debit_id, payment_id)


def _origin(conn, property_id) -> tuple[nacha.Origin, bool]:
    """The bank and company that originate for the community, and whether they are real."""
    o = (
        conn.execute(
            text("SELECT * FROM payables.origination WHERE property_id = :p"), {"p": property_id}
        )
        .mappings()
        .first()
    )
    if o and o["connected"] and o["odfi_routing"] and o["company_id"] and o["company_name"]:
        return (
            nacha.Origin(
                o["odfi_routing"], o["odfi_name"] or "", o["company_id"], o["company_name"]
            ),
            True,
        )
    return SIMULATED_ORIGIN, False


def send_file(engine: Engine, property_id: uuid.UUID, *, now: datetime, odfi=None):
    """Put every waiting debit for the community into one file, effective the next business
    day, and send it. Returns the file's id, or None when nothing is waiting."""
    odfi = odfi or SimulatedOdfi()
    with engine.begin() as conn:
        waiting = (
            conn.execute(
                text(
                    "SELECT d.* FROM payments.ach_debit d WHERE d.property_id = :p "
                    "AND d.status = 'pending' ORDER BY d.created_at FOR UPDATE"
                ),
                {"p": property_id},
            )
            .mappings()
            .all()
        )
        if not waiting:
            return None
        origin, _real = _origin(conn, property_id)
    entries = []
    for w in waiting:
        with engine.connect() as conn:
            facts = vault_bank.facts(conn, w["token"])
        entries.append(
            nacha.Debit(
                routing=facts["routing"],
                account=vault_bank.open_account(engine, w["token"], "household debit file"),
                account_type=facts["account_type"],
                amount=w["amount"],
                name=facts["holder_name"],
                individual_id=str(w["agreement_id"]).replace("-", "")[:15],
                recurring=w["recurring"],
            )
        )
    effective = business_days_after(now.date(), 1)
    body, traces = nacha.build_debits(
        origin, entries, sec="WEB", description=DESCRIPTION, effective=effective, created=now
    )
    digest = nacha.sha256(body)
    ack = odfi.submit(body, digest)
    del body, entries
    with engine.begin() as conn:
        file_id = conn.execute(
            text(
                "INSERT INTO payments.ach_file (property_id, effective_on, entries, total, "
                "sha256, bank, acknowledgment) VALUES (:p, :e, :n, :t, :h, :b, :a) RETURNING id"
            ),
            {
                "p": property_id,
                "e": effective,
                "n": len(waiting),
                "t": sum(w["amount"] for w in waiting),
                "h": digest,
                "b": odfi.name,
                "a": ack,
            },
        ).scalar_one()
        for w, trace in zip(waiting, traces, strict=True):
            conn.execute(
                text(
                    "UPDATE payments.ach_debit SET status = 'sent', file_id = :f, trace = :t "
                    "WHERE id = :i"
                ),
                {"f": file_id, "t": trace, "i": w["id"]},
            )
            event(
                conn,
                property_id=property_id,
                party_id=w["party_id"],
                subject="debit",
                ref=str(w["id"]),
                kind="sent",
                detail=f"Trace {trace}",
            )
    return file_id


def settle(engine: Engine, property_id: uuid.UUID, *, through: date) -> int:
    """Mark settled every sent debit whose file took effect two or more business days ago
    without a return. A later return can still reopen it."""
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT d.id, d.party_id, f.effective_on FROM payments.ach_debit d "
                "JOIN payments.ach_file f ON f.id = d.file_id WHERE d.property_id = :p "
                "AND d.status = 'sent'"
            ),
            {"p": property_id},
        ).all()
        done = 0
        for r in rows:
            if business_days_after(r.effective_on, 2) <= through:
                conn.execute(
                    text(
                        "UPDATE payments.ach_debit SET status = 'settled', settled_on = :d "
                        "WHERE id = :i"
                    ),
                    {"d": through, "i": r.id},
                )
                done += 1
    return done


def record_return(
    engine: Engine,
    debit_id: uuid.UUID,
    *,
    code: str,
    on: date,
    sender: Sender | None = None,
) -> uuid.UUID:
    """The bank returned a debit. Reopen the household's balance by the amount, as a
    returned-payment charge (receivables debited, the operating account credited), and do what
    the return code calls for. Returns the charge's id."""
    code = (code or "").upper().strip()
    if code not in RETURN_CODES:
        raise DebitRefused("Please choose the return reason code the bank gave.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        d = (
            conn.execute(
                text("SELECT * FROM payments.ach_debit WHERE id = :i FOR UPDATE"),
                {"i": debit_id},
            )
            .mappings()
            .first()
        )
        if d is None or d["status"] not in ("sent", "settled"):
            raise DebitRefused("Only a debit that went to the bank can be returned.")
        a = (
            conn.execute(
                text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": d["agreement_id"]}
            )
            .mappings()
            .one()
        )
        books = use_books(s, a["issuing_entity_id"])
        bank_ledger = conn.execute(
            text(
                "SELECT b.ledger_account_id FROM ledger.payment p JOIN ledger.bank_account b "
                "ON b.id = p.bank_account_id WHERE p.id = :p"
            ),
            {"p": d["payment_id"]},
        ).scalar_one()
        words = f"Bank payment returned ({code}: {RETURN_CODES[code]})"
        t = draft(
            s,
            JournalEntry,
            s.get(Account, bank_ledger),
            [(books["Resident receivables"], d["amount"])],
            narration=words,
            when=datetime.combine(on, time(12)),
            credited=True,
        )
        record_context(
            s,
            t.id,
            "receivables",
            property_id=d["property_id"],
            party_id=d["party_id"],
            agreement_id=d["agreement_id"],
        )
        charge_id = conn.execute(
            text(
                "INSERT INTO ledger.charge (agreement_id, property_id, party_id, code, "
                "description, amount, due_on, transaction_id) VALUES (:a, :p, :pa, "
                "'returned_payment', :d, :amt, :due, :tx) RETURNING id"
            ),
            {
                "a": d["agreement_id"],
                "p": d["property_id"],
                "pa": d["party_id"],
                "d": words,
                "amt": d["amount"],
                "due": on,
                "tx": t.id,
            },
        ).scalar_one()
        t.post(s)
        conn.execute(
            text(
                "UPDATE payments.ach_debit SET status = 'returned', return_code = :c, "
                "returned_on = :o, returned_charge_id = :ch WHERE id = :i"
            ),
            {"c": code, "o": on, "ch": charge_id, "i": debit_id},
        )
        event(
            conn,
            property_id=d["property_id"],
            party_id=d["party_id"],
            subject="debit",
            ref=str(debit_id),
            kind="returned",
            detail=words,
        )
    from upp.payments.autopay import end_for_method

    if code in RETIRES_ACCOUNT | ENDS_AUTHORIZATION:
        from upp.payments.wallet import remove_bank_account

        end_for_method(
            engine, d["token"], f"The bank returned a payment: {RETURN_CODES[code]}", sender
        )
        remove_bank_account(engine, d["token"], None, f"Returned {code}")
    with engine.begin() as conn:
        notify(
            conn,
            sender,
            property_id=d["property_id"],
            agreement_id=d["agreement_id"],
            party_id=d["party_id"],
            purpose="account",
            subject="Your bank payment was returned",
            body=(
                f"Your bank returned your payment of ${d['amount']:,.2f}. The reason it gave: "
                f"{RETURN_CODES[code].lower()}. The amount is open on your account again, with "
                "nothing added. Please pay it in the resident portal or with the community "
                "office."
                + (
                    " That account has been taken off file, so please add another."
                    if code in RETIRES_ACCOUNT | ENDS_AUTHORIZATION
                    else ""
                )
            ),
        )
    return charge_id


def debits(conn, property_id, limit: int = 50) -> list[dict]:
    """The community's household debits, those needing the office first."""
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT d.*, concat_ws(' ', coalesce(p.preferred_name, p.given_name), "
                "p.family_name, p.organization_name) AS display_name, f.last4, "
                "f.account_type, af.effective_on "
                "FROM payments.ach_debit d JOIN identity.party p ON p.id = d.party_id "
                "CROSS JOIN LATERAL vault.bank_facts(d.token) f "
                "LEFT JOIN payments.ach_file af ON af.id = d.file_id "
                "WHERE d.property_id = :p ORDER BY d.status = 'returned' DESC, "
                "d.status = 'pending' DESC, d.created_at DESC LIMIT :n"
            ),
            {"p": property_id, "n": limit},
        ).mappings()
    ]
