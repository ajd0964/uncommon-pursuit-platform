"""US GAAP financial statements from the one journal (decision 0081).

A complete set of financial statements under US GAAP is a statement of financial position,
a statement of earnings, a statement of cash flows and a statement of investments by and
distributions to owners (ASC 205-10-45-1A). This module builds all four for one entity, or
for several entities combined, from `ledger.journal_line`, and posts nothing.

Presentation rules applied here, each with its source:

- Classified balance sheet, current apart from non-current (ASC 210-10-45-1 to 45-4).
- Cash held in trust for security deposits is restricted cash, shown apart from cash
  (ASC 210-10-45-4(a)) and included with cash in the statement of cash flows (ASC 230-10-
  45-4, as amended by ASU 2016-18).
- A household's credit balance (rent paid ahead, an overpayment) is a liability to that
  household, not a reduction of other households' receivables: amounts owed by and to
  different parties are not offset (ASC 210-20-45-1). Receivables are shown before credits,
  and credits as "Prepaid rent and resident credits", household by household.
- Income and expense accounts start each fiscal year at zero; earlier years' net income is
  retained earnings, and the current year's is shown on its own line (the virtual close,
  decision 0057). No closing entry is required by GAAP: only the statements are.
- Combined statements of entities under common control eliminate intercompany balances
  (ASC 810-10-45-1 and 810-10-55-1B): every Due from affiliates and Due to affiliates line
  of an intercompany entry whose other half is also in scope is left out.
- Cash flows by the indirect method (ASC 230-10-45-28): net income adjusted by the change in
  every operating balance; capital assets are investing (ASC 230-10-45-13); owner
  contributions and distributions and long-term debt are financing (ASC 230-10-45-14, -15).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text

from upp.ledger.books import RECEIVABLE_ALLOWANCES

ZERO = Decimal(0)
CENT = Decimal("0.01")

REVENUE = ("OPERATING_REVENUE",)
OPERATING_EXPENSE = ("OPERATING_EXPENSE", "DIRECT_EXPENSE", "OVERHEAD_EXPENSE")
OTHER_INCOME = ("NON_OPERATING_REVENUE",)
OTHER_EXPENSE = ("OTHER_EXPENSE",)
PL_TYPES = REVENUE + OPERATING_EXPENSE + OTHER_INCOME + OTHER_EXPENSE

CURRENT_ASSET_TYPES = ("BANK", "RECEIVABLE", "CURRENT_ASSET", "INVENTORY")
NONCURRENT_ASSET_TYPES = ("NON_CURRENT_ASSET", "CONTRA_ASSET")
CURRENT_LIABILITY_TYPES = ("PAYABLE", "CURRENT_LIABILITY", "CONTROL", "RECONCILIATION")
NONCURRENT_LIABILITY_TYPES = ("NON_CURRENT_LIABILITY",)
EQUITY_TYPES = ("EQUITY",)

DUE_FROM = "due from affiliates"
DUE_TO = "due to affiliates"
CREDITS_LINE = "Prepaid rent and resident credits"
RESTRICTED_LINE = "Restricted cash: security deposits in trust"

# One row per journal line in scope through `end`, with the fiscal year start of its own
# entity and whether consolidation eliminates it.
_LINES = """
SELECT j.account_id, a.name, j.account_type::text AS type, j.signed_amount AS amount,
       j.transaction_date::date AS on_day, j.agreement_id,
       make_date(extract(year FROM CAST(:end AS date))::integer
                 - CASE WHEN extract(month FROM CAST(:end AS date))
                             >= coalesce(le.year_start, 1) THEN 0 ELSE 1 END,
                 coalesce(le.year_start, 1), 1) AS fy,
       coalesce(ba.is_trust, false) AS restricted,
       (lower(a.name) IN ('due from affiliates', 'due to affiliates')
        AND c.subledger = 'intercompany'
        AND EXISTS (SELECT 1 FROM ledger.transaction o
                      JOIN ledger.entity_book ob ON ob.ledger_entity_id = o.entity_id
                     WHERE o.id = c.counterpart_transaction_id
                       AND ob.entity_id = ANY(:p))) AS eliminated
  FROM ledger.journal_line j
  JOIN ledger.account a ON a.id = j.account_id
  JOIN ledger.entity le ON le.id = j.ledger_entity_id
  LEFT JOIN ledger.posting_context c ON c.transaction_id = j.transaction_id
  LEFT JOIN ledger.bank_account ba ON ba.ledger_account_id = j.account_id
 WHERE j.entity_id = ANY(:p) AND j.transaction_date < :after
"""


def q(v) -> Decimal:
    return Decimal(v or 0).quantize(CENT)


@dataclass
class Line:
    name: str
    amount: Decimal


@dataclass
class Section:
    title: str
    lines: list[Line] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((ln.amount for ln in self.lines), ZERO)


@dataclass
class Statements:
    start: date
    end: date
    fiscal_year_start: date
    combined: bool
    eliminated: Decimal
    # Balance sheet at `end`, every figure positive in its own sense.
    current_assets: Section
    noncurrent_assets: Section
    current_liabilities: Section
    noncurrent_liabilities: Section
    equity: Section
    # Income statement: the period and the fiscal year to date.
    income: dict[str, dict[str, list[Line]]]
    # Changes in equity over the period.
    equity_changes: list[Line]
    # Cash flows over the period.
    cash_flows: dict[str, list[Line]]
    cash_opening: Decimal
    cash_closing: Decimal

    @property
    def total_assets(self) -> Decimal:
        return self.current_assets.total + self.noncurrent_assets.total

    @property
    def total_liabilities(self) -> Decimal:
        return self.current_liabilities.total + self.noncurrent_liabilities.total

    @property
    def balances(self) -> bool:
        return self.total_assets == self.total_liabilities + self.equity.total

    def net_income(self, which: str = "period") -> Decimal:
        i = self.income[which]
        return (
            sum((ln.amount for ln in i["revenue"]), ZERO)
            - sum((ln.amount for ln in i["operating_expense"]), ZERO)
            + sum((ln.amount for ln in i["other_income"]), ZERO)
            - sum((ln.amount for ln in i["other_expense"]), ZERO)
        )

    def operating_income(self, which: str = "period") -> Decimal:
        i = self.income[which]
        return sum((ln.amount for ln in i["revenue"]), ZERO) - sum(
            (ln.amount for ln in i["operating_expense"]), ZERO
        )

    @property
    def cash_flows_tie(self) -> bool:
        net = sum((ln.amount for sec in self.cash_flows.values() for ln in sec), ZERO)
        return self.cash_opening + net == self.cash_closing


def _grouped(lines: list[dict]) -> dict[tuple[str, str], Decimal]:
    out: dict[tuple[str, str], Decimal] = {}
    for r in lines:
        key = (r["type"], r["name"])
        out[key] = out.get(key, ZERO) + r["amount"]
    return out


def _cash_key(r: dict) -> str:
    return RESTRICTED_LINE if r["restricted"] else "Cash"


def _position(lines: list[dict]) -> dict[str, Section]:
    """The balance sheet from the lines up to a date (P&L lines are left to the caller)."""
    ca, nca = Section("Current assets"), Section("Non-current assets")
    cl, ncl = Section("Current liabilities"), Section("Non-current liabilities")
    eq = Section("Equity")
    cash: dict[str, Decimal] = {}
    receivable: dict[str, Decimal] = {}
    credits = ZERO
    # Receivables household by household (by agreement); lines with no agreement stay whole.
    by_party: dict[tuple[str, object], Decimal] = {}
    other: dict[tuple[str, str], Decimal] = {}
    for r in lines:
        t = r["type"]
        if t in PL_TYPES:
            continue
        if t == "BANK":
            k = _cash_key(r)
            cash[k] = cash.get(k, ZERO) + r["amount"]
        elif t == "RECEIVABLE":
            key = (r["name"], r["agreement_id"])
            by_party[key] = by_party.get(key, ZERO) + r["amount"]
        else:
            other[(t, r["name"])] = other.get((t, r["name"]), ZERO) + r["amount"]
    for (name, _agreement), bal in by_party.items():
        if bal >= 0:
            receivable[name] = receivable.get(name, ZERO) + bal
        else:
            credits += -bal
    for k in ("Cash", RESTRICTED_LINE):
        if cash.get(k):
            ca.lines.append(Line(k, q(cash[k])))
    for name in sorted(receivable):
        if receivable[name]:
            ca.lines.append(Line(name, q(receivable[name])))
    for (t, name), bal in sorted(other.items(), key=lambda kv: kv[0][1]):
        if not bal:
            continue
        if t in CURRENT_ASSET_TYPES or name.lower() in RECEIVABLE_ALLOWANCES:
            # An allowance against receivables is shown in current assets, as a negative
            # line beneath what it reduces (decision 0084).
            ca.lines.append(Line(name, q(bal)))
        elif t in NONCURRENT_ASSET_TYPES:
            nca.lines.append(Line(name, q(bal)))
        elif t in CURRENT_LIABILITY_TYPES:
            cl.lines.append(Line(name, q(-bal)))
        elif t in NONCURRENT_LIABILITY_TYPES:
            ncl.lines.append(Line(name, q(-bal)))
        elif t in EQUITY_TYPES:
            eq.lines.append(Line(name, q(-bal)))
    if credits:
        cl.lines.append(Line(CREDITS_LINE, q(credits)))
    return {"ca": ca, "nca": nca, "cl": cl, "ncl": ncl, "eq": eq}


def _income(lines: list[dict]) -> dict[str, list[Line]]:
    g = _grouped(lines)
    out: dict[str, list[Line]] = {
        "revenue": [],
        "operating_expense": [],
        "other_income": [],
        "other_expense": [],
    }
    for (t, name), signed in sorted(g.items(), key=lambda kv: kv[0][1]):
        if not signed:
            continue
        if t in REVENUE:
            out["revenue"].append(Line(name, q(-signed)))
        elif t in OPERATING_EXPENSE:
            out["operating_expense"].append(Line(name, q(signed)))
        elif t in OTHER_INCOME:
            out["other_income"].append(Line(name, q(-signed)))
        elif t in OTHER_EXPENSE:
            out["other_expense"].append(Line(name, q(signed)))
    return out


def _classify_flow(t: str, name: str) -> str:
    n = name.lower()
    if n == DUE_FROM:
        return "investing"
    if n == DUE_TO or t in NONCURRENT_LIABILITY_TYPES or t in EQUITY_TYPES:
        return "financing"
    if t == "NON_CURRENT_ASSET":
        return "investing"
    return "operating"


def build(conn, entity_ids: list[uuid.UUID], start: date, end: date) -> Statements:
    """The four statements for the entities in scope, for the period `start` to `end`
    inclusive, the balance sheet at `end`."""
    after = end + timedelta(days=1)
    raw = [
        dict(r)
        for r in conn.execute(text(_LINES), {"p": list(entity_ids), "end": end, "after": after})
        .mappings()
        .all()
    ]
    eliminated = sum((abs(r["amount"]) for r in raw if r["eliminated"]), ZERO) / 2
    rows = [r for r in raw if not r["eliminated"]]
    fy = min((r["fy"] for r in rows), default=date(end.year, 1, 1))

    # Balance sheet at the end: P&L of earlier fiscal years is retained earnings; this year's
    # is net income to date.
    pos = _position(rows)
    prior = -sum(
        (r["amount"] for r in rows if r["type"] in PL_TYPES and r["on_day"] < r["fy"]), ZERO
    )
    ytd_lines = [r for r in rows if r["type"] in PL_TYPES and r["on_day"] >= r["fy"]]
    ytd = -sum((r["amount"] for r in ytd_lines), ZERO)
    eq = pos["eq"]
    if prior:
        eq.lines.append(Line("Retained earnings", q(prior)))
    if ytd:
        eq.lines.append(Line("Net income, year to date", q(ytd)))

    period_lines = [r for r in rows if r["type"] in PL_TYPES and r["on_day"] >= start]
    income = {"period": _income(period_lines), "year": _income(ytd_lines)}

    # Opening position for the equity and cash flow statements.
    before = [r for r in rows if r["on_day"] < start]
    opening_equity = -sum(
        (r["amount"] for r in before if r["type"] in EQUITY_TYPES or r["type"] in PL_TYPES), ZERO
    )
    in_period = [r for r in rows if r["on_day"] >= start]
    net_income = -sum((r["amount"] for r in period_lines), ZERO)
    changes: list[Line] = [Line("Equity at the start of the period", q(opening_equity))]
    changes.append(Line("Net income", q(net_income)))
    for (t, name), signed in sorted(_grouped(in_period).items(), key=lambda kv: kv[0][1]):
        if t in EQUITY_TYPES and signed:
            changes.append(Line(name, q(-signed)))
    closing_equity = sum((ln.amount for ln in changes), ZERO)
    changes.append(Line("Equity at the end of the period", q(closing_equity)))

    # Cash flows, indirect: the change in every balance other than cash, by activity. A
    # household's credit moves with receivables (both are operating).
    flows: dict[str, list[Line]] = {"operating": [Line("Net income", q(net_income))]}
    flows["investing"], flows["financing"] = [], []
    for (t, name), signed in sorted(_grouped(in_period).items(), key=lambda kv: kv[0][1]):
        if t in PL_TYPES or t == "BANK" or not signed:
            continue
        activity = _classify_flow(t, name)
        if t in EQUITY_TYPES:
            label = name
        elif t == "CONTRA_ASSET":
            # A contra asset grows with a credit (depreciation, an allowance): added back.
            label = f"{'Decrease' if signed > 0 else 'Increase'} in {name.lower()}"
        elif t in CURRENT_ASSET_TYPES or t in NONCURRENT_ASSET_TYPES:
            label = f"{'Increase' if signed > 0 else 'Decrease'} in {name.lower()}"
        else:
            label = f"{'Decrease' if signed > 0 else 'Increase'} in {name.lower()}"
        flows[activity].append(Line(label, q(-signed)))
    cash_opening = sum((r["amount"] for r in before if r["type"] == "BANK"), ZERO)
    cash_closing = sum((r["amount"] for r in rows if r["type"] == "BANK"), ZERO)

    return Statements(
        start=start,
        end=end,
        fiscal_year_start=fy,
        combined=len(set(entity_ids)) > 1,
        eliminated=q(eliminated),
        current_assets=pos["ca"],
        noncurrent_assets=pos["nca"],
        current_liabilities=pos["cl"],
        noncurrent_liabilities=pos["ncl"],
        equity=eq,
        income=income,
        equity_changes=changes,
        cash_flows=flows,
        cash_opening=q(cash_opening),
        cash_closing=q(cash_closing),
    )


def as_dict(st: Statements) -> dict:
    """The statements as plain figures, for the close package's workpaper."""

    def lines(xs):
        return [{"name": x.name, "amount": str(x.amount)} for x in xs]

    return {
        "basis": "US GAAP, accrual",
        "period": [str(st.start), str(st.end)],
        "fiscal_year_start": str(st.fiscal_year_start),
        "combined": st.combined,
        "intercompany_eliminated": str(st.eliminated),
        "balance_sheet": {
            "current_assets": lines(st.current_assets.lines),
            "noncurrent_assets": lines(st.noncurrent_assets.lines),
            "total_assets": str(st.total_assets),
            "current_liabilities": lines(st.current_liabilities.lines),
            "noncurrent_liabilities": lines(st.noncurrent_liabilities.lines),
            "total_liabilities": str(st.total_liabilities),
            "equity": lines(st.equity.lines),
            "total_equity": str(st.equity.total),
            "balances": st.balances,
        },
        "income_statement": {
            k: {sec: lines(v) for sec, v in st.income[k].items()}
            | {
                "operating_income": str(st.operating_income(k)),
                "net_income": str(st.net_income(k)),
            }
            for k in ("period", "year")
        },
        "changes_in_equity": lines(st.equity_changes),
        "cash_flows": {k: lines(v) for k, v in st.cash_flows.items()}
        | {
            "cash_opening": str(st.cash_opening),
            "cash_closing": str(st.cash_closing),
            "ties": st.cash_flows_tie,
        },
    }
