"""The general ledger in the console (decision 0018): every account with a balance for the
period, each account's lines with a running balance and the household behind each line, and
each journal entry with its lines, its source, who posted it and its place in the ledger's
hash chain (ADR 0002).

Every figure is the journal's own (ledger.journal_line), for the assets the caller can
reach. Account ids are the ledger library's integers; an account or an entry outside the
caller's assets is a 404, never an empty page."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from upp.web.core import Door, page
from upp.web.team import _base, team_door
from upp.web.team_detail import GROUP_ORDER, TYPE_GROUP

router = APIRouter(prefix="/team/ledger")

ZERO = Decimal(0)
# Accounts whose normal balance is a credit: shown as positive figures in their own sense.
CREDIT_NORMAL = {
    "PAYABLE",
    "CURRENT_LIABILITY",
    "NON_CURRENT_LIABILITY",
    "CONTROL",
    "EQUITY",
    "RECONCILIATION",
    "OPERATING_REVENUE",
    "NON_OPERATING_REVENUE",
    "CONTRA_ASSET",
}

TYPE_WORDS = {
    "BANK": "Bank",
    "RECEIVABLE": "Receivable",
    "CURRENT_ASSET": "Current asset",
    "NON_CURRENT_ASSET": "Non-current asset",
    "INVENTORY": "Inventory",
    "CONTRA_ASSET": "Contra asset",
    "PAYABLE": "Payable",
    "CURRENT_LIABILITY": "Current liability",
    "NON_CURRENT_LIABILITY": "Non-current liability",
    "CONTROL": "Control",
    "EQUITY": "Equity",
    "RECONCILIATION": "Reconciliation",
    "OPERATING_REVENUE": "Operating revenue",
    "NON_OPERATING_REVENUE": "Non-operating revenue",
    "OPERATING_EXPENSE": "Operating expense",
    "DIRECT_EXPENSE": "Direct expense",
    "OVERHEAD_EXPENSE": "Overhead expense",
    "OTHER_EXPENSE": "Other expense",
}


def _month(raw: str | None, latest: date | None) -> date:
    if raw:
        try:
            y, m = (int(x) for x in raw.split("-", 1))
            return date(y, m, 1)
        except ValueError:
            pass
    base = latest or date.today()
    return date(base.year, base.month, 1)


def _next(m: date) -> date:
    return (m.replace(day=28) + timedelta(days=4)).replace(day=1)


def _months(d: Door) -> list[date]:
    rows = d.rows(
        "SELECT DISTINCT date_trunc('month', transaction_date)::date AS m "
        "FROM ledger.journal_line WHERE entity_id = ANY(:p) ORDER BY 1 DESC",
        p=d.team_properties,
    )
    return [r["m"] for r in rows]


def _shortcodes(d: Door) -> dict:
    return {
        r["id"]: r["shortcode"]
        for r in d.rows(
            "SELECT id, shortcode FROM entity.entity WHERE id = ANY(:p)", p=d.team_properties
        )
    }


# Income and expense accounts start each fiscal year at zero: earlier years' income and
# expense roll into retained earnings (decision 0057, virtual close). The fiscal year is the
# one containing :start, from the entity's year_start month.
_JOURNAL_FY = """
WITH j AS (
    SELECT j.*,
           j.account_type::text IN ('OPERATING_REVENUE', 'NON_OPERATING_REVENUE',
               'OPERATING_EXPENSE', 'DIRECT_EXPENSE', 'OVERHEAD_EXPENSE', 'OTHER_EXPENSE')
               AS is_pl,
           make_date(extract(year FROM CAST(:start AS date))::integer
                     - CASE WHEN extract(month FROM CAST(:start AS date))
                                 >= coalesce(le.year_start, 1) THEN 0 ELSE 1 END,
                     coalesce(le.year_start, 1), 1) AS fy
      FROM ledger.journal_line j JOIN ledger.entity le ON le.id = j.ledger_entity_id
)
"""

ACCOUNTS_SQL = (
    _JOURNAL_FY
    + """
SELECT acc.id, acc.account_code AS code, acc.name, j.account_type::text AS type,
       coalesce(sum(j.signed_amount) FILTER (WHERE j.transaction_date < :start
                AND (NOT j.is_pl OR j.transaction_date >= j.fy)), 0) AS opening,
       coalesce(sum(j.signed_amount) FILTER (WHERE j.transaction_date >= :start
                AND j.transaction_date < :end AND j.signed_amount > 0), 0) AS debits,
       -coalesce(sum(j.signed_amount) FILTER (WHERE j.transaction_date >= :start
                AND j.transaction_date < :end AND j.signed_amount < 0), 0) AS credits,
       coalesce(sum(j.signed_amount) FILTER (WHERE j.transaction_date < :end
                AND (NOT j.is_pl OR j.transaction_date >= j.fy)), 0) AS closing,
       count(*) FILTER (WHERE j.transaction_date >= :start AND j.transaction_date < :end)
           AS lines
  FROM j JOIN ledger.account acc ON acc.id = j.account_id
 WHERE j.entity_id = ANY(:p)
 GROUP BY acc.id, acc.account_code, acc.name, j.account_type
HAVING coalesce(sum(j.signed_amount) FILTER (WHERE j.transaction_date < :end
                AND (NOT j.is_pl OR j.transaction_date >= j.fy)), 0) <> 0
    OR count(*) FILTER (WHERE j.transaction_date >= :start AND j.transaction_date < :end) > 0
 ORDER BY acc.account_code, acc.name
"""
)

# Prior fiscal years' income less expense, shown as one equity line.
RETAINED_SQL = (
    _JOURNAL_FY
    + """
SELECT coalesce(sum(j.signed_amount), 0) FROM j
 WHERE j.entity_id = ANY(:p) AND j.is_pl AND j.transaction_date < j.fy
"""
)


def retained_row(d: Door, start: date) -> dict | None:
    """Retained earnings from prior fiscal years, as a trial balance line, or None."""
    amount = d.value(RETAINED_SQL, p=d.team_properties, start=start)
    if not amount:
        return None
    return {
        "id": None,
        "code": None,
        "name": "Retained earnings (prior years)",
        "type": "EQUITY",
        "opening": amount,
        "debits": ZERO,
        "credits": ZERO,
        "closing": amount,
        "lines": 0,
    }


@router.get("")
def accounts(request: Request, month: str | None = None):
    """Every account with a balance or activity in the period, grouped as the trial balance
    groups them, with opening, debits, credits and closing. Debits equal credits."""
    with team_door(request) as d:
        months = _months(d)
        m = _month(month, months[0] if months else None)
        rows = [dict(r) for r in d.rows(ACCOUNTS_SQL, p=d.team_properties, start=m, end=_next(m))]
        retained = retained_row(d, m)
        if retained:
            rows.append(retained)
        groups: dict[str, list] = {}
        for r in rows:
            r["type_words"] = TYPE_WORDS.get(r["type"], r["type"])
            groups.setdefault(TYPE_GROUP.get(r["type"], "Other"), []).append(r)
        ordered = [(g, groups[g]) for g in GROUP_ORDER if g in groups]
        return page(
            request,
            "team/ledger.html",
            d,
            **_base(d, "ledger"),
            groups=ordered,
            month=m,
            months=months,
            debits=sum((r["debits"] for r in rows), ZERO),
            credits=sum((r["credits"] for r in rows), ZERO),
            closing_dr=sum((r["closing"] for r in rows if r["closing"] > 0), ZERO),
            closing_cr=-sum((r["closing"] for r in rows if r["closing"] < 0), ZERO),
            count=len(rows),
        )


LINES_SQL = """
SELECT j.id AS line_id, j.transaction_id, j.transaction_date AS at, j.signed_amount,
       j.entity_id, t.narration, t.transaction_no, t.transaction_type::text AS ttype,
       j.agreement_id, a.reference AS lease,
       coalesce((SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & '
                                   ORDER BY ap.id)
                   FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id
                  WHERE ap.agreement_id = j.agreement_id AND ap.role = 'lessee'), '') AS names,
       EXISTS (SELECT 1 FROM ledger.payment py WHERE py.transaction_id = t.id) AS is_payment,
       EXISTS (SELECT 1 FROM ledger.charge ch WHERE ch.transaction_id = t.id) AS is_charge
  FROM ledger.journal_line j
  JOIN ledger.transaction t ON t.id = j.transaction_id
  LEFT JOIN agreement.agreement a ON a.id = j.agreement_id
 WHERE j.entity_id = ANY(:p) AND j.account_id = :acc
   AND j.transaction_date >= :start AND j.transaction_date < :end
 ORDER BY j.transaction_date, j.transaction_id, j.id
"""


def source_of(narration: str, is_payment: bool, is_charge: bool) -> str:
    if narration.startswith("Opening balance"):
        return "Carried"
    if is_payment:
        return "Payment"
    if is_charge:
        return "Charge"
    return "Journal"


def _account_or_404(d: Door, account_id: int, m: date) -> dict:
    row = d.row(
        ACCOUNTS_SQL.replace(
            "WHERE j.entity_id = ANY(:p)", "WHERE j.entity_id = ANY(:p) AND acc.id = :acc"
        ),
        p=d.team_properties,
        acc=account_id,
        start=m,
        end=_next(m),
    )
    if row is None:
        known = d.value(
            "SELECT 1 FROM ledger.journal_line WHERE entity_id = ANY(:p) AND account_id = :acc "
            "LIMIT 1",
            p=d.team_properties,
            acc=account_id,
        )
        if not known:
            raise HTTPException(404, "No such account on your assets.")
        return {
            "id": account_id,
            "opening": ZERO,
            "debits": ZERO,
            "credits": ZERO,
            "closing": ZERO,
            "lines": 0,
            **dict(
                d.row(
                    "SELECT account_code AS code, name, account_type::text AS type "
                    "FROM ledger.account WHERE id = :acc",
                    acc=account_id,
                )
            ),
        }
    return dict(row)


def account_lines(d: Door, acc: dict, m: date) -> list[dict]:
    running = acc["opening"]
    out = []
    for r in d.rows(LINES_SQL, p=d.team_properties, acc=acc["id"], start=m, end=_next(m)):
        running += r["signed_amount"]
        out.append(
            {
                **dict(r),
                "debit": r["signed_amount"] if r["signed_amount"] > 0 else None,
                "credit": -r["signed_amount"] if r["signed_amount"] < 0 else None,
                "running": running,
                "source": source_of(r["narration"], r["is_payment"], r["is_charge"]),
            }
        )
    return out


@router.get("/{account_id:int}")
def account(request: Request, account_id: int, month: str | None = None):
    """One account for one period: opening, debits, credits, closing, every line with its
    running balance and household, and for the resident receivable, the tie to households."""
    with team_door(request) as d:
        months = _months(d)
        m = _month(month, months[0] if months else None)
        acc = _account_or_404(d, account_id, m)
        lines = account_lines(d, acc, m)
        tie = None
        if acc["type"] == "RECEIVABLE":
            households = d.row(
                "SELECT count(*) FILTER (WHERE b <> 0) AS n, coalesce(sum(b), 0) AS total FROM "
                "(SELECT agreement_id, sum(signed_amount) AS b FROM ledger.journal_line "
                " WHERE entity_id = ANY(:p) AND account_id = :acc AND transaction_date < :end "
                " AND agreement_id IS NOT NULL GROUP BY agreement_id) x",
                p=d.team_properties,
                acc=account_id,
                end=_next(m),
            )
            tie = {
                "households": households["n"],
                "total": households["total"],
                "difference": acc["closing"] - households["total"],
            }
        problems = d.value(
            "SELECT count(*) FROM ledger.verify_chain(ARRAY(SELECT ledger_entity_id FROM "
            "ledger.entity_book WHERE entity_id = ANY(:p)))",
            p=d.team_properties,
        )
        return page(
            request,
            "team/ledger_account.html",
            d,
            **_base(d, "ledger"),
            acc=acc,
            type_words=TYPE_WORDS.get(acc["type"], acc["type"]),
            credit_normal=acc["type"] in CREDIT_NORMAL,
            lines=lines,
            month=m,
            months=months,
            tie=tie,
            chain_ok=problems == 0,
            shortcodes=_shortcodes(d),
        )


@router.get("/{account_id:int}.csv")
def account_csv(request: Request, account_id: int, month: str | None = None):
    with team_door(request) as d:
        months = _months(d)
        m = _month(month, months[0] if months else None)
        acc = _account_or_404(d, account_id, m)
        lines = account_lines(d, acc, m)
        codes = _shortcodes(d)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(
            [
                "Date",
                "Entry",
                "Asset",
                "Source",
                "Description",
                "Household",
                "Debit",
                "Credit",
                "Balance",
            ]
        )
        w.writerow(
            [
                m.isoformat(),
                "",
                "",
                "Opening",
                "Opening balance",
                "",
                "",
                "",
                f"{acc['opening']:.2f}",
            ]
        )
        for x in lines:
            w.writerow(
                [
                    x["at"].date().isoformat(),
                    x["transaction_no"] or x["transaction_id"],
                    codes.get(x["entity_id"], ""),
                    x["source"],
                    x["narration"],
                    x["names"],
                    f"{x['debit']:.2f}" if x["debit"] else "",
                    f"{x['credit']:.2f}" if x["credit"] else "",
                    f"{x['running']:.2f}",
                ]
            )
        prefix = codes[d.team_properties[0]] if len(d.team_properties) == 1 else "PORT"
        name = f"{prefix}_GeneralLedger{acc['code']}{m.strftime('%b%Y')}_{date.today()}_v01.csv"
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )


ENTRY_LINES_SQL = """
SELECT l.id, acc.id AS account_id, acc.account_code AS code, acc.name,
       l.entry_type::text AS side, l.amount, j.entity_id,
       c.seq, c.prev_digest, c.digest,
       c.prev_digest = CASE WHEN c.entity_id IS NULL
           THEN coalesce((SELECT p.digest FROM ledger.chain p
                           WHERE p.entity_id IS NULL AND p.seq = c.seq - 1), 'GENESIS')
           ELSE coalesce((SELECT p.digest FROM ledger.chain p WHERE p.entity_id = c.entity_id
                             AND p.entity_seq = c.entity_seq - 1),
                         ledger.shard_genesis(c.entity_id)) END AS linked
  FROM ledger.ledger l
  JOIN ledger.account acc ON acc.id = l.post_account_id
  JOIN ledger.journal_line j ON j.id = l.id
  LEFT JOIN ledger.chain c ON c.ledger_id = l.id
 WHERE l.transaction_id = :t
 ORDER BY l.entry_type DESC, l.id
"""


@router.get("/entry/{transaction_id:int}")
def entry(request: Request, transaction_id: int):
    """One journal entry: its lines (debits equal credits), its source record, the household
    it belongs to, who posted it, and each line's link in the hash chain."""
    with team_door(request) as d:
        t = d.row(
            "SELECT t.id, t.transaction_date AS at, t.transaction_no, t.narration, "
            "t.reference, t.transaction_type::text AS ttype, t.entity_id FROM ledger.transaction t "
            "WHERE t.id = :t",
            t=transaction_id,
        )
        lines = [dict(r) for r in d.rows(ENTRY_LINES_SQL, t=transaction_id)]
        if t is None or not lines or any(x["entity_id"] not in d.team_properties for x in lines):
            raise HTTPException(404, "No such entry on your assets.")
        ctx = d.row(
            "SELECT c.agreement_id, a.reference AS lease, "
            "coalesce((SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & ' "
            " ORDER BY ap.id) FROM agreement.agreement_party ap JOIN identity.party p "
            " ON p.id = ap.party_id WHERE ap.agreement_id = c.agreement_id "
            " AND ap.role = 'lessee'), '') AS names "
            "FROM ledger.posting_context c LEFT JOIN agreement.agreement a "
            "ON a.id = c.agreement_id WHERE c.transaction_id = :t",
            t=transaction_id,
        )
        payment = d.row(
            "SELECT method, received_on, reference, created_by, created_at FROM ledger.payment "
            "WHERE transaction_id = :t",
            t=transaction_id,
        )
        charge = d.row(
            "SELECT code, description, due_on, created_by, created_at FROM ledger.charge "
            "WHERE transaction_id = :t LIMIT 1",
            t=transaction_id,
        )
        applied = d.rows(
            "SELECT ch.description, ch.due_on, pa.amount FROM ledger.payment_application pa "
            "JOIN ledger.charge ch ON ch.id = pa.charge_id JOIN ledger.payment py "
            "ON py.id = pa.payment_id WHERE py.transaction_id = :t ORDER BY ch.due_on",
            t=transaction_id,
        )
        debits = sum((x["amount"] for x in lines if x["side"] == "DEBIT"), ZERO)
        credits = sum((x["amount"] for x in lines if x["side"] == "CREDIT"), ZERO)
        return page(
            request,
            "team/ledger_entry.html",
            d,
            **_base(d, "ledger"),
            t=t,
            lines=lines,
            debits=debits,
            credits=credits,
            ctx=ctx,
            payment=payment,
            charge=charge,
            applied=applied,
            source=source_of(t["narration"], payment is not None, charge is not None),
            shortcodes=_shortcodes(d),
            chain_ok=all(x["seq"] is not None and x["linked"] for x in lines)
            and d.value(
                "SELECT count(*) FROM ledger.verify_chain(ARRAY[CAST(:l AS integer)])",
                l=t["entity_id"],
            )
            == 0,
        )
