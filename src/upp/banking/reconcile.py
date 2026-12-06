"""Electronic bank reconciliation: import the bank's file, match its lines to the journal,
and reconcile the statement to the books to the cent (F05.06).

The bank's file is filed as a document under the entity's shortcode. Each bank line is kept
once by the bank's own transaction id, so importing the same file twice adds nothing. The
database checks every match and refuses to complete a reconciliation that does not tie."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from upp.db import set_context
from upp.governance import file_document

CENT = Decimal("0.01")


class StatementRefused(ValueError):
    """The bank file is for another account, or its lines do not add to its balances."""


@dataclass(frozen=True)
class BankFileLine:
    posted_on: date
    amount: Decimal
    description: str
    bank_reference: str


@dataclass(frozen=True)
class ParsedStatement:
    period_start: date
    period_end: date  # inclusive
    opening_balance: Decimal
    closing_balance: Decimal
    lines: list[BankFileLine] = field(default_factory=list)
    account_id: str | None = None
    source: str = "csv"


# Parsing --------------------------------------------------------------------------------------


def _ofx_value(block: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>\s*([^<\r\n]*)", block, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _ofx_date(value: str) -> date:
    return date(int(value[0:4]), int(value[4:6]), int(value[6:8]))


def _money(value: str) -> Decimal:
    try:
        return Decimal(value.replace(",", "").replace("$", "").strip()).quantize(CENT)
    except InvalidOperation as exc:
        raise StatementRefused(f"not an amount: {value!r}") from exc


def parse_ofx(content: bytes) -> ParsedStatement:
    """Read a bank statement in OFX, SGML (1.x) or XML (2.x)."""
    body = content.decode("utf-8", errors="replace")
    lines = []
    for block in re.findall(r"<STMTTRN>(.*?)</STMTTRN>", body, re.IGNORECASE | re.DOTALL):
        lines.append(
            BankFileLine(
                posted_on=_ofx_date(_ofx_value(block, "DTPOSTED") or ""),
                amount=_money(_ofx_value(block, "TRNAMT") or ""),
                description=" ".join(
                    v for v in (_ofx_value(block, "NAME"), _ofx_value(block, "MEMO")) if v
                ),
                bank_reference=_ofx_value(block, "FITID") or "",
            )
        )
    start, end = _ofx_value(body, "DTSTART"), _ofx_value(body, "DTEND")
    ledger_bal = re.search(r"<LEDGERBAL>(.*?)(</LEDGERBAL>|<AVAILBAL>|$)", body, re.S | re.I)
    if not (start and end and ledger_bal):
        raise StatementRefused("the OFX file has no statement period or ledger balance")
    closing = _money(_ofx_value(ledger_bal.group(1), "BALAMT") or "")
    # DTEND at midnight is the start of the day after the statement's last day.
    end_day = _ofx_date(end)
    if re.fullmatch(r"\d{8}(000000)?(\.0+)?(\[.*\])?", end.strip()):
        end_day -= timedelta(days=1)
    return ParsedStatement(
        period_start=_ofx_date(start),
        period_end=end_day,
        opening_balance=closing - sum((ln.amount for ln in lines), Decimal(0)),
        closing_balance=closing,
        lines=lines,
        account_id=_ofx_value(body, "ACCTID"),
        source="ofx",
    )


def parse_csv(
    content: bytes,
    *,
    period_start: date,
    period_end: date,
    opening_balance: Decimal,
    closing_balance: Decimal,
    date_column: str,
    description_column: str,
    amount_column: str | None = None,
    debit_column: str | None = None,
    credit_column: str | None = None,
    reference_column: str | None = None,
    date_format: str = "%m/%d/%Y",
) -> ParsedStatement:
    """Read a bank's CSV export. Amounts come from one signed column or from debit and
    credit columns. Without a bank reference column, each line's reference is a digest of
    its date, amount, description and position among identical lines."""
    from datetime import datetime

    seen: dict[tuple, int] = {}
    lines = []
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        posted = datetime.strptime(row[date_column].strip(), date_format).date()
        if amount_column:
            amount = _money(row[amount_column])
        else:
            debit = _money(row[debit_column] or "0") if row.get(debit_column or "") else 0
            credit = _money(row[credit_column] or "0") if row.get(credit_column or "") else 0
            amount = Decimal(credit) - Decimal(debit)
        description = row[description_column].strip()
        if reference_column and row.get(reference_column, "").strip():
            ref = row[reference_column].strip()
        else:
            key = (posted, amount, description)
            seen[key] = seen.get(key, 0) + 1
            ref = (
                "csv:"
                + hashlib.sha256(
                    f"{posted}|{amount}|{description}|{seen[key]}".encode()
                ).hexdigest()[:32]
            )
        lines.append(BankFileLine(posted, amount, description, ref))
    return ParsedStatement(
        period_start, period_end, opening_balance, closing_balance, lines, source="csv"
    )


# Import ---------------------------------------------------------------------------------------


def import_statement(
    session: Session,
    bank_account_id: uuid.UUID,
    statement: ParsedStatement,
    *,
    file_content: bytes,
    file_name: str,
    actor: str | None = None,
) -> uuid.UUID:
    """File the bank's file and record its statement and lines. Refused when the file is for
    another account or its lines do not add from the opening to the closing balance."""
    set_context(session, actor=actor)
    bank = (
        session.execute(
            text("SELECT entity_id, account_last4 FROM ledger.bank_account WHERE id = :b"),
            {"b": bank_account_id},
        )
        .mappings()
        .one()
    )
    if statement.account_id and not statement.account_id.endswith(bank["account_last4"]):
        raise StatementRefused(
            f"the file is for account ending {statement.account_id[-4:]}, not "
            f"{bank['account_last4']}"
        )
    total = sum((ln.amount for ln in statement.lines), Decimal(0))
    if statement.opening_balance + total != statement.closing_balance:
        raise StatementRefused(
            f"opening {statement.opening_balance} plus lines {total} is not closing "
            f"{statement.closing_balance}"
        )
    media = "application/x-ofx" if statement.source == "ofx" else "text/csv"
    doc = file_document(
        session,
        bank["entity_id"],
        title=f"Bank statement {statement.period_start} to {statement.period_end} ({file_name})",
        media_type=media,
        content=file_content,
        retention_class="financial_statement",
    )
    statement_id = session.execute(
        text(
            "INSERT INTO ledger.bank_statement (bank_account_id, period, opening_balance, "
            "closing_balance, source, source_document) VALUES (:b, daterange(:s, :e, '[]'), "
            ":o, :c, :src, :d) RETURNING id"
        ),
        {
            "b": bank_account_id,
            "s": statement.period_start,
            "e": statement.period_end,
            "o": statement.opening_balance,
            "c": statement.closing_balance,
            "src": statement.source,
            "d": doc,
        },
    ).scalar_one()
    for ln in statement.lines:
        session.execute(
            text(
                "INSERT INTO ledger.bank_line (statement_id, bank_account_id, posted_on, amount, "
                "description, bank_reference) VALUES (:st, :b, :p, :a, :d, :r)"
            ),
            {
                "st": statement_id,
                "b": bank_account_id,
                "p": ln.posted_on,
                "a": ln.amount,
                "d": ln.description,
                "r": ln.bank_reference,
            },
        )
    return statement_id


# Matching -------------------------------------------------------------------------------------


def _conn(bind) -> Connection:
    return bind.connection() if isinstance(bind, Session) else bind


def match(
    bind: Session | Connection,
    bank_line_id: uuid.UUID,
    transaction_ids: list[int],
    rule: str = "manual",
) -> None:
    """Clear a bank line against journal postings; the database checks the amounts at
    commit."""
    conn = _conn(bind)
    line = (
        conn.execute(
            text("SELECT bank_account_id FROM ledger.bank_line WHERE id = :l"), {"l": bank_line_id}
        )
        .mappings()
        .one()
    )
    for tx in transaction_ids:
        conn.execute(
            text(
                "INSERT INTO ledger.bank_match (bank_line_id, bank_account_id, transaction_id, "
                "amount, rule) SELECT :l, :b, :t, amount, :r FROM ledger.bank_book_line "
                "WHERE bank_account_id = :b AND transaction_id = :t"
            ),
            {"l": bank_line_id, "b": line["bank_account_id"], "t": tx, "r": rule},
        )


def auto_match(engine: Engine, statement_id: uuid.UUID, window_days: int = 3) -> int:
    """Match what can be matched without judgment, in one transaction: first a single
    posting of the same amount within the window (nearest date first), then a same-day
    batch of receipts that adds to a bank deposit. Returns the bank lines matched."""
    matched = 0
    with engine.begin() as conn:
        lines = conn.execute(
            text(
                "SELECT l.id, l.bank_account_id, l.posted_on, l.amount FROM ledger.bank_line l "
                "WHERE l.statement_id = :s AND NOT EXISTS (SELECT 1 FROM ledger.bank_match m "
                "WHERE m.bank_line_id = l.id) ORDER BY l.posted_on, l.bank_reference"
            ),
            {"s": statement_id},
        ).all()
        open_book_sql = (
            "SELECT b.transaction_id, b.posted_on, b.amount FROM ledger.bank_book_line b "
            "WHERE b.bank_account_id = :b AND b.posted_on BETWEEN :lo AND :hi "
            "AND NOT EXISTS (SELECT 1 FROM ledger.bank_match m WHERE m.bank_account_id = "
            "b.bank_account_id AND m.transaction_id = b.transaction_id) "
            "ORDER BY abs(b.posted_on - :d), b.transaction_id"
        )
        unmatched = []
        for ln in lines:
            params = {
                "b": ln.bank_account_id,
                "lo": ln.posted_on - timedelta(days=window_days),
                "hi": ln.posted_on + timedelta(days=1),
                "d": ln.posted_on,
            }
            exact = [r for r in conn.execute(text(open_book_sql), params) if r.amount == ln.amount]
            if exact:
                match(conn, ln.id, [exact[0].transaction_id], "exact")
                matched += 1
            else:
                unmatched.append((ln, params))
        for ln, params in unmatched:
            by_day: dict[date, list] = {}
            for r in conn.execute(text(open_book_sql), params):
                if (r.amount > 0) == (ln.amount > 0):
                    by_day.setdefault(r.posted_on, []).append(r)
            for day in sorted(by_day, key=lambda d: abs((d - ln.posted_on).days)):
                if sum(r.amount for r in by_day[day]) == ln.amount:
                    match(conn, ln.id, [r.transaction_id for r in by_day[day]], "same_day_batch")
                    matched += 1
                    break
    return matched


def record_bank_charge(
    engine: Engine,
    bank_line_id: uuid.UUID,
    *,
    expense_account: str = "Bank service charges",
) -> int:
    """Book a charge the bank took (a fee on the statement not yet in the books) and clear
    the bank line against it, in one unit of work. Returns the posting."""
    from datetime import datetime, time

    from python_accounting.models import Account
    from python_accounting.transactions import JournalEntry

    from upp.ledger import unit_of_work
    from upp.ledger.books import draft, record_context, use_books

    with unit_of_work(engine) as s:
        conn = s.connection()
        line = (
            conn.execute(
                text(
                    "SELECT l.id, l.posted_on, l.amount, l.description, b.entity_id, "
                    "b.ledger_account_id FROM ledger.bank_line l JOIN ledger.bank_account b "
                    "ON b.id = l.bank_account_id WHERE l.id = :l"
                ),
                {"l": bank_line_id},
            )
            .mappings()
            .one()
        )
        if line["amount"] >= 0:
            raise StatementRefused("only a charge (a negative bank line) is booked this way")
        books = use_books(s, line["entity_id"])
        t = draft(
            s,
            JournalEntry,
            s.get(Account, line["ledger_account_id"]),
            [(books[expense_account], -line["amount"])],
            narration=f"Bank charge: {line['description']}".strip(),
            when=datetime.combine(line["posted_on"], time(12)),
            credited=True,
        )
        record_context(s, t.id, "general", property_id=line["entity_id"])
        t.post(s)
        s.flush()
        match(conn, bank_line_id, [t.id], "manual")
        return t.id


# Reconciliation -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reconciliation:
    statement_balance: Decimal
    book_balance: Decimal
    deposits_in_transit: Decimal
    outstanding_payments: Decimal
    unmatched_bank_lines: int
    difference: Decimal

    @property
    def tied(self) -> bool:
        return self.difference == 0 and self.unmatched_bank_lines == 0


def reconcile(engine: Engine, statement_id: uuid.UUID) -> Reconciliation:
    """Compute the reconciliation from the statement and the journal and record it."""
    with engine.begin() as conn:
        f = (
            conn.execute(
                text("SELECT * FROM ledger.reconciliation_figures(:s)"), {"s": statement_id}
            )
            .mappings()
            .one()
        )
        rec = Reconciliation(
            f["statement_balance"],
            f["book_balance"],
            f["deposits_in_transit"],
            f["outstanding_payments"],
            f["unmatched_bank_lines"],
            f["difference"],
        )
        conn.execute(
            text(
                "INSERT INTO ledger.reconciliation (statement_id, bank_account_id, "
                "statement_balance, book_balance, deposits_in_transit, outstanding_payments, "
                "unmatched_bank_lines, difference) SELECT :s, bank_account_id, :sb, :bb, :dit, "
                ":op, :u, :d FROM ledger.bank_statement WHERE id = :s "
                "ON CONFLICT (statement_id) DO UPDATE SET statement_balance = EXCLUDED."
                "statement_balance, book_balance = EXCLUDED.book_balance, deposits_in_transit "
                "= EXCLUDED.deposits_in_transit, outstanding_payments = EXCLUDED."
                "outstanding_payments, unmatched_bank_lines = EXCLUDED.unmatched_bank_lines, "
                "difference = EXCLUDED.difference"
            ),
            {
                "s": statement_id,
                "sb": rec.statement_balance,
                "bb": rec.book_balance,
                "dit": rec.deposits_in_transit,
                "op": rec.outstanding_payments,
                "u": rec.unmatched_bank_lines,
                "d": rec.difference,
            },
        )
    return rec


def complete_reconciliation(engine: Engine, statement_id: uuid.UUID, *, by: str) -> Reconciliation:
    """Recompute, then sign off. The database refuses unless it ties to the cent."""
    rec = reconcile(engine, statement_id)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE ledger.reconciliation SET completed_at = clock_timestamp(), "
                "completed_by = :by WHERE statement_id = :s"
            ),
            {"s": statement_id, "by": by},
        )
    return rec
