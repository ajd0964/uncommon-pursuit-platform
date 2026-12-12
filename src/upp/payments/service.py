"""Card payments from authorization to settlement, kept in our own books (decision 0033).

charge_card() authorizes and captures a household's card payment. Capture credits the
household at once, through receivables.record_payment_in, against the community's card
clearing account. import_settlement() reads the acquirer's settlement file, matches each
line to a card payment, and posts the deposit: card clearing credited with the gross, the
operating bank debited with the net, and card processing fees debited with the fees. What
does not match is kept as an exception for the office, never dropped.

Rulings held for the owner's veto (decision 0033):
- The household is credited at capture, not at settlement; a later refund or chargeback
  reopens the balance as a returned-payment charge.
- Authorization and capture happen together for rent (no separate capture step).
- A deposit is posted whole even when a line does not match: the money arrived, and the
  difference stays visible in card clearing until the office resolves it.
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.ledger import unit_of_work
from upp.ledger.books import draft, record_context, use_books
from upp.payments.merchant import accepts_cards
from upp.payments.processor import Processor, SimulatedProcessor
from upp.payments.risk import hold_reason
from upp.payments.vault import card_facts, card_fingerprint
from upp.receivables.service import _primary_lessee, record_payment_in

CLEARING = "Card clearing"
FEES = "Card processing fees"
CARD_METHODS = ("card", "debit_card")
STATUS_WORDS = {
    "created": "Started",
    "authorized": "Approved",
    "declined": "Declined",
    "voided": "Cancelled",
    "captured": "Waiting to settle",
    "settled": "Settled",
    "refunded": "Refunded",
    "charged_back": "Charged back",
}
SETTLEMENT_COLUMNS = ("batch_ref", "deposit_on", "processor_ref", "kind", "amount", "fee")


class PaymentRefused(ValueError):
    """The card payment or settlement cannot be recorded as asked; the message says why."""


class CardsUnavailable(PaymentRefused):
    """The community is not onboarded to take cards (decision 0034)."""


@dataclass(frozen=True)
class CardResult:
    intent_id: uuid.UUID
    status: str
    decline_reason: str | None = None
    payment_id: uuid.UUID | None = None


def _noon(d: date) -> datetime:
    return datetime.combine(d, time(12))


def _event(conn, intent_id, property_id, kind, amount, detail=None) -> None:
    conn.execute(
        text(
            "INSERT INTO payments.intent_event (intent_id, property_id, kind, amount, detail) "
            "VALUES (:i, :p, :k, :a, :d)"
        ),
        {"i": intent_id, "p": property_id, "k": kind, "a": amount, "d": detail},
    )


def _ensure_account(s, books, name: str, kind) -> Account:
    """The account by name in the entity's books, opened if this is its first card payment."""
    # The library stores names in title case ("Card Processing Fees").
    for label, account in books.accounts.items():
        if label.lower() == name.lower():
            return account
    a = Account(
        name=name,
        account_type=kind,
        currency_id=books.currency.id,
        entity_id=books.ledger_entity.id,
    )
    s.add(a)
    s.flush()
    books.accounts[name] = a
    return a


def clearing_account(s, entity_id: uuid.UUID) -> uuid.UUID:
    """The entity's card clearing account (ledger.bank_account), opened on first use."""
    conn = s.connection()
    found = conn.execute(
        text(
            "SELECT id FROM ledger.bank_account WHERE entity_id = :e "
            "AND purpose = 'card_clearing' AND closed_on IS NULL"
        ),
        {"e": entity_id},
    ).scalar()
    if found:
        return found
    books = use_books(s, entity_id)
    account = _ensure_account(s, books, CLEARING, Account.AccountType.BANK)
    return conn.execute(
        text(
            "INSERT INTO ledger.bank_account (entity_id, ledger_account_id, name, institution, "
            "account_last4, is_trust, purpose, opened_on) VALUES (:e, :l, 'Card clearing', "
            "'Card settlement', '0000', false, 'card_clearing', current_date) RETURNING id"
        ),
        {"e": entity_id, "l": account.id},
    ).scalar_one()


def _agreement(conn, agreement_id):
    return (
        conn.execute(text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": agreement_id})
        .mappings()
        .one()
    )


def _intent(conn, intent_id):
    row = (
        conn.execute(
            text("SELECT * FROM payments.intent WHERE id = :i FOR UPDATE"), {"i": intent_id}
        )
        .mappings()
        .first()
    )
    if row is None:
        raise PaymentRefused("There is no such card payment.")
    return row


def charge_card(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    amount: Decimal,
    token: str,
    method: str = "card",
    received_on: date,
    party_id: uuid.UUID | None = None,
    processor: Processor | None = None,
) -> CardResult:
    """Authorize and capture one card payment. A decline is recorded and returned, never
    raised: the household sees why and can try another card."""
    processor = processor or SimulatedProcessor(engine)
    if method not in CARD_METHODS:
        raise PaymentRefused("Only credit and debit cards are charged here.")
    if amount <= 0:
        raise PaymentRefused("The amount must be more than zero.")
    fp = None
    if token.startswith("tok_v_"):
        with engine.connect() as conn:
            facts = card_facts(conn, token)
        if facts is None or facts.removed:
            raise PaymentRefused("That card is no longer on file.")
        if (facts.exp_year, facts.exp_month) < (received_on.year, received_on.month):
            raise PaymentRefused("That card has expired.")
        fp = card_fingerprint(engine, token)
    # 1. The intent, before anything leaves the platform.
    with engine.begin() as conn:
        a = _agreement(conn, agreement_id)
        if not accepts_cards(conn, a["property_id"]):
            raise CardsUnavailable("This community is not taking cards yet.")
        party = party_id or _primary_lessee(conn, agreement_id, received_on)
        intent_id = conn.execute(
            text(
                "INSERT INTO payments.intent (property_id, agreement_id, party_id, amount, "
                "method, processor, token, card_fingerprint) VALUES (:p, :a, :pa, :amt, :m, "
                ":pr, :t, :fp) RETURNING id"
            ),
            {
                "p": a["property_id"],
                "a": agreement_id,
                "pa": party,
                "amt": amount,
                "m": method,
                "pr": processor.name,
                "t": token,
                "fp": fp,
            },
        ).scalar_one()
        _event(conn, intent_id, a["property_id"], "created", amount)
        # 2. Risk rules, before the card leaves the platform (decision 0034).
        held = hold_reason(
            conn,
            agreement_id=agreement_id,
            property_id=a["property_id"],
            amount=amount,
            card_fingerprint=fp,
            exclude_intent=intent_id,
        )
        if held:
            conn.execute(
                text(
                    "UPDATE payments.intent SET status = 'declined', decline_reason = :d "
                    "WHERE id = :i"
                ),
                {"d": held, "i": intent_id},
            )
            _event(conn, intent_id, a["property_id"], "declined", amount, held)
    if held:
        return CardResult(intent_id, "declined", held)
    # 3. Authorization, recorded whatever the answer.
    auth = processor.authorize(token, amount, str(intent_id))
    with engine.begin() as conn:
        status = "authorized" if auth.approved else "declined"
        conn.execute(
            text(
                "UPDATE payments.intent SET status = :s, processor_ref = :r, card_brand = :b, "
                "card_last4 = :l, decline_reason = :d WHERE id = :i"
            ),
            {
                "s": status,
                "r": auth.processor_ref,
                "b": auth.card_brand,
                "l": auth.card_last4,
                "d": auth.decline_reason,
                "i": intent_id,
            },
        )
        _event(conn, intent_id, a["property_id"], status, amount, auth.decline_reason)
    if not auth.approved:
        return CardResult(intent_id, "declined", auth.decline_reason)
    # 4. Capture: the household is credited and the money waits in card clearing.
    if not processor.capture(auth.processor_ref, amount):
        raise PaymentRefused("The processor did not capture the payment; it stays approved.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        _intent(conn, intent_id)
        clearing = clearing_account(s, a["issuing_entity_id"])
        words = "Debit card" if method == "debit_card" else (auth.card_brand or "Card")
        payment_id = record_payment_in(
            s,
            agreement_id,
            amount=amount,
            method=method,
            received_on=received_on,
            bank_account_id=clearing,
            party_id=party,
            reference=f"{words} ending {auth.card_last4}",
            processor_token=token,
        )
        conn.execute(
            text("UPDATE payments.intent SET status = 'captured', payment_id = :p WHERE id = :i"),
            {"p": payment_id, "i": intent_id},
        )
        _event(conn, intent_id, a["property_id"], "captured", amount)
    return CardResult(intent_id, "captured", payment_id=payment_id)


def void(engine: Engine, intent_id: uuid.UUID, processor: Processor | None = None) -> None:
    """Cancel an approved payment that was never captured."""
    processor = processor or SimulatedProcessor()
    with engine.begin() as conn:
        i = _intent(conn, intent_id)
        if i["status"] != "authorized":
            raise PaymentRefused(
                "Only an approved payment that has not been taken can be cancelled."
            )
        processor.void(i["processor_ref"])
        conn.execute(
            text("UPDATE payments.intent SET status = 'voided' WHERE id = :i"), {"i": intent_id}
        )
        _event(conn, intent_id, i["property_id"], "voided", i["amount"])


def return_payment(
    engine: Engine,
    intent_id: uuid.UUID,
    *,
    kind: str,
    on: date,
    reason: str | None = None,
    processor: Processor | None = None,
) -> uuid.UUID:
    """A refund we give, or a chargeback the card's bank takes, on a captured or settled
    payment. The household's balance reopens by the same amount as a returned-payment
    charge: receivables debited, card clearing credited."""
    if kind not in ("refunded", "charged_back"):
        raise PaymentRefused("A payment comes back as a refund or a chargeback.")
    processor = processor or SimulatedProcessor()
    with unit_of_work(engine) as s:
        conn = s.connection()
        i = _intent(conn, intent_id)
        if i["status"] not in ("captured", "settled"):
            raise PaymentRefused("Only a payment that was taken can be refunded or charged back.")
        if kind == "refunded" and not processor.refund(i["processor_ref"], i["amount"]):
            raise PaymentRefused("The processor did not accept the refund.")
        a = _agreement(conn, i["agreement_id"])
        books = use_books(s, a["issuing_entity_id"])
        clearing = conn.execute(
            text(
                "SELECT b.ledger_account_id FROM ledger.payment p JOIN ledger.bank_account b "
                "ON b.id = p.bank_account_id WHERE p.id = :p"
            ),
            {"p": i["payment_id"]},
        ).scalar_one()
        words = "Card payment refunded" if kind == "refunded" else "Card payment charged back"
        t = draft(
            s,
            JournalEntry,
            s.get(Account, clearing),
            [(books["Resident receivables"], i["amount"])],
            narration=words,
            when=_noon(on),
            credited=True,
        )
        record_context(
            s,
            t.id,
            "receivables",
            property_id=i["property_id"],
            party_id=i["party_id"],
            agreement_id=i["agreement_id"],
        )
        charge_id = conn.execute(
            text(
                "INSERT INTO ledger.charge (agreement_id, property_id, party_id, code, "
                "description, amount, due_on, transaction_id) VALUES (:a, :p, :pa, "
                "'returned_payment', :d, :amt, :due, :tx) RETURNING id"
            ),
            {
                "a": i["agreement_id"],
                "p": i["property_id"],
                "pa": i["party_id"],
                "d": words,
                "amt": i["amount"],
                "due": on,
                "tx": t.id,
            },
        ).scalar_one()
        t.post(s)
        # Cash that came back on a lease not probable of collection was never income
        # (decision 0084).
        from upp.receivables.collectibility import reserve_new_charge

        reserve_new_charge(s, charge_id, on)
        conn.execute(
            text("UPDATE payments.intent SET status = :k, returned_charge_id = :c WHERE id = :i"),
            {"k": kind, "c": charge_id, "i": intent_id},
        )
        _event(conn, intent_id, i["property_id"], kind, i["amount"], reason)
    return charge_id


# Settlement ---------------------------------------------------------------------------------


@dataclass
class SettlementLine:
    processor_ref: str
    kind: str
    amount: Decimal
    fee: Decimal


@dataclass
class SettlementFile:
    batch_ref: str
    deposit_on: date
    lines: list[SettlementLine] = field(default_factory=list)

    @property
    def gross(self) -> Decimal:
        return sum(
            (ln.amount if ln.kind == "sale" else -ln.amount for ln in self.lines), Decimal(0)
        )

    @property
    def fees(self) -> Decimal:
        return sum((ln.fee for ln in self.lines), Decimal(0))


def parse_settlement(raw: str) -> SettlementFile:
    """Read a settlement file: one deposit (one batch_ref and date), one row per sale, refund
    or chargeback, amounts positive, fees per row."""
    reader = csv.DictReader(io.StringIO(raw.strip()))
    if reader.fieldnames is None or set(SETTLEMENT_COLUMNS) - {
        c.strip() for c in reader.fieldnames
    }:
        raise PaymentRefused("The file needs the columns " + ", ".join(SETTLEMENT_COLUMNS) + ".")
    out: SettlementFile | None = None
    for n, row in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        try:
            on = date.fromisoformat(row["deposit_on"])
            amount = Decimal(row["amount"]).quantize(Decimal("0.01"))
            fee = Decimal(row["fee"] or "0").quantize(Decimal("0.01"))
        except (ValueError, InvalidOperation):
            raise PaymentRefused(f"Row {n} has a date or amount that cannot be read.") from None
        if row["kind"] not in ("sale", "refund", "chargeback") or amount <= 0 or fee < 0:
            raise PaymentRefused(f"Row {n} must be a sale, refund or chargeback above zero.")
        if not row["processor_ref"] or not row["batch_ref"]:
            raise PaymentRefused(f"Row {n} is missing its reference.")
        if out is None:
            out = SettlementFile(row["batch_ref"], on)
        elif (row["batch_ref"], on) != (out.batch_ref, out.deposit_on):
            raise PaymentRefused("A settlement file holds one deposit: one batch and one date.")
        out.lines.append(SettlementLine(row["processor_ref"], row["kind"], amount, fee))
    if out is None:
        raise PaymentRefused("The file has no rows.")
    return out


def _match(conn, property_id, line: SettlementLine):
    i = (
        conn.execute(
            text(
                "SELECT * FROM payments.intent WHERE processor_ref = :r AND property_id = :p "
                "FOR UPDATE"
            ),
            {"r": line.processor_ref, "p": property_id},
        )
        .mappings()
        .first()
    )
    if i is None:
        return None, "No card payment has this reference"
    if i["amount"] != line.amount:
        return i["id"], f"Amount differs from the card payment (${i['amount']:,.2f})"
    want = {"sale": ("captured",), "refund": ("refunded",), "chargeback": ("charged_back",)}
    if i["status"] not in want[line.kind]:
        if line.kind == "sale" and i["status"] == "settled":
            return i["id"], "Already settled in an earlier deposit"
        return i["id"], f"The card payment is {STATUS_WORDS[i['status']].lower()}"
    return i["id"], None


def import_settlement(
    engine: Engine,
    property_id: uuid.UUID,
    raw: str,
    *,
    file_name: str | None = None,
    processor: str = "simulated",
) -> uuid.UUID:
    """Record one settlement deposit and post it. Refused whole if the file is unreadable,
    already imported, or would deposit nothing."""
    f = parse_settlement(raw)
    gross, fees = f.gross, f.fees
    net = gross - fees
    if net <= 0:
        raise PaymentRefused("This deposit nets to nothing; it needs the office, not an import.")
    with unit_of_work(engine) as s:
        conn = s.connection()
        if conn.execute(
            text("SELECT 1 FROM payments.settlement WHERE processor = :p AND batch_ref = :b"),
            {"p": processor, "b": f.batch_ref},
        ).scalar():
            raise PaymentRefused(f"Deposit {f.batch_ref} was imported already.")
        bank = (
            conn.execute(
                text(
                    "SELECT id, ledger_account_id FROM ledger.bank_account WHERE entity_id = :e "
                    "AND purpose = 'operating' AND closed_on IS NULL ORDER BY opened_on LIMIT 1"
                ),
                {"e": property_id},
            )
            .mappings()
            .first()
        )
        if bank is None:
            raise PaymentRefused("This community has no operating bank account on file.")
        clearing = clearing_account(s, property_id)
        clearing_ledger = conn.execute(
            text("SELECT ledger_account_id FROM ledger.bank_account WHERE id = :b"),
            {"b": clearing},
        ).scalar_one()
        books = use_books(s, property_id)
        fee_account = _ensure_account(s, books, FEES, Account.AccountType.OPERATING_EXPENSE)
        lines = [(s.get(Account, bank["ledger_account_id"]), net)]
        if fees > 0:
            lines.append((fee_account, fees))
        t = draft(
            s,
            JournalEntry,
            s.get(Account, clearing_ledger),
            lines,
            narration=f"Card settlement {f.batch_ref}",
            when=_noon(f.deposit_on),
            credited=True,
        )
        record_context(s, t.id, "general", property_id=property_id)
        settlement_id = conn.execute(
            text(
                "INSERT INTO payments.settlement (property_id, bank_account_id, "
                "clearing_account_id, processor, batch_ref, deposit_on, gross, fees, net, "
                "file_name, transaction_id) VALUES (:p, :b, :c, :pr, :br, :d, :g, :f, :n, :fn, "
                ":tx) RETURNING id"
            ),
            {
                "p": property_id,
                "b": bank["id"],
                "c": clearing,
                "pr": processor,
                "br": f.batch_ref,
                "d": f.deposit_on,
                "g": gross,
                "f": fees,
                "n": net,
                "fn": file_name,
                "tx": t.id,
            },
        ).scalar_one()
        t.post(s)
        for line in f.lines:
            intent_id, problem = _match(conn, property_id, line)
            conn.execute(
                text(
                    "INSERT INTO payments.settlement_line (settlement_id, property_id, "
                    "processor_ref, kind, amount, fee, intent_id, exception) VALUES "
                    "(:s, :p, :r, :k, :a, :f, :i, :x)"
                ),
                {
                    "s": settlement_id,
                    "p": property_id,
                    "r": line.processor_ref,
                    "k": line.kind,
                    "a": line.amount,
                    "f": line.fee,
                    "i": intent_id,
                    "x": problem,
                },
            )
            if problem is None and line.kind == "sale":
                conn.execute(
                    text("UPDATE payments.intent SET status = 'settled' WHERE id = :i"),
                    {"i": intent_id},
                )
                _event(conn, intent_id, property_id, "settled", line.amount, f.batch_ref)
    return settlement_id


# Reading, for the office --------------------------------------------------------------------


def waiting_to_settle(conn, property_id) -> tuple[int, Decimal]:
    row = conn.execute(
        text(
            "SELECT count(*), coalesce(sum(amount), 0) FROM payments.intent "
            "WHERE property_id = :p AND status = 'captured'"
        ),
        {"p": property_id},
    ).one()
    return row[0], row[1]


def settlements(conn, property_id, limit: int = 50) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT s.*, (SELECT count(*) FROM payments.settlement_line l "
                "WHERE l.settlement_id = s.id) AS lines, (SELECT count(*) FROM "
                "payments.settlement_line l WHERE l.settlement_id = s.id AND l.exception IS NOT "
                "NULL) AS exceptions FROM payments.settlement s WHERE s.property_id = :p "
                "ORDER BY s.deposit_on DESC, s.created_at DESC LIMIT :n"
            ),
            {"p": property_id, "n": limit},
        ).mappings()
    ]


def settlement_detail(conn, settlement_id) -> tuple[dict | None, list[dict]]:
    head = (
        conn.execute(text("SELECT * FROM payments.settlement WHERE id = :s"), {"s": settlement_id})
        .mappings()
        .first()
    )
    if head is None:
        return None, []
    lines = conn.execute(
        text(
            "SELECT l.*, i.agreement_id, i.card_brand, i.card_last4, i.status AS intent_status, "
            "(SELECT s2.code FROM agreement.agreement_space x JOIN inventory.space s2 "
            "ON s2.id = x.space_id WHERE x.agreement_id = i.agreement_id ORDER BY s2.code "
            "LIMIT 1) AS site FROM payments.settlement_line l "
            "LEFT JOIN payments.intent i ON i.id = l.intent_id "
            "WHERE l.settlement_id = :s ORDER BY (l.exception IS NULL), l.processor_ref"
        ),
        {"s": settlement_id},
    ).mappings()
    return dict(head), [dict(r) for r in lines]


def recent_card_payments(conn, property_id, limit: int = 25) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT i.*, (SELECT s2.code FROM agreement.agreement_space x JOIN "
                "inventory.space s2 ON s2.id = x.space_id WHERE x.agreement_id = i.agreement_id "
                "ORDER BY s2.code LIMIT 1) AS site FROM payments.intent i "
                "WHERE i.property_id = :p ORDER BY i.created_at DESC LIMIT :n"
            ),
            {"p": property_id, "n": limit},
        ).mappings()
    ]
