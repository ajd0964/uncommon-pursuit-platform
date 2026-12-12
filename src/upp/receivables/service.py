"""Receivables for a community: the monthly rent run, late fees, payments and their
application, and security deposits from receipt to settlement (F05.03, F05.07, F05.09).

Every operation records its row and posts its journal transaction in one unit of work
(upp.ledger.unit_of_work), one posting per unit (decision 0003). Balances are read from the
journal (ledger.journal_line), never kept beside it.

Rulings held for the owner's veto (decision 0007):
- Partial months are prorated by the days of the month the charge line covers.
- A payment is applied to the oldest open charge first; on the same due date, rent before
  fees.
"""

from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from python_accounting.models import Assignment
from python_accounting.transactions import ClientInvoice, ClientReceipt, JournalEntry
from sqlalchemy import text
from sqlalchemy.engine import Engine

from upp.governance.standards import standard_at
from upp.ledger import unit_of_work
from upp.ledger.books import draft, record_context, use_books

CENT = Decimal("0.01")


class DepositRefused(ValueError):
    """The deposit would break a jurisdiction rule or is not held as the law requires."""


@dataclass(frozen=True)
class RentRun:
    posted: int
    already_billed: int


def _rows(conn, sql: str, **params):
    return conn.execute(text(sql), params).mappings().all()


def _one(conn, sql: str, **params):
    return conn.execute(text(sql), params).scalar_one()


def _month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    days = calendar.monthrange(first.year, first.month)[1]
    return first, first + timedelta(days=days)


def prorate(monthly: Decimal, covered_days: int, days_in_month: int) -> Decimal:
    if covered_days >= days_in_month:
        return monthly
    return (monthly * covered_days / days_in_month).quantize(CENT, ROUND_HALF_UP)


def _at_noon(d: date) -> datetime:
    # Library transactions carry a datetime; noon keeps the date stable in every zone.
    return datetime.combine(d, time(12))


def _primary_lessee(conn, agreement_id: uuid.UUID, on: date) -> uuid.UUID:
    return _one(
        conn,
        "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
        "AND role = 'lessee' AND valid @> :d ORDER BY id LIMIT 1",
        a=agreement_id,
        d=on,
    )


def _post_charge(
    s,
    *,
    agreement: dict,
    party: uuid.UUID,
    code: str,
    description: str,
    amount: Decimal,
    account_name: str,
    due_on: date,
    period: tuple[date, date] | None,
    schedule_id: uuid.UUID | None,
    space_id: uuid.UUID | None,
    earned_on: date | None = None,
) -> uuid.UUID:
    """Bill one charge. It posts on the day it is earned (`earned_on`, by default the day it
    falls due): revenue is recognized in the period it is earned, never before (ASC 606-10-
    25-23; ASC 842-30-25-11 for lease income; decision 0081)."""
    conn = s.connection()
    books = use_books(s, agreement["issuing_entity_id"])
    t = draft(
        s,
        ClientInvoice,
        books["Resident receivables"],
        [(books[account_name], amount)],
        narration=description,
        when=_at_noon(earned_on or due_on),
    )
    record_context(
        s,
        t.id,
        "receivables",
        property_id=agreement["property_id"],
        space_id=space_id,
        party_id=party,
        agreement_id=agreement["id"],
    )
    charge_id = _one(
        conn,
        "INSERT INTO ledger.charge (agreement_id, charge_schedule_id, property_id, party_id, "
        "code, description, amount, period, due_on, transaction_id) VALUES (:a, :cs, :p, :pa, "
        ":c, :d, :amt, CASE WHEN CAST(:f AS date) IS NULL THEN NULL "
        "ELSE daterange(CAST(:f AS date), CAST(:t AS date)) END, :due, :tx) RETURNING id",
        a=agreement["id"],
        cs=schedule_id,
        p=agreement["property_id"],
        pa=party,
        c=code,
        d=description,
        amt=amount,
        f=period[0] if period else None,
        t=period[1] if period else None,
        due=due_on,
        tx=t.id,
    )
    t.post(s)
    # While the lease is not probable of collection, its income waits for the cash
    # (ASC 842-30-25-13; decision 0084).
    from upp.receivables.collectibility import reserve_new_charge

    reserve_new_charge(s, charge_id, earned_on or due_on)
    return charge_id


# The rent run ---------------------------------------------------------------------------------


def run_rent(engine: Engine, property_id: uuid.UUID, month: date) -> RentRun:
    """Bill every monthly charge line in force at the property for the month. Safe to run
    again: a line already billed for the month is skipped."""
    first, after = _month_bounds(month)
    days = (after - first).days
    with engine.connect() as c:
        lines = _rows(
            c,
            "SELECT cs.*, a.issuing_entity_id, a.property_id, "
            "  (SELECT space_id FROM agreement.agreement_space s "
            "    WHERE s.agreement_id = a.id ORDER BY id LIMIT 1) AS space_id, "
            "  EXISTS (SELECT 1 FROM ledger.charge ch WHERE ch.charge_schedule_id = cs.id "
            "    AND ch.period = daterange(greatest(lower(cs.effective), :f), "
            "      least(coalesce(upper(cs.effective), :t), :t))) AS billed "
            "FROM agreement.charge_schedule cs "
            "JOIN agreement.agreement a ON a.id = cs.agreement_id "
            "WHERE a.property_id = :p AND a.status IN ('active', 'notice_given') "
            "AND cs.frequency = 'monthly' AND cs.effective && daterange(:f, :t) "
            "ORDER BY a.reference, cs.code",
            p=property_id,
            f=first,
            t=after,
        )
    posted = skipped = 0
    for line in lines:
        if line["billed"]:
            skipped += 1
            continue
        start = max(line["effective"].lower, first)
        end = min(line["effective"].upper or after, after)
        amount = prorate(line["amount"], (end - start).days, days)
        due = first.replace(day=line["due_day"])
        agreement = {
            "id": line["agreement_id"],
            "issuing_entity_id": line["issuing_entity_id"],
            "property_id": line["property_id"],
        }
        with unit_of_work(engine) as s:
            party = _primary_lessee(s.connection(), line["agreement_id"], start)
            label = first.strftime("%B %Y")
            _post_charge(
                s,
                agreement=agreement,
                party=party,
                code=line["code"],
                description=f"{line['description']}, {label}",
                amount=amount,
                account_name=line["ledger_account"],
                due_on=max(due, start),
                period=(start, end),
                schedule_id=line["id"],
                space_id=line["space_id"],
            )
        posted += 1
    return RentRun(posted, skipped)


# Late fees ----------------------------------------------------------------------------------


def assess_late_fees(engine: Engine, property_id: uuid.UUID, as_of: date) -> int:
    """One late fee for each charge the lease's policy covers that is still open after its
    due date plus the grace days. Never assessed twice for the same due date."""
    with engine.connect() as c:
        due = _rows(
            c,
            "SELECT DISTINCT ON (oc.agreement_id, oc.due_on) oc.agreement_id, oc.due_on, "
            "  oc.party_id, lp.amount AS fee, lp.grace_days, a.issuing_entity_id, a.property_id "
            "FROM ledger.open_charge oc "
            "JOIN agreement.agreement a ON a.id = oc.agreement_id "
            "JOIN agreement.late_fee_policy lp ON lp.agreement_id = a.id "
            "  AND lp.effective @> oc.due_on AND oc.code = ANY (lp.applies_to) "
            "WHERE a.property_id = :p AND oc.open_amount > 0 "
            "  AND oc.due_on + lp.grace_days < :d "
            "  AND NOT EXISTS (SELECT 1 FROM ledger.charge f WHERE f.agreement_id = a.id "
            "                   AND f.code = 'late_fee' AND f.due_on = oc.due_on) "
            "ORDER BY oc.agreement_id, oc.due_on",
            p=property_id,
            d=as_of,
        )
    for row in due:
        with unit_of_work(engine) as s:
            _post_charge(
                s,
                agreement={
                    "id": row["agreement_id"],
                    "issuing_entity_id": row["issuing_entity_id"],
                    "property_id": row["property_id"],
                },
                party=row["party_id"],
                code="late_fee",
                description=f"Late fee, charge due {row['due_on']:%B %-d, %Y}",
                amount=row["fee"],
                account_name="Late fees",
                due_on=row["due_on"],
                period=None,
                schedule_id=None,
                space_id=None,
                # A late fee is variable lease income, earned the day the grace runs out,
                # not the day the rent fell due (ASC 842-30-25-11(b)).
                earned_on=row["due_on"] + timedelta(days=row["grace_days"] + 1),
            )
    return len(due)


# Payments -----------------------------------------------------------------------------------


def _apply(
    s,
    *,
    source_txn,
    source: dict,
    agreement_id: uuid.UUID,
    amount: Decimal,
    ledger_id,
    on: date,
):
    """Apply up to `amount` to the agreement's open charges, oldest first. Cash applied to
    a charge whose income is reserved is recognized as it arrives (decision 0084)."""
    from upp.receivables.collectibility import release_on_cash

    conn = s.connection()
    open_charges = _rows(
        conn,
        "SELECT oc.id, oc.open_amount, oc.transaction_id FROM ledger.open_charge oc "
        "WHERE oc.agreement_id = :a AND oc.open_amount > 0 "
        "ORDER BY oc.due_on, (oc.code = 'late_fee'), oc.created_at",
        a=agreement_id,
    )
    left = amount
    from python_accounting.models import Transaction

    for ch in open_charges:
        if left <= 0:
            break
        take = min(left, ch["open_amount"])
        conn.execute(
            text(
                "INSERT INTO ledger.payment_application (payment_id, deposit_id, charge_id, "
                "amount, transaction_id) VALUES (:p, :d, :c, :amt, :tx)"
            ),
            {
                "p": source.get("payment_id"),
                "d": source.get("deposit_id"),
                "c": ch["id"],
                "amt": take,
                "tx": source_txn.id,
            },
        )
        invoice = s.get(Transaction, ch["transaction_id"])
        s.add(
            Assignment(
                assignment_date=datetime.now(),
                transaction_id=source_txn.id,
                assigned_id=invoice.id,
                assigned_type=invoice.__class__.__name__,
                entity_id=ledger_id,
                amount=take,
            )
        )
        s.flush()
        release_on_cash(s, ch["id"], take, on)
        left -= take
    return amount - left


def record_payment(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    amount: Decimal,
    method: str,
    received_on: date,
    bank_account_id: uuid.UUID,
    party_id: uuid.UUID | None = None,
    reference: str | None = None,
    processor_token: str | None = None,
) -> uuid.UUID:
    """Receive a payment on an agreement and apply it to the open charges, oldest first.
    Any amount beyond the open charges stays on the account as a credit."""
    with unit_of_work(engine) as s:
        return record_payment_in(
            s,
            agreement_id,
            amount=amount,
            method=method,
            received_on=received_on,
            bank_account_id=bank_account_id,
            party_id=party_id,
            reference=reference,
            processor_token=processor_token,
        )


def record_payment_in(
    s,
    agreement_id: uuid.UUID,
    *,
    amount: Decimal,
    method: str,
    received_on: date,
    bank_account_id: uuid.UUID,
    party_id: uuid.UUID | None = None,
    reference: str | None = None,
    processor_token: str | None = None,
) -> uuid.UUID:
    """record_payment inside a unit of work the caller already holds."""
    conn = s.connection()
    a = (
        conn.execute(text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": agreement_id})
        .mappings()
        .one()
    )
    party = party_id or _primary_lessee(conn, agreement_id, received_on)
    bank = (
        conn.execute(
            text("SELECT * FROM ledger.bank_account WHERE id = :b"), {"b": bank_account_id}
        )
        .mappings()
        .one()
    )
    books = use_books(s, a["issuing_entity_id"])
    from python_accounting.models import Account

    bank_account = s.get(Account, bank["ledger_account_id"])
    t = draft(
        s,
        ClientReceipt,
        books["Resident receivables"],
        [(bank_account, amount)],
        narration=f"Payment received ({method})",
        when=_at_noon(received_on),
    )
    record_context(
        s,
        t.id,
        "receivables",
        property_id=a["property_id"],
        party_id=party,
        agreement_id=agreement_id,
    )
    payment_id = _one(
        conn,
        "INSERT INTO ledger.payment (property_id, party_id, agreement_id, bank_account_id, "
        "amount, method, received_on, reference, processor_token, transaction_id) VALUES "
        "(:p, :pa, :a, :b, :amt, :m, :r, :ref, :tok, :tx) RETURNING id",
        p=a["property_id"],
        pa=party,
        a=agreement_id,
        b=bank_account_id,
        amt=amount,
        m=method,
        r=received_on,
        ref=reference,
        tok=processor_token,
        tx=t.id,
    )
    t.post(s)
    _apply(
        s,
        source_txn=t,
        source={"payment_id": payment_id},
        agreement_id=agreement_id,
        amount=amount,
        ledger_id=books.ledger_entity.id,
        on=received_on,
    )
    return payment_id


# Security deposits -----------------------------------------------------------------------------


def _rule(conn, jurisdiction: str, topic: str, on: date) -> dict | None:
    row = conn.execute(
        text(
            "SELECT value FROM governance.jurisdiction_rule WHERE jurisdiction = :j "
            "AND topic = :t AND effective @> :d"
        ),
        {"j": jurisdiction, "t": topic, "d": on},
    ).one_or_none()
    return row[0] if row else None


def receive_deposit(
    engine: Engine,
    agreement_id: uuid.UUID,
    *,
    amount: Decimal,
    received_on: date,
    bank_account_id: uuid.UUID,
    party_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Hold a security deposit in trust. Refused above the jurisdiction's cap (Michigan:
    1 1/2 months' rent, MCL 554.602), measured against the monthly rent in force."""
    with unit_of_work(engine) as s:
        conn = s.connection()
        a = (
            conn.execute(
                text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": agreement_id}
            )
            .mappings()
            .one()
        )
        cap = _rule(conn, a["jurisdiction"], "deposit.max_months_rent", received_on)
        if cap is not None:
            rent = _one(
                conn,
                "SELECT coalesce(sum(amount), 0) FROM agreement.charge_schedule "
                "WHERE agreement_id = :a AND frequency = 'monthly' "
                "AND code IN ('lot_rent', 'rent') AND effective @> :d",
                a=agreement_id,
                d=received_on,
            )
            limit = (Decimal(str(cap["months"])) * rent).quantize(CENT, ROUND_HALF_UP)
            if amount > limit:
                raise DepositRefused(
                    f"deposit {amount} exceeds {cap['months']} months' rent ({limit}) "
                    f"under the {a['jurisdiction']} rule"
                )
        party = party_id or _primary_lessee(conn, agreement_id, received_on)
        bank = (
            conn.execute(
                text("SELECT * FROM ledger.bank_account WHERE id = :b"), {"b": bank_account_id}
            )
            .mappings()
            .one()
        )
        if not bank["is_trust"]:
            raise DepositRefused("a security deposit is held in a trust account")
        books = use_books(s, a["issuing_entity_id"])
        from python_accounting.models import Account

        t = draft(
            s,
            JournalEntry,
            books["Security deposits held"],
            [(s.get(Account, bank["ledger_account_id"]), amount)],
            narration="Security deposit received",
            when=_at_noon(received_on),
            credited=True,
        )
        record_context(
            s,
            t.id,
            "security_deposits",
            property_id=a["property_id"],
            party_id=party,
            agreement_id=agreement_id,
        )
        deposit_id = _one(
            conn,
            "INSERT INTO ledger.deposit (agreement_id, party_id, bank_account_id, amount, "
            "received_on, transaction_id) VALUES (:a, :p, :b, :amt, :r, :tx) RETURNING id",
            a=agreement_id,
            p=party,
            b=bank_account_id,
            amt=amount,
            r=received_on,
            tx=t.id,
        )
        t.post(s)
    return deposit_id


@dataclass(frozen=True)
class Deduction:
    kind: str  # damage | unpaid_rent | other_charge
    description: str
    amount: Decimal
    evidence: tuple[uuid.UUID, ...] = ()
    charge_id: uuid.UUID | None = None
    resident_told_on: date | None = None


@dataclass(frozen=True)
class DepositSettlement:
    deposit_id: uuid.UUID
    deductions: Decimal
    refund: Decimal
    statement_due: date
    return_due: date | None


def deposit_deadlines(engine_or_conn, agreement_id: uuid.UUID, ended_on: date):
    """The statement deadline (the earlier of the canon's 21 days and the statute's notice
    period) and the statute's last day to return or sue."""
    conn = engine_or_conn
    jurisdiction = _one(
        conn, "SELECT jurisdiction FROM agreement.agreement WHERE id = :a", a=agreement_id
    )
    canon = standard_at_conn(conn, "departure.deposit_statement", ended_on)
    statute = _rule(conn, jurisdiction, "deposit.itemized_notice_days", ended_on)
    statement_days = canon.days
    if statute is not None:
        statement_days = min(statement_days, int(statute["days"]))
    ret = _rule(conn, jurisdiction, "deposit.return_or_sue_days", ended_on)
    return (
        ended_on + timedelta(days=statement_days),
        ended_on + timedelta(days=int(ret["days"])) if ret else None,
    )


def standard_at_conn(conn, code: str, on: date) -> timedelta:
    from sqlalchemy.orm import Session

    with Session(bind=conn) as sess:
        return standard_at(sess, code, on).response_target


def settle_deposit(
    engine: Engine,
    deposit_id: uuid.UUID,
    *,
    occupancy_ended_on: date,
    deductions: list[Deduction],
    settled_on: date,
) -> DepositSettlement:
    """Settle a deposit at move-out: unpaid rent is applied from the deposit to the open
    charge it names; damages and other charges are recognised; the rest is refunded from
    the trust account. Every deduction carries its basis (D05 v73 §07)."""
    with unit_of_work(engine) as s:
        conn = s.connection()
        d = (
            conn.execute(
                text("SELECT * FROM ledger.deposit WHERE id = :d FOR UPDATE"), {"d": deposit_id}
            )
            .mappings()
            .one()
        )
        if d["settled_on"] is not None:
            raise DepositRefused("deposit already settled")
        a = (
            conn.execute(
                text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": d["agreement_id"]}
            )
            .mappings()
            .one()
        )
        total = sum((x.amount for x in deductions), Decimal("0"))
        if total > d["amount"]:
            raise DepositRefused(
                f"deductions {total} exceed the deposit {d['amount']}; the balance is billed "
                "to the resident, not taken from the deposit"
            )
        statement_due, return_due = deposit_deadlines(conn, d["agreement_id"], occupancy_ended_on)
        books = use_books(s, a["issuing_entity_id"])
        from python_accounting.models import Account

        trust = s.get(
            Account,
            _one(
                conn,
                "SELECT ledger_account_id FROM ledger.bank_account WHERE id = :b",
                b=d["bank_account_id"],
            ),
        )
        ctx = dict(property_id=a["property_id"], party_id=d["party_id"], agreement_id=a["id"])

        for x in deductions:
            conn.execute(
                text(
                    "INSERT INTO ledger.deposit_deduction (deposit_id, kind, description, amount, "
                    "charge_id, evidence, resident_told_on) VALUES (:d, :k, :desc, :amt, :c, "
                    "CAST(:e AS uuid[]), :told)"
                ),
                {
                    "d": deposit_id,
                    "k": x.kind,
                    "desc": x.description,
                    "amt": x.amount,
                    "c": x.charge_id,
                    "e": list(x.evidence),
                    "told": x.resident_told_on,
                },
            )
        rent_due = sum((x.amount for x in deductions if x.kind == "unpaid_rent"), Decimal("0"))
        if rent_due:
            # Deposit applied to the open rent: debit the liability, credit the receivable.
            t = draft(
                s,
                JournalEntry,
                books["Resident receivables"],
                [(books["Security deposits held"], rent_due)],
                narration="Security deposit applied to unpaid rent",
                when=_at_noon(settled_on),
                credited=True,
            )
            record_context(s, t.id, "security_deposits", **ctx)
            t.post(s)
            for x in deductions:
                if x.kind == "unpaid_rent":
                    conn.execute(
                        text(
                            "INSERT INTO ledger.payment_application (deposit_id, charge_id, "
                            "amount, transaction_id) VALUES (:d, :c, :amt, :tx)"
                        ),
                        {"d": deposit_id, "c": x.charge_id, "amt": x.amount, "tx": t.id},
                    )
                    # The deposit is cash collected on the charge (decision 0084).
                    from upp.receivables.collectibility import release_on_cash

                    release_on_cash(s, x.charge_id, x.amount, settled_on)
        refund = d["amount"] - total
        lines = []
        damages = total - rent_due
        if damages:
            lines.append((books["Damage recoveries"], damages))
        if refund:
            lines.append((trust, refund))
        settlement_txn = None
        if lines:
            t2 = draft(
                s,
                JournalEntry,
                books["Security deposits held"],
                lines,
                narration="Security deposit settled",
                when=_at_noon(settled_on),
                credited=False,
            )
            record_context(s, t2.id, "security_deposits", **ctx)
            t2.post(s)
            settlement_txn = t2.id
        else:
            settlement_txn = t.id  # wholly applied to rent
        conn.execute(
            text(
                "UPDATE ledger.deposit SET occupancy_ended_on = :e, statement_due = :sd, "
                "return_due = :rd, settled_on = :so, refund_amount = :r, settlement_txn_id = :tx "
                "WHERE id = :d"
            ),
            {
                "e": occupancy_ended_on,
                "sd": statement_due,
                "rd": return_due,
                "so": settled_on,
                "r": refund,
                "tx": settlement_txn,
                "d": deposit_id,
            },
        )
    return DepositSettlement(deposit_id, total, refund, statement_due, return_due)


# Balances --------------------------------------------------------------------------------------


def agreement_balance(engine_or_conn, agreement_id: uuid.UUID) -> Decimal:
    """What the resident owes on the agreement (negative is a credit), from the journal."""
    conn = engine_or_conn
    close = False
    if isinstance(conn, Engine):
        conn = conn.connect()
        close = True
    try:
        return Decimal(
            _one(
                conn,
                "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
                "WHERE agreement_id = :a AND account_type = 'RECEIVABLE'",
                a=agreement_id,
            )
        )
    finally:
        if close:
            conn.close()


def deposit_held(engine_or_conn, agreement_id: uuid.UUID) -> Decimal:
    conn = engine_or_conn
    close = False
    if isinstance(conn, Engine):
        conn = conn.connect()
        close = True
    try:
        return -Decimal(
            _one(
                conn,
                "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
                "JOIN ledger.account acc ON acc.id = j.account_id "
                "WHERE j.agreement_id = :a AND lower(acc.name) = 'security deposits held'",
                a=agreement_id,
            )
        )
    finally:
        if close:
            conn.close()


# Stays ---------------------------------------------------------------------------------------


def month_segments(first: date, until: date) -> list[tuple[date, date]]:
    """The nights from `first` up to (not including) `until`, cut at each month's end."""
    out = []
    f = first
    while f < until:
        nxt = (f.replace(day=28) + timedelta(days=4)).replace(day=1)
        u = min(nxt, until)
        out.append((f, u))
        f = u
    return out


def unposted_nights(conn, property_id: uuid.UUID, through: date) -> list[dict]:
    """In-house stays with nights before `through` not yet posted: a month cannot close
    with a night stayed in it and not in its revenue (ASC 606-10-25-27)."""
    return _rows(
        conn,
        "SELECT a.id, a.reference, cs.amount, "
        "greatest(lower(cs.effective), coalesce((SELECT max(upper(ch.period)) FROM "
        "ledger.charge ch WHERE ch.charge_schedule_id = cs.id), lower(cs.effective))) AS f "
        "FROM agreement.charge_schedule cs JOIN agreement.agreement a ON a.id = cs.agreement_id "
        "WHERE a.property_id = :p AND a.status IN ('active', 'notice_given') "
        "AND cs.frequency = 'nightly' AND lower(cs.effective) < :t",
        p=property_id,
        t=through,
    )


def post_nights_through(engine: Engine, property_id: uuid.UUID, through: date) -> int:
    """The night audit: post every in-house stay's nights before `through`, each in its
    month. Run nightly, and at the latest before a month is soft closed."""
    with engine.connect() as c:
        stays = [r["id"] for r in unposted_nights(c, property_id, through) if r["f"] < through]
    return sum(post_stay(engine, sid, through) for sid in dict.fromkeys(stays))


def post_stay(engine: Engine, agreement_id: uuid.UUID, through: date) -> int:
    """Post a stay's nightly lines for each night before `through` not yet charged, one
    charge per line and month covering its nights, each dated its last night, and return how
    many were posted (decisions 0076 and 0081). Check-out posts what the night audit
    (post_nights_through) has not."""
    with engine.connect() as c:
        a = _rows(
            c,
            "SELECT id, issuing_entity_id, property_id FROM agreement.agreement WHERE id = :a",
            a=agreement_id,
        )[0]
        guest = _one(
            c,
            "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
            "AND role IN ('guest', 'lessee') ORDER BY lower(valid), id LIMIT 1",
            a=agreement_id,
        )
        space = _one(
            c,
            "SELECT space_id FROM agreement.agreement_space WHERE agreement_id = :a LIMIT 1",
            a=agreement_id,
        )
        lines = _rows(
            c,
            "SELECT cs.id, cs.code, cs.description, cs.amount, cs.ledger_account, "
            "greatest(lower(cs.effective), coalesce((SELECT max(upper(ch.period)) FROM "
            "ledger.charge ch WHERE ch.charge_schedule_id = cs.id), lower(cs.effective))) AS f, "
            "least(coalesce(upper(cs.effective), CAST(:t AS date)), CAST(:t AS date)) AS u "
            "FROM agreement.charge_schedule cs WHERE cs.agreement_id = :a "
            "AND cs.frequency = 'nightly'",
            a=agreement_id,
            t=through,
        )
    posted = 0
    for line in lines:
        if (line["u"] - line["f"]).days <= 0:
            continue
        # A night is earned the night it is stayed (ASC 606-10-25-27(a)): nights in two
        # months post as two charges, each in its own month (decision 0081).
        for f, u in month_segments(line["f"], line["u"]):
            nights = (u - f).days
            with unit_of_work(engine) as s:
                _post_charge(
                    s,
                    agreement=a,
                    party=guest,
                    code=line["code"],
                    description=f"{line['description']}, {nights} "
                    f"night{'s' if nights > 1 else ''} from {f:%B %-d}",
                    amount=(line["amount"] * nights).quantize(CENT, ROUND_HALF_UP),
                    account_name=line["ledger_account"],
                    due_on=line["u"],
                    period=(f, u),
                    schedule_id=line["id"],
                    space_id=space,
                    earned_on=u - timedelta(days=1),
                )
            posted += 1
    return posted
