"""Reports (decision 0020): a library of the reports the platform can run today, each one run
on the caller's scope (the portfolio or one asset) and, where it has one, a period. Every
report is a single table built once: the screen and the CSV export are written from the
same rows, so the file always says exactly what the screen says. Exports are filed under
the asset's shortcode, or under "Portfolio" when the scope holds more than one asset.

Only reports that run on data the platform holds are listed. A report that needs data the
platform does not yet hold (budgets, payables, hospitality nights) is not shown as a
placeholder; it joins the library when its data does."""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.ledger.books import NOI_EXCLUDED
from upp.web.core import SCOPE_COOKIE, Door, page
from upp.web.team import RESIDENTS_SQL, SERVICE_SQL, STATUS_WORDS, _base, team_door
from upp.web.team_detail import AGE_BUCKETS, EXPENSE_TYPES, INCOME_TYPES, aging
from upp.web.team_ledger import ACCOUNTS_SQL, _month, _months, _next, retained_row

router = APIRouter(prefix="/team/reports")

ZERO = Decimal(0)
MEANINGFUL = 10  # clocked requests before a rate is shown (decision 0016 ruling 2)


# Cells -------------------------------------------------------------------------------------
# A cell is (shown, filed): what the screen prints and what the CSV carries.


def _d(v: Decimal | None, blank_zero: bool = False) -> tuple[str, str]:
    """Whole dollars, as the operating statement reads; the file keeps the cents. A month
    with nothing posted is left blank on screen, never shown as a figure."""
    if v is None:
        return ("", "")
    if blank_zero and not v:
        return ("", "0.00")
    v = Decimal(v)
    s = f"{abs(v):,.0f}"
    return (f"-{s}" if v < 0 and s != "0" else s, f"{v:.2f}")


def _m(v: Decimal | None, blank_zero: bool = False) -> tuple[str, str]:
    """Dollars and cents."""
    if v is None or (blank_zero and not v):
        return ("", "")
    v = Decimal(v)
    return (f"{'-' if v < 0 else ''}${abs(v):,.2f}", f"{v:.2f}")


def _t(v) -> tuple[str, str]:
    s = "" if v is None else str(v)
    return (s, s)


def _pct(v: Decimal | float | None) -> tuple[str, str]:
    if v is None:
        return ("", "")
    return (f"{v:.1f}%", f"{v:.1f}")


def _row(cells: list, kind: str = "") -> dict:
    return {"cells": cells, "kind": kind}


# Scope -------------------------------------------------------------------------------------


def _scope(d: Door) -> dict:
    rows = d.rows(
        "SELECT id, shortcode, coalesce(display_name, legal_name) AS name FROM entity.entity "
        "WHERE id = ANY(:p) ORDER BY shortcode",
        p=d.team_properties,
    )
    one = rows[0] if len(rows) == 1 else None
    return {
        "assets": rows,
        "label": one["name"] if one else f"Portfolio · {len(rows)} assets",
        "prefix": f"{one['shortcode']}_" if one else "Portfolio",
        "sites": d.value(
            "SELECT count(*) FROM inventory.space WHERE property_id = ANY(:p) "
            "AND space_type = 'lot' AND retired_at IS NULL",
            p=d.team_properties,
        )
        or 0,
    }


# The reports -------------------------------------------------------------------------------


def operating_statement_12(d: Door, scope: dict, month: date) -> dict:
    """Income and operating expense by account for the twelve months ending with the
    period, from the journal, with the twelve-month total and the figure per home site."""
    first = month
    for _ in range(11):
        first = (first - timedelta(days=1)).replace(day=1)
    end = _next(month)
    months = [first]
    while len(months) < 12:
        months.append(_next(months[-1]))
    data = d.rows(
        # From the daily totals the database keeps by account (ledger.account_day,
        # decision 0070), not every journal line of the year.
        "SELECT acc.name, acc.account_type::text AS type, "
        "date_trunc('month', m.day)::date AS m, sum(m.amount) AS signed "
        "FROM ledger.account_day m "
        "JOIN ledger.entity_book b ON b.ledger_entity_id = m.ledger_entity_id "
        "JOIN ledger.account acc ON acc.id = m.account_id "
        "WHERE b.entity_id = ANY(:p) AND m.day >= :a AND m.day < :b "
        "AND acc.account_type::text = ANY(:types) AND lower(acc.name) <> ALL(:nx) "
        "GROUP BY 1, 2, 3",
        p=d.team_properties,
        a=first,
        b=end,
        types=list(INCOME_TYPES + EXPENSE_TYPES),
        nx=list(NOI_EXCLUDED),
    )
    accounts: dict[tuple[str, str], dict[date, Decimal]] = {}
    for r in data:
        side = "income" if r["type"] in INCOME_TYPES else "expense"
        amt = -r["signed"] if side == "income" else r["signed"]
        accounts.setdefault((side, r["name"]), {})[r["m"]] = amt
    sites = scope["sites"]
    rows: list[dict] = []
    totals = {}
    for side, heading in (("income", "Revenue"), ("expense", "Operating expenses")):
        names = sorted(
            (n for s, n in accounts if s == side),
            key=lambda n: -sum(accounts[(side, n)].values()),
        )
        rows.append(_row([_t(heading)] + [("", "")] * 14, "grp"))
        col = {m: ZERO for m in months}
        for n in names:
            per = accounts[(side, n)]
            t12 = sum(per.values(), ZERO)
            if not t12 and not any(per.values()):
                continue
            for m in months:
                col[m] += per.get(m, ZERO)
            rows.append(
                _row(
                    [_t(n)]
                    + [_d(per.get(m, ZERO), blank_zero=True) for m in months]
                    + [_d(t12), _d(t12 / sites if sites else None)]
                )
            )
        t = sum(col.values(), ZERO)
        totals[side] = (col, t)
        label = "Total revenue" if side == "income" else "Total operating expenses"
        rows.append(
            _row(
                [_t(label)]
                + [_d(col[m], blank_zero=True) for m in months]
                + [_d(t), _d(t / sites if sites else None)],
                "tot",
            )
        )
    inc, inc_t = totals["income"]
    exp, exp_t = totals["expense"]
    noi = {m: inc[m] - exp[m] for m in months}
    noi_t = inc_t - exp_t
    rows.append(
        _row(
            [_t("Net operating income")]
            + [_d(noi[m], blank_zero=True) for m in months]
            + [_d(noi_t), _d(noi_t / sites if sites else None)],
            "tot",
        )
    )
    if exp_t:
        rows.append(
            _row(
                [_t("NOI margin")]
                + [_pct(100 * noi[m] / inc[m] if inc[m] and exp_t else None) for m in months]
                + [_pct(100 * noi_t / inc_t if inc_t and exp_t else None), ("", "")],
                "meta",
            )
        )
    return {
        "columns": [("Account", "")]
        + [(m.strftime("%b %y"), "r hp") for m in months]
        + [("T12", "r"), ("Per site", "r")],
        "rows": rows,
        "basis": f"{months[0]:%b %Y} to {months[-1]:%b %Y} · accrual · whole dollars; "
        f"per site over {sites} home sites",
        "stem": f"OperatingStatement12Month{month:%b%Y}",
        "note": "NOI is not yet meaningful: no operating expense has posted in the period."
        if not exp_t
        else "Every figure is the journal's own for the scope; the file keeps the cents.",
    }


def trial_balance(d: Door, scope: dict, month: date) -> dict:
    """Every account's balance at the end of the period, debits and credits apart."""
    # Each asset keeps its own books; across a portfolio, accounts with the same code and
    # name are combined into one line.
    combined: dict[tuple, Decimal] = {}
    for r in d.rows(ACCOUNTS_SQL, p=d.team_properties, start=month, end=_next(month)):
        key = (r["code"], r["name"])
        combined[key] = combined.get(key, ZERO) + r["closing"]
    retained = retained_row(d, month)
    if retained:
        combined[("", retained["name"])] = retained["closing"]
    rows = []
    dr = cr = ZERO
    for (code, name), closing in sorted(combined.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        if not closing:
            continue
        debit = closing if closing > 0 else None
        credit = -closing if closing < 0 else None
        dr += debit or ZERO
        cr += credit or ZERO
        rows.append(_row([_t(code), _t(name), _m(debit), _m(credit)]))
    rows.append(_row([_t(""), _t(f"Total · {len(rows)} accounts"), _m(dr), _m(cr)], "tot"))
    end = _next(month) - timedelta(days=1)
    return {
        "columns": [("Code", ""), ("Account", ""), ("Debit", "r"), ("Credit", "r")],
        "rows": rows,
        "basis": f"Balances at {end:%B} {end.day}, {end.year} · accrual"
        + (" · accounts combined across assets by code" if len(scope["assets"]) > 1 else ""),
        "stem": f"TrialBalance{month:%b%Y}",
        "note": "Debits equal credits."
        if dr == cr
        else f"Out of balance by {_m(dr - cr)[0]}: open the general ledger for the period.",
    }


def aging_by_household(d: Door, scope: dict, month: date | None = None) -> dict:
    """Every household that owes, by days past due, newest charges matched first; any part
    no open charge explains is carried in at conversion, on its own column."""
    everyone = [dict(r) for r in d.rows(RESIDENTS_SQL, props=d.team_properties)]
    owing = sorted((r for r in everyone if r["balance"] > 0), key=lambda r: -r["balance"])
    aged = aging(d, owing)
    codes = {a["id"]: a["shortcode"] for a in scope["assets"]}
    keys = [k for k, *_ in AGE_BUCKETS] + ["carried"]
    totals = {k: ZERO for k in keys}
    rows = []
    for r in owing:
        for k in keys:
            totals[k] += r["aged"][k]
        rows.append(
            _row(
                [_t(r["site"] or "Moved out"), _t(r["names"] or r["reference"])]
                + ([_t(codes.get(r["property_id"]))] if len(codes) > 1 else [])
                + [_m(r["aged"][k], blank_zero=True) for k in keys]
                + [_m(r["balance"])]
            )
        )
    lead = [_t(""), _t(f"Total · {len(rows)} households")] + ([_t("")] if len(codes) > 1 else [])
    rows.append(_row(lead + [_m(totals[k]) for k in keys] + [_m(aged["owed"])], "tot"))
    return {
        "columns": [("Home site", ""), ("Household", "")]
        + ([("Asset", "hp")] if len(codes) > 1 else [])
        + [(label, "r hp") for _, label, *_ in AGE_BUCKETS]
        + [("Carried in", "r hp"), ("Balance", "r")],
        "rows": rows,
        "basis": f"As of {date.today():%B} {date.today().day}, {date.today().year} · "
        "days past each charge's due date",
        "stem": "AgingByHousehold",
        "note": "Each row's columns add up to its balance, and the rows to the open balance. "
        "Carried in: balance brought over at conversion whose age is not on file.",
    }


RENT_ROLL_SQL = """
SELECT cs.agreement_id, coalesce(sum(cs.amount), 0) AS monthly
  FROM agreement.charge_schedule cs
 WHERE cs.agreement_id = ANY(:ids) AND cs.frequency = 'monthly' AND cs.code NOT LIKE 'amenity\\_%'
   AND cs.effective @> current_date
 GROUP BY cs.agreement_id
"""


def rent_roll(d: Door, scope: dict, month: date | None = None) -> dict:
    """Every home site with a household, its lease status, monthly charges and balance,
    then the home sites without one."""
    everyone = [dict(r) for r in d.rows(RESIDENTS_SQL, props=d.team_properties)]
    live = [r for r in everyone if r["site"] and r["status"] != "ended"]

    monthly = (
        {
            r["agreement_id"]: r["monthly"]
            for r in d.rows(RENT_ROLL_SQL, ids=[r["id"] for r in live])
        }
        if live
        else {}
    )
    codes = {a["id"]: a["shortcode"] for a in scope["assets"]}
    many = len(codes) > 1
    live.sort(key=lambda r: (codes.get(r["property_id"], ""), r["site"]))
    rows = []
    tm = tb = ZERO
    for r in live:
        m = monthly.get(r["id"], ZERO)
        tm += m
        tb += r["balance"]
        rows.append(
            _row(
                [_t(r["site"])]
                + ([_t(codes.get(r["property_id"]))] if many else [])
                + [
                    _t(r["names"] or r["reference"]),
                    _t(STATUS_WORDS.get(r["status"], r["status"])),
                    _t(r["activated_at"].date().isoformat() if r["activated_at"] else ""),
                    _m(m),
                    _m(r["balance"]),
                ]
            )
        )
    vacant = scope["sites"] - len({(r["property_id"], r["site"]) for r in live})
    lead = [_t(f"Total · {len(rows)} households")] + ([_t("")] if many else [])
    rows.append(_row(lead + [_t(""), _t(""), _t(""), _m(tm), _m(tb)], "tot"))
    occ = 100 * (scope["sites"] - vacant) / scope["sites"] if scope["sites"] else None
    return {
        "columns": [("Home site", "")]
        + ([("Asset", "hp")] if many else [])
        + [
            ("Household", ""),
            ("Lease", "hp"),
            ("Started on platform", "hp"),
            ("Monthly charges", "r hp"),
            ("Balance", "r"),
        ],
        "rows": rows,
        "basis": f"As of {date.today():%B} {date.today().day}, {date.today().year} · "
        f"{scope['sites']} home sites, {max(vacant, 0)} without a household"
        + (f" · {occ:.1f}% occupied" if occ is not None else ""),
        "stem": "RentRoll",
        "note": "Monthly charges are the schedules in force today. A negative balance is a credit.",
    }


def response_clock(d: Door, scope: dict, month: date | None = None) -> dict:
    """Every service category's D02 §06 clocks: requests, open, past the clock now, and the
    share answered and resolved on time once ten have been clocked."""
    now = datetime.now(UTC)
    rows_in = [dict(r) for r in d.rows(SERVICE_SQL, p=d.team_properties)]
    since = now - timedelta(days=365)
    rows_in = [r for r in rows_in if r["reported_at"] >= since]
    cats: dict[str, list[dict]] = {}
    for r in rows_in:
        cats.setdefault(r["category_name"], []).append(r)

    def rate(rs: list[dict], due: str, done: str, late: str) -> tuple[str, str]:
        clocked = [r for r in rs if r[due] is not None and r[done] is not None]
        if len(clocked) < MEANINGFUL:
            return (f"{len(clocked)} of {MEANINGFUL} clocked", "")
        on = sum(1 for r in clocked if not r[late])
        return _pct(100 * on / len(clocked))

    def line(name: str, rs: list[dict], kind: str = "") -> dict:
        open_ = [r for r in rs if r["status"] in ("open", "responded")]
        past = [r for r in open_ if r["response_late"] or r["resolution_late"]]
        return _row(
            [
                _t(name),
                _t(len(rs)),
                _t(len(open_)),
                _t(len(past)),
                rate(rs, "response_due", "responded_at", "response_late"),
                rate(rs, "resolution_due", "resolved_at", "resolution_late"),
                _t(sum(1 for r in rs if r["recovery"])),
            ],
            kind,
        )

    rows = [line(n, cats[n]) for n in sorted(cats, key=lambda n: (-len(cats[n]), n))]
    rows.append(line(f"Total · {len(cats)} categories", rows_in, "tot"))
    return {
        "columns": [
            ("Category", ""),
            ("Reported", "r"),
            ("Open", "r hp"),
            ("Past the clock", "r"),
            ("Answered on time", "r"),
            ("Resolved on time", "r"),
            ("Recovery cases", "r hp"),
        ],
        "rows": rows,
        "basis": "Requests reported in the last 12 months · D02 §06 response and resolution "
        "clocks, fixed when reported",
        "stem": "ResponseClockCompliance",
        "note": f"A rate is shown once {MEANINGFUL} requests have been clocked; until then the "
        "count clocked so far is shown.",
    }


def benchmark_variance(d: Door, scope: dict, month: date | None = None) -> dict:
    """Every gap to benchmark in scope (decision 0048), one line per property and metric,
    ranked by what closing it is worth, with the benchmark's source, period and confidence."""
    from upp.benchmark import service as bench
    from upp.web.team_benchmarks import show
    from upp.web.team_portfolio import UNIT_TYPES

    data = bench.portfolio(
        d.session.connection(), d.team_properties, today=date.today(), unit_types=UNIT_TYPES
    )
    rows = []
    for s in data["gaps"]:
        m, r = s["metric"], s["reading"]
        if s["against"] == "industry":
            against = f"{r['source_name']} · {r['statistic']} · {r['period_end']:%b %Y}"
            conf = r["confidence"].capitalize()
        elif s["against"] == "peer":
            against, conf = f"Peer median of {s['peer_n']}", "Derived"
        else:
            against, conf = "Local market comps", "Derived"
        imp = s["impact"]
        rows.append(
            _row(
                [
                    _t(s["property"]["shortcode"]),
                    _t(m.label),
                    (show(m, s["ours"]), f"{s['ours']:.2f}"),
                    (show(m, s["theirs"]), f"{s['theirs']:.2f}"),
                    _t(against),
                    _t(conf),
                    _d(imp["amount"]) if imp else ("Not priced", ""),
                    _t(("a year" if imp["kind"] == "annual" else "cash, once") if imp else ""),
                    _t(s["action"].title),
                ]
            )
        )
    return {
        "columns": [
            ("Property", ""),
            ("Metric", ""),
            ("Ours", "r"),
            ("Benchmark", "r"),
            ("Against", "hp"),
            ("Confidence", "hp"),
            ("Worth", "r"),
            ("", "hp"),
            ("First action", ""),
        ],
        "rows": rows,
        "basis": "Each property against industry figures on file, its peer cohort and its "
        "local market · today",
        "stem": "BenchmarkVariance",
        "note": "Gaps overlap, so they are ranked, never added. A gap is priced from the "
        "property's own figures; synthetic figures are demonstration only."
        if rows
        else "No gaps: every property is at or ahead of each benchmark on file.",
    }


# GAAP financial statements (decision 0081) ---------------------------------------------------


def _gaap(d: Door, month: date):
    from upp.ledger.statements import build

    end = _next(month) - timedelta(days=1)
    return build(d.session, d.team_properties, month, end), end


def _gaap_basis(st, end: date, what: str) -> str:
    return f"{what} · US GAAP, accrual" + (
        f" · combined, intercompany eliminated ({_m(st.eliminated)[0]})" if st.combined else ""
    )


def _lines(rows: list[dict], xs, ncols: int) -> None:
    for x in xs:
        rows.append(_row([_t(x.name)] + [_m(x.amount)] + [("", "")] * (ncols - 2)))


def balance_sheet(d: Door, scope: dict, month: date) -> dict:
    """Assets, liabilities and equity at the end of the period, classified (ASC 210)."""
    st, end = _gaap(d, month)
    rows: list[dict] = []
    for sec in (st.current_assets, st.noncurrent_assets):
        rows.append(_row([_t(sec.title), ("", "")], "grp"))
        _lines(rows, sec.lines, 2)
        rows.append(_row([_t(f"Total {sec.title.lower()}"), _m(sec.total)], "tot"))
    rows.append(_row([_t("Total assets"), _m(st.total_assets)], "tot"))
    for sec in (st.current_liabilities, st.noncurrent_liabilities):
        rows.append(_row([_t(sec.title), ("", "")], "grp"))
        _lines(rows, sec.lines, 2)
        rows.append(_row([_t(f"Total {sec.title.lower()}"), _m(sec.total)], "tot"))
    rows.append(_row([_t("Total liabilities"), _m(st.total_liabilities)], "tot"))
    rows.append(_row([_t("Equity"), ("", "")], "grp"))
    _lines(rows, st.equity.lines, 2)
    rows.append(_row([_t("Total equity"), _m(st.equity.total)], "tot"))
    rows.append(
        _row(
            [_t("Total liabilities and equity"), _m(st.total_liabilities + st.equity.total)], "tot"
        )
    )
    return {
        "columns": [("", ""), (f"{end:%B} {end.day}, {end.year}", "r")],
        "rows": rows,
        "basis": _gaap_basis(st, end, f"At {end:%B} {end.day}, {end.year}"),
        "stem": f"BalanceSheet{month:%b%Y}",
        "note": "Assets equal liabilities and equity."
        if st.balances
        else "Assets do not equal liabilities and equity: open the trial balance.",
    }


def income_statement(d: Door, scope: dict, month: date) -> dict:
    """Revenue, operating expenses, operating income, other income and expense, and net
    income, for the month and the fiscal year to date."""
    st, end = _gaap(d, month)
    per, ytd = st.income["period"], st.income["year"]
    rows: list[dict] = []

    def section(key: str, title: str, total_label: str) -> None:
        names = list(dict.fromkeys([x.name for x in ytd[key]] + [x.name for x in per[key]]))
        if not names:
            return
        p = {x.name: x.amount for x in per[key]}
        y = {x.name: x.amount for x in ytd[key]}
        rows.append(_row([_t(title), ("", ""), ("", "")], "grp"))
        for n in names:
            rows.append(_row([_t(n), _m(p.get(n, ZERO)), _m(y.get(n, ZERO))]))
        rows.append(
            _row(
                [
                    _t(total_label),
                    _m(sum(p.values(), ZERO)),
                    _m(sum(y.values(), ZERO)),
                ],
                "tot",
            )
        )

    section("revenue", "Revenue", "Total revenue")
    section("operating_expense", "Operating expenses", "Total operating expenses")
    rows.append(
        _row(
            [
                _t("Operating income"),
                _m(st.operating_income("period")),
                _m(st.operating_income("year")),
            ],
            "tot",
        )
    )
    section("other_income", "Other income", "Total other income")
    section("other_expense", "Other expense", "Total other expense")
    rows.append(
        _row(
            [_t("Net income"), _m(st.net_income("period")), _m(st.net_income("year"))],
            "tot",
        )
    )
    fy = st.fiscal_year_start
    return {
        "columns": [
            ("", ""),
            (f"{month:%B %Y}", "r"),
            (f"{fy:%b %Y} to {end:%b %Y}", "r"),
        ],
        "rows": rows,
        "basis": _gaap_basis(st, end, f"{month:%B %Y} and fiscal year to date"),
        "stem": f"IncomeStatement{month:%b%Y}",
        "note": "Operating income is revenue less operating expenses; other income and "
        "expense (purchase discounts, exchange differences, finance charges) fall below it.",
    }


def changes_in_equity(d: Door, scope: dict, month: date) -> dict:
    """Equity at the start of the month, net income, contributions and distributions, and
    equity at the end (ASC 205-10-45-1A(d))."""
    st, end = _gaap(d, month)
    rows = []
    for i, x in enumerate(st.equity_changes):
        last = i in (0, len(st.equity_changes) - 1)
        rows.append(_row([_t(x.name), _m(x.amount)], "tot" if last else ""))
    tied = st.equity_changes[-1].amount == st.equity.total
    return {
        "columns": [("", ""), (f"{month:%B %Y}", "r")],
        "rows": rows,
        "basis": _gaap_basis(st, end, f"{month:%B %Y}"),
        "stem": f"ChangesInEquity{month:%b%Y}",
        "note": "Ends at the balance sheet's total equity."
        if tied
        else "Does not end at the balance sheet's total equity: open the trial balance.",
    }


def cash_flows(d: Door, scope: dict, month: date) -> dict:
    """Cash and restricted cash from operating, investing and financing activities, by the
    indirect method (ASC 230)."""
    st, end = _gaap(d, month)
    rows = []
    net = ZERO
    for key, title in (
        ("operating", "Operating activities"),
        ("investing", "Investing activities"),
        ("financing", "Financing activities"),
    ):
        xs = st.cash_flows[key]
        rows.append(_row([_t(title), ("", "")], "grp"))
        _lines(rows, xs, 2)
        total = sum((x.amount for x in xs), ZERO)
        net += total
        rows.append(_row([_t(f"Net cash from {title.lower()}"), _m(total)], "tot"))
    rows.append(_row([_t("Net change in cash and restricted cash"), _m(net)], "tot"))
    rows.append(_row([_t("Cash and restricted cash at the start"), _m(st.cash_opening)]))
    rows.append(_row([_t("Cash and restricted cash at the end"), _m(st.cash_closing)], "tot"))
    return {
        "columns": [("", ""), (f"{month:%B %Y}", "r")],
        "rows": rows,
        "basis": _gaap_basis(st, end, f"{month:%B %Y} · indirect method"),
        "stem": f"CashFlows{month:%b%Y}",
        "note": "Ties to the change in cash and restricted cash on the balance sheet."
        if st.cash_flows_tie
        else "Does not tie to the change in cash: open the trial balance.",
    }


# The library -------------------------------------------------------------------------------
# key: (group, title, builder, has a period)

LIBRARY = {
    "operating-statement": (
        "Financial",
        "Operating statement · 12 month",
        operating_statement_12,
        True,
    ),
    "balance-sheet": ("Financial", "Balance Sheet", balance_sheet, True),
    "income-statement": ("Financial", "Income Statement", income_statement, True),
    "changes-in-equity": ("Financial", "Statement Of Changes In Equity", changes_in_equity, True),
    "cash-flows": ("Financial", "Statement Of Cash Flows", cash_flows, True),
    "trial-balance": ("Financial", "Trial balance", trial_balance, True),
    "aging": ("Receivables", "Aging by household", aging_by_household, False),
    "rent-roll": ("Occupancy and leasing", "Rent roll", rent_roll, False),
    "response-clock": ("Service", "Response clock compliance", response_clock, False),
    "benchmark-variance": ("Benchmarks", "Benchmark Variance", benchmark_variance, False),
}
GROUPS = ["Financial", "Receivables", "Occupancy and leasing", "Service", "Benchmarks"]
# Where each report's own screen lives, for the reader who wants to act on a row.
SCREENS = {
    "trial-balance": ("/team/ledger", "Open the general ledger"),
    "balance-sheet": ("/team/ledger", "Open the general ledger"),
    "income-statement": ("/team/ledger", "Open the general ledger"),
    "changes-in-equity": ("/team/ledger", "Open the general ledger"),
    "cash-flows": ("/team/ledger", "Open the general ledger"),
    "aging": ("/team/balances", "Open the open balance"),
    "rent-roll": ("/team/residents", "Open residents"),
    "response-clock": ("/team/requests", "Open service"),
    "benchmark-variance": ("/team/benchmarks", "Open benchmarks"),
}


def _widen(d: Door, request: Request) -> None:
    """Reports run on the scope as chosen: the whole portfolio when the caller chose it (or
    has not chosen), one asset otherwise. The asset screens always open to one asset."""
    if request.cookies.get(SCOPE_COOKIE) in (None, "portfolio") and d.all_properties:
        d.team_properties = list(d.all_properties)
        d.scope = None


def _run(d: Door, key: str, month: str | None) -> tuple[dict, dict, date | None, list[date]]:
    if key not in LIBRARY:
        raise HTTPException(404)
    group, title, build, periodic = LIBRARY[key]
    scope = _scope(d)
    months = _months(d) if periodic else []
    m = _month(month, months[0] if months else None) if periodic else None
    rep = build(d, scope, m)
    rep.update(key=key, group=group, title=title, periodic=periodic)
    rep["file"] = f"{scope['prefix']}{rep['stem']}_{date.today().isoformat()}_v01.csv"
    return rep, scope, m, months


@router.get("")
def reports(
    request: Request, r: str = "operating-statement", month: str | None = None, q: str = ""
):
    """The library and the selected report, run on the caller's scope."""
    with team_door(request) as d:
        ctx = _base(d, "reports")  # the rail keeps the asset screens' own scope
        _widen(d, request)
        ctx["scope"] = d.scope
        rep, scope, m, months = _run(d, r, month)
        needle = q.strip().casefold()
        library = [
            (
                g,
                [
                    (k, v[1])
                    for k, v in LIBRARY.items()
                    if v[0] == g and (not needle or needle in v[1].casefold())
                ],
            )
            for g in GROUPS
        ]
        return page(
            request,
            "team/reports.html",
            d,
            **ctx,
            rep=rep,
            sc=scope,
            month=m,
            months=months,
            library=[(g, items) for g, items in library if items],
            total=len(LIBRARY),
            q=q,
            screen=SCREENS.get(r),
        )


@router.get("/{key}.csv")
def report_csv(request: Request, key: str, month: str | None = None):
    """Exactly the rows the screen shows, filed under the scope's shortcode."""
    with team_door(request) as d:
        _widen(d, request)
        rep, *_ = _run(d, key, month)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([label for label, _ in rep["columns"]])
    for row in rep["rows"]:
        w.writerow([filed for _, filed in row["cells"]])
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{rep["file"]}"'},
    )
