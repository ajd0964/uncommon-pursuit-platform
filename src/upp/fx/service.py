"""Foreign-currency postings, revaluation and translation (decision 0061; ASC 830).

- An entity keeps its books in its functional currency. A posting in another currency is
  converted at the spot rate of its date; the ledger holds the functional amount and
  `fx.posting` holds the original currency, amount and rate beside it.
- At each balance sheet date every monetary account held in a foreign currency is restated
  at the closing rate and the difference posts to Foreign exchange gain or loss
  (ASC 830-20-35-2). Non-monetary accounts keep their historical rate.
- An entity whose functional currency is not its reporting currency translates: assets and
  liabilities at the closing rate, income and expense at the period's average rate, equity
  at historical rates, the difference being the cumulative translation adjustment in other
  comprehensive income (ASC 830-30-45-3). Translation is reporting; it posts nothing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import text

from upp.fx.rates import Rate, rate_for
from upp.ledger.books import Books, ensure_account, post
from upp.locale.formats import round_minor

FX_ACCOUNT = "Foreign exchange gain or loss"
PL_TYPES = (
    "OPERATING_REVENUE",
    "NON_OPERATING_REVENUE",
    "OPERATING_EXPENSE",
    "DIRECT_EXPENSE",
    "OVERHEAD_EXPENSE",
    "OTHER_EXPENSE",
)
ZERO = Decimal(0)


class ForeignPostingRefused(ValueError):
    pass


class EquityHistoryMissing(LookupError):
    pass


def _conn(s):
    return s.connection()


def currencies_of(conn, entity_id: uuid.UUID) -> tuple[str, str]:
    """(functional, reporting) for an entity; USD and USD when none is recorded."""
    row = conn.execute(
        text("SELECT fx.functional_of(:e), fx.reporting_of(:e)"), {"e": entity_id}
    ).one()
    return row[0], row[1]


def set_currencies(conn, entity_id: uuid.UUID, functional: str, reporting: str) -> None:
    conn.execute(
        text(
            "INSERT INTO fx.entity_currency (entity_id, functional, reporting) "
            "VALUES (:e, :f, :r) ON CONFLICT (entity_id) DO UPDATE "
            "SET functional = EXCLUDED.functional, reporting = EXCLUDED.reporting"
        ),
        {"e": entity_id, "f": functional, "r": reporting},
    )


def denomination(conn, account_id: int) -> tuple[str, bool] | None:
    row = conn.execute(
        text("SELECT currency, monetary FROM fx.account_currency WHERE ledger_account_id = :a"),
        {"a": account_id},
    ).first()
    return (row[0], row[1]) if row else None


def hold_in(
    s, books: Books, label: str, kind: Account.AccountType, currency: str, *, monetary: bool = True
) -> Account:
    """Open an account held in a foreign currency (a Canadian bank account, a receivable
    from a guest billed in euros). Its functional balance is restated at each revaluation."""
    functional, _ = currencies_of(_conn(s), books.entity_id)
    if currency == functional:
        raise ForeignPostingRefused(f"{currency} is the entity's functional currency")
    a = Account(
        name=label,
        account_type=kind,
        currency_id=books.currency.id,
        entity_id=books.ledger_entity.id,
    )
    s.add(a)
    s.flush()
    books.accounts[label] = a
    _conn(s).execute(
        text(
            "INSERT INTO fx.account_currency (ledger_account_id, currency, monetary) "
            "VALUES (:a, :c, :m)"
        ),
        {"a": a.id, "c": currency, "m": monetary},
    )
    return a


def _signed_by_account(conn, transaction_id: int) -> dict[int, Decimal]:
    rows = conn.execute(
        text(
            "SELECT account_id, sum(signed_amount) FROM ledger.journal_line "
            "WHERE transaction_id = :t GROUP BY account_id"
        ),
        {"t": transaction_id},
    ).all()
    return {r[0]: Decimal(r[1]) for r in rows}


def post_foreign(
    s,
    books: Books,
    kind,
    main: Account,
    lines: list[tuple[Account, Decimal | str]],
    *,
    currency: str,
    on: date,
    narration: str,
    subledger: str,
    credited: bool | None = None,
    **context,
):
    """Post a transaction whose amounts are in `currency`, converted at the spot rate of
    `on`. Every account in it that is held in a foreign currency must be held in this one.
    Returns (transaction, rate)."""
    conn = _conn(s)
    functional, _ = currencies_of(conn, books.entity_id)
    if currency == functional:
        raise ForeignPostingRefused("post amounts in the functional currency with books.post")
    for account in [main] + [a for a, _ in lines]:
        held = denomination(conn, account.id)
        if held and held[0] != currency:
            raise ForeignPostingRefused(f"{account.name} is held in {held[0]}, not {currency}")
    r: Rate = rate_for(conn, currency, functional, on, "spot")
    converted = [(a, round_minor(Decimal(x) * r.rate, functional)) for a, x in lines]
    foreign = {a.id: Decimal(x) for a, x in lines}
    foreign[main.id] = sum((Decimal(x) for _, x in lines), ZERO)
    t = post(
        s,
        kind,
        main,
        converted,
        narration=narration,
        subledger=subledger,
        when=datetime.combine(on, time(12)),
        credited=credited,
        **context,
    )
    for account_id, signed in _signed_by_account(conn, t.id).items():
        sign = Decimal(-1) if signed < 0 else Decimal(1)
        conn.execute(
            text(
                "INSERT INTO fx.posting (transaction_id, ledger_account_id, currency, "
                "foreign_amount, rate, rate_id, functional_amount) "
                "VALUES (:t, :a, :c, :f, :r, :rid, :fn)"
            ),
            {
                "t": t.id,
                "a": account_id,
                "c": currency,
                "f": sign * abs(foreign.get(account_id, ZERO)),
                "r": r.rate,
                "rid": r.id,
                "fn": signed,
            },
        )
    return t, r


# Revaluation ------------------------------------------------------------------------------


@dataclass
class RevaluationLine:
    account_id: int
    name: str
    currency: str
    foreign_balance: Decimal
    rate: Decimal
    rate_id: uuid.UUID
    carrying: Decimal
    restated: Decimal

    @property
    def difference(self) -> Decimal:
        return self.restated - self.carrying


_FOREIGN_ACCOUNTS = """
SELECT ac.ledger_account_id AS id, a.name, ac.currency,
       coalesce((SELECT sum(p.foreign_amount) FROM fx.posting p
                   JOIN ledger.transaction t ON t.id = p.transaction_id
                  WHERE p.ledger_account_id = ac.ledger_account_id
                    AND t.transaction_date < :end), 0) AS foreign_balance,
       coalesce((SELECT sum(j.signed_amount) FROM ledger.journal_line j
                  WHERE j.account_id = ac.ledger_account_id
                    AND j.transaction_date < :end), 0) AS carrying,
       (SELECT count(*) FROM ledger.journal_line j
         WHERE j.account_id = ac.ledger_account_id AND j.transaction_date < :end
           AND NOT EXISTS (SELECT 1 FROM fx.posting p WHERE p.transaction_id = j.transaction_id
                             AND p.ledger_account_id = j.account_id)) AS unconverted
  FROM fx.account_currency ac
  JOIN ledger.account a ON a.id = ac.ledger_account_id
  JOIN ledger.entity_book b ON b.ledger_entity_id = a.entity_id
 WHERE b.entity_id = :e AND ac.monetary
 ORDER BY a.name
"""


def revaluation_preview(conn, entity_id: uuid.UUID, as_of: date) -> list[RevaluationLine]:
    """What a revaluation at `as_of` would restate, without posting anything."""
    functional, _ = currencies_of(conn, entity_id)
    end = as_of + timedelta(days=1)
    out = []
    for row in conn.execute(text(_FOREIGN_ACCOUNTS), {"e": entity_id, "end": end}).mappings():
        if row["unconverted"]:
            raise ForeignPostingRefused(
                f"{row['name']} has {row['unconverted']} posting(s) without their "
                f"{row['currency']} amount; post to it with post_foreign only"
            )
        r = rate_for(conn, row["currency"], functional, as_of, "closing")
        out.append(
            RevaluationLine(
                row["id"],
                row["name"],
                row["currency"],
                Decimal(row["foreign_balance"]),
                r.rate,
                r.id,
                Decimal(row["carrying"]),
                round_minor(Decimal(row["foreign_balance"]) * r.rate, functional),
            )
        )
    return out


def revalue(s, books: Books, as_of: date) -> uuid.UUID:
    """Restate every foreign-currency monetary account at the closing rate of `as_of` and
    post each difference to Foreign exchange gain or loss. Each run posts the difference
    from the last, so nothing reverses the next day. Returns the revaluation's id."""
    conn = _conn(s)
    lines = revaluation_preview(conn, books.entity_id, as_of)
    gain_loss = ensure_account(s, books, FX_ACCOUNT)
    net = sum((x.difference for x in lines), ZERO)
    rid = conn.execute(
        text("INSERT INTO fx.revaluation (entity_id, as_of, net) VALUES (:e, :d, :n) RETURNING id"),
        {"e": books.entity_id, "d": as_of, "n": net},
    ).scalar_one()
    for x in lines:
        tid = None
        if x.difference:
            account = s.get(Account, x.account_id)
            t = post(
                s,
                JournalEntry,
                gain_loss,
                [(account, abs(x.difference))],
                narration=f"Revaluation of {x.name} at {x.rate:.6f} {x.currency}",
                subledger="general",
                when=datetime.combine(as_of, time(23, 59)),
                credited=x.difference > 0,
            )
            tid = t.id
            conn.execute(
                text(
                    "INSERT INTO fx.posting (transaction_id, ledger_account_id, currency, "
                    "foreign_amount, rate, rate_id, functional_amount) "
                    "VALUES (:t, :a, :c, 0, :r, :rid, :fn)"
                ),
                {
                    "t": tid,
                    "a": x.account_id,
                    "c": x.currency,
                    "r": x.rate,
                    "rid": x.rate_id,
                    "fn": x.difference,
                },
            )
        conn.execute(
            text(
                "INSERT INTO fx.revaluation_line (revaluation_id, ledger_account_id, currency, "
                "foreign_balance, rate, rate_id, carrying, restated, difference, transaction_id) "
                "VALUES (:r, :a, :c, :fb, :rate, :rid, :car, :res, :d, :t)"
            ),
            {
                "r": rid,
                "a": x.account_id,
                "c": x.currency,
                "fb": x.foreign_balance,
                "rate": x.rate,
                "rid": x.rate_id,
                "car": x.carrying,
                "res": x.restated,
                "d": x.difference,
                "t": tid,
            },
        )
    return rid


# Translation ------------------------------------------------------------------------------


@dataclass
class Translated:
    functional: str
    reporting: str
    start: date
    as_of: date
    closing_rate: Decimal
    average_rate: Decimal
    rows: list[dict] = field(default_factory=list)
    cta: Decimal = ZERO

    @property
    def total(self) -> Decimal:
        return sum((r["reporting_amount"] for r in self.rows), ZERO) + self.cta


_BALANCES = """
SELECT j.account_id, a.name, a.account_code AS code, j.account_type::text AS type,
       sum(j.signed_amount) FILTER (WHERE j.transaction_date < :end
           AND (j.account_type::text <> ALL(:pl) OR j.transaction_date >= :start)) AS amount,
       sum(j.signed_amount) FILTER (WHERE j.transaction_date < :start
           AND j.account_type::text = ANY(:pl)) AS prior_pl
  FROM ledger.journal_line j JOIN ledger.account a ON a.id = j.account_id
 WHERE j.entity_id = :e
 GROUP BY j.account_id, a.name, a.account_code, j.account_type
 ORDER BY a.account_code, a.name
"""


def _history(conn, entity_id, account_id, as_of):
    return conn.execute(
        text(
            "SELECT functional_amount, reporting_amount FROM fx.equity_history "
            "WHERE entity_id = :e AND ledger_account_id IS NOT DISTINCT FROM :a "
            "AND as_of <= :d ORDER BY as_of DESC, recorded_at DESC LIMIT 1"
        ),
        {"e": entity_id, "a": account_id, "d": as_of},
    ).first()


def record_equity_history(
    conn, entity_id, account_id: int | None, as_of: date, functional_amount, reporting_amount
) -> None:
    conn.execute(
        text(
            "INSERT INTO fx.equity_history (entity_id, ledger_account_id, as_of, "
            "functional_amount, reporting_amount) VALUES (:e, :a, :d, :f, :r)"
        ),
        {
            "e": entity_id,
            "a": account_id,
            "d": as_of,
            "f": Decimal(functional_amount),
            "r": Decimal(reporting_amount),
        },
    )


def translate(conn, entity_id: uuid.UUID, start: date, as_of: date) -> Translated:
    """The entity's trial balance at `as_of` in its reporting currency, with income and
    expense from `start` (the fiscal year's first day) and the cumulative translation
    adjustment that makes it balance."""
    functional, reporting = currencies_of(conn, entity_id)
    if functional == reporting:
        closing = average = Decimal(1)
    else:
        closing = rate_for(conn, functional, reporting, as_of, "closing").rate
        average = rate_for(conn, functional, reporting, as_of, "average", max_age_days=None).rate
    out = Translated(functional, reporting, start, as_of, closing, average)
    params = {
        "e": entity_id,
        "start": start,
        "end": as_of + timedelta(days=1),
        "pl": list(PL_TYPES),
    }
    prior = ZERO
    missing = []

    def at_history(account_id, name, amount):
        if functional == reporting:
            return amount, Decimal(1), "same currency"
        h = _history(conn, entity_id, account_id, as_of)
        if h is None or Decimal(h.functional_amount) != amount:
            missing.append(name)
            return ZERO, None, "historical"
        rate = (Decimal(h.reporting_amount) / amount) if amount else Decimal(0)
        return round_minor(Decimal(h.reporting_amount), reporting), rate, "historical"

    for r in conn.execute(text(_BALANCES), params).mappings():
        prior += Decimal(r["prior_pl"] or 0)
        amount = Decimal(r["amount"] or 0)
        if not amount:
            continue
        if r["type"] in PL_TYPES:
            rep, rate, basis = round_minor(amount * average, reporting), average, "average"
        elif r["type"] == "EQUITY":
            rep, rate, basis = at_history(r["account_id"], r["name"], amount)
        else:
            rep, rate, basis = round_minor(amount * closing, reporting), closing, "closing"
        out.rows.append(
            {
                "account_id": r["account_id"],
                "code": r["code"],
                "name": r["name"],
                "type": r["type"],
                "functional_amount": amount,
                "rate": rate,
                "basis": basis,
                "reporting_amount": rep,
            }
        )
    if prior:
        rep, rate, basis = at_history(None, "Retained earnings (prior years)", prior)
        out.rows.append(
            {
                "account_id": None,
                "code": None,
                "name": "Retained earnings (prior years)",
                "type": "EQUITY",
                "functional_amount": prior,
                "rate": rate,
                "basis": basis,
                "reporting_amount": rep,
            }
        )
    if missing:
        raise EquityHistoryMissing(
            "record the historical reporting amount of: " + ", ".join(sorted(missing))
        )
    out.cta = -sum((r["reporting_amount"] for r in out.rows), ZERO)
    return out
