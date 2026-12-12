"""The close agents (decision 0057). Each prepares one task of the procedure and returns a
workpaper: what it computed, the difference, every exception, and whether it ties.

An agent reads; it never posts, signs off, certifies or locks. Every figure comes from the
one ledger and its subledgers, so these run without a model and on any data. Where words
are wanted (a variance explained, a reconciling item described) the agent's workpaper is
the context a model drafts from, through the AI foundation (decision 0054) in the next stage,
and a person approves, edits or discards the draft."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Connection

from upp.close.procedure import month_end, year_end
from upp.ledger.statements import as_dict as gaap_dict
from upp.ledger.statements import build as gaap_build

VERSION = "4"
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
FLUX_PERCENT = Decimal("10")  # D02 v157 §19 (ruling: used as the flux threshold)
FLUX_DOLLARS = Decimal("1000")  # ruling held for Ara's veto
# IRC §6041(a): $600 through 2025; $2,000 for payments made in 2026 (OBBBA §70433, Federal
# Register 2026-07519); indexed for inflation from 2027 (§6041(h)), so later years are
# flagged to confirm the published amount.
RETURN_THRESHOLDS = {2025: Decimal("600"), 2026: Decimal("2000")}
PL_TYPES = (
    "OPERATING_REVENUE",
    "NON_OPERATING_REVENUE",
    "OPERATING_EXPENSE",
    "DIRECT_EXPENSE",
    "OVERHEAD_EXPENSE",
    "OTHER_EXPENSE",
)
REVENUE_TYPES = ("OPERATING_REVENUE", "NON_OPERATING_REVENUE")
OPERATING_EXPENSE_TYPES = ("OPERATING_EXPENSE", "DIRECT_EXPENSE", "OVERHEAD_EXPENSE")


@dataclass
class Paper:
    summary: str
    ties: bool
    difference: Decimal | None = None
    figures: dict = field(default_factory=dict)
    exceptions: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Scope:
    entity_id: object
    start: date  # first day of the period
    end: date  # last day of the period, inclusive

    @property
    def after(self) -> date:
        return self.end + timedelta(days=1)


def _q(v) -> Decimal:
    return Decimal(v or 0).quantize(CENT)


def _rows(conn: Connection, sql: str, **p) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(text(sql), p)]


def _val(conn: Connection, sql: str, **p):
    return conn.execute(text(sql), p).scalar()


def balance(conn: Connection, entity, names: tuple[str, ...], before: date) -> Decimal:
    """The debit-positive balance of the named accounts of an entity before a day."""
    return _q(
        _val(
            conn,
            "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
            "JOIN ledger.account a ON a.id = j.account_id WHERE j.entity_id = :e "
            "AND lower(a.name) = ANY(:n) AND j.transaction_date < :d",
            e=entity,
            n=[n.lower() for n in names],
            d=before,
        )
    )


def _money(v: Decimal) -> str:
    v = _q(v)
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


# Monthly agents -------------------------------------------------------------------------------


def cutoff(conn: Connection, s: Scope) -> Paper:
    """Invoices received by month end that are not yet entered to the books."""
    rows = _rows(
        conn,
        "SELECT b.id, p.organization_name AS vendor, b.number, b.bill_date, b.received_on, "
        "b.amount, b.status::text AS status FROM payables.bill b JOIN service.vendor v "
        "ON v.id = b.vendor_id JOIN identity.party p ON p.id = v.party_id "
        "WHERE b.property_id = :e AND b.received_on <= :end AND b.status IN "
        "('received', 'approved', 'held') AND b.entered_at IS NULL ORDER BY b.received_on",
        e=s.entity_id,
        end=s.end,
    )
    from upp.receivables.service import unposted_nights

    stays = [r for r in unposted_nights(conn, s.entity_id, s.after) if r["f"] < s.after]
    total = sum((_q(r["amount"]) for r in rows), ZERO)
    ex = [
        {
            "kind": "unposted_nights",
            "ref": str(r["id"]),
            "what": f"Stay {r['reference']} has nights from {r['f']:%b %-d} not posted: run "
            "the night audit before the month closes",
            "amount": "0.00",
        }
        for r in stays
    ] + [
        {
            "kind": "unentered_invoice",
            "ref": str(r["id"]),
            "what": f"{r['vendor']} invoice {r['number']} of {r['bill_date']:%b %-d}, "
            f"{_money(r['amount'])}, {r['status']}",
            "amount": str(_q(r["amount"])),
        }
        for r in rows
    ]
    words = (
        "Every invoice received in the month is entered."
        if not rows
        else f"{len(rows)} invoice(s) received by month end, {_money(total)}, are not entered: "
        "enter them, or accrue them with a close adjustment."
    )
    if stays:
        words += f" {len(stays)} in-house stay(s) have nights in the month not yet posted."
    return Paper(
        words,
        ties=not rows and not stays,
        difference=total,
        figures={
            "unentered": len(rows),
            "unentered_total": str(total),
            "unposted_stays": len(stays),
        },
        exceptions=ex,
    )


def bank(conn: Connection, s: Scope) -> Paper:
    """Every bank account open at month end has a completed reconciliation through it."""
    accounts = _rows(
        conn,
        "SELECT id, name, account_last4, purpose FROM ledger.bank_account WHERE entity_id = :e "
        "AND opened_on <= :end AND (closed_on IS NULL OR closed_on > :end) ORDER BY name",
        e=s.entity_id,
        end=s.end,
    )
    figures, ex = {"accounts": []}, []
    for a in accounts:
        rec = conn.execute(
            text(
                "SELECT st.period, r.statement_balance, r.book_balance, r.difference, "
                "r.unmatched_bank_lines, r.completed_at, r.deposits_in_transit, "
                "r.outstanding_payments FROM ledger.bank_statement st "
                "LEFT JOIN ledger.reconciliation r ON r.statement_id = st.id "
                "WHERE st.bank_account_id = :b AND st.period @> CAST(:end AS date) "
                "ORDER BY upper(st.period) DESC LIMIT 1"
            ),
            {"b": a["id"], "end": s.end},
        ).first()
        label = f"{a['name']} ending {a['account_last4']}"
        line = {"account": label, "purpose": a["purpose"]}
        if rec is None:
            ex.append(
                {
                    "kind": "no_statement",
                    "ref": str(a["id"]),
                    "what": f"{label}: no bank statement covering {s.end:%B %-d} is imported",
                }
            )
        elif rec.completed_at is None:
            line.update(difference=str(_q(rec.difference)) if rec.difference is not None else None)
            ex.append(
                {
                    "kind": "not_reconciled",
                    "ref": str(a["id"]),
                    "what": f"{label}: the reconciliation is not complete"
                    + (
                        f" (difference {_money(rec.difference)}, {rec.unmatched_bank_lines} bank "
                        "line(s) unmatched)"
                        if rec.difference is not None
                        else ""
                    ),
                }
            )
        else:
            line.update(
                statement=str(_q(rec.statement_balance)),
                book=str(_q(rec.book_balance)),
                in_transit=str(_q(rec.deposits_in_transit)),
                outstanding=str(_q(rec.outstanding_payments)),
            )
        figures["accounts"].append(line)
    if not accounts:
        ex.append({"kind": "no_account", "ref": "", "what": "No bank account is on file."})
    return Paper(
        f"All {len(accounts)} bank account(s) reconciled through {s.end:%B %-d} at a zero "
        "difference."
        if not ex
        else f"{len(ex)} bank account(s) still to reconcile through {s.end:%B %-d}.",
        ties=not ex,
        difference=ZERO if not ex else None,
        figures=figures,
        exceptions=ex,
    )


def receivables(conn: Connection, s: Scope) -> Paper:
    """Household balances (the receivables subledger, by agreement) against the receivable
    control accounts; any receivable line with no household is a reconciling item."""
    control = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :e "
            "AND account_type = 'RECEIVABLE' AND transaction_date < :d",
            e=s.entity_id,
            d=s.after,
        )
    )
    by_household = _rows(
        conn,
        "SELECT agreement_id, sum(signed_amount) AS bal FROM ledger.journal_line "
        "WHERE entity_id = :e AND account_type = 'RECEIVABLE' AND transaction_date < :d "
        "AND agreement_id IS NOT NULL GROUP BY agreement_id",
        e=s.entity_id,
        d=s.after,
    )
    sub = sum((_q(r["bal"]) for r in by_household), ZERO)
    owing = [r for r in by_household if _q(r["bal"]) > 0]
    credit = [r for r in by_household if _q(r["bal"]) < 0]
    loose = _rows(
        conn,
        "SELECT transaction_id, sum(signed_amount) AS amount FROM ledger.journal_line "
        "WHERE entity_id = :e AND account_type = 'RECEIVABLE' AND transaction_date < :d "
        "AND agreement_id IS NULL GROUP BY transaction_id HAVING sum(signed_amount) <> 0 "
        "ORDER BY transaction_id LIMIT 50",
        e=s.entity_id,
        d=s.after,
    )
    diff = control - sub
    return Paper(
        f"Household balances {_money(sub)} equal the receivable accounts {_money(control)}."
        if diff == 0
        else f"Household balances {_money(sub)} differ from the receivable accounts "
        f"{_money(control)} by {_money(diff)}: postings with no household.",
        ties=diff == 0,
        difference=diff,
        figures={
            "control": str(control),
            "households": str(sub),
            "owing": len(owing),
            "owing_total": str(sum((_q(r["bal"]) for r in owing), ZERO)),
            "prepaid": len(credit),
            "prepaid_total": str(-sum((_q(r["bal"]) for r in credit), ZERO)),
        },
        exceptions=[
            {
                "kind": "no_household",
                "ref": str(r["transaction_id"]),
                "what": f"Entry {r['transaction_id']}: {_money(r['amount'])} on a receivable "
                "account with no household",
                "amount": str(_q(r["amount"])),
            }
            for r in loose
        ],
    )


def deposits(conn: Connection, s: Scope) -> Paper:
    """Deposits held (one row per deposit received and not settled by month end) against
    the Security deposits held liability, and the trust bank against both."""
    liability = -balance(conn, s.entity_id, ("Security deposits held",), s.after)
    held = _q(
        _val(
            conn,
            "SELECT coalesce(sum(d.amount), 0) FROM ledger.deposit d "
            "JOIN agreement.agreement a ON a.id = d.agreement_id WHERE a.property_id = :e "
            "AND d.received_on <= :end AND (d.settled_on IS NULL OR d.settled_on > :end)",
            e=s.entity_id,
            end=s.end,
        )
    )
    trust_ids = [
        r["ledger_account_id"]
        for r in _rows(
            conn,
            "SELECT ledger_account_id FROM ledger.bank_account WHERE entity_id = :e "
            "AND purpose = 'security_deposits'",
            e=s.entity_id,
        )
    ]
    trust = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :e "
            "AND account_id = ANY(:a) AND transaction_date < :d",
            e=s.entity_id,
            a=trust_ids,
            d=s.after,
        )
    )
    diff = liability - held
    ex = []
    if diff:
        ex.append(
            {
                "kind": "register_vs_liability",
                "ref": "",
                "what": f"Deposits on the register {_money(held)} differ from the liability "
                f"{_money(liability)} by {_money(diff)}",
            }
        )
    if trust_ids and trust < liability:
        ex.append(
            {
                "kind": "trust_short",
                "ref": "",
                "what": f"The trust bank {_money(trust)} is below the deposits owed "
                f"{_money(liability)} by {_money(liability - trust)}",
            }
        )
    # A lease's deposit that is due and not received (decision 0084). It is no liability
    # until the money is held; this is a follow-up, not a posting.
    for r in _rows(
        conn,
        "SELECT a.reference, sum(cs.amount) - coalesce((SELECT sum(d.amount) FROM ledger.deposit d "
        "WHERE d.agreement_id = a.id AND d.received_on <= :end), 0) AS due "
        "FROM agreement.charge_schedule cs JOIN agreement.agreement a ON a.id = cs.agreement_id "
        "WHERE a.property_id = :e AND a.status IN ('active', 'notice_given') "
        "AND cs.code = 'security_deposit' AND lower(cs.effective) <= :end "
        "GROUP BY a.id, a.reference ORDER BY a.reference",
        e=s.entity_id,
        end=s.end,
    ):
        if _q(r["due"]) > 0:
            ex.append(
                {
                    "kind": "deposit_due",
                    "ref": r["reference"],
                    "what": f"{r['reference']}: security deposit of {_money(_q(r['due']))} "
                    "is due and not received",
                }
            )
    if not trust_ids and liability:
        ex.append(
            {
                "kind": "no_trust_account",
                "ref": "",
                "what": "Deposits are held but no trust bank account is on file",
            }
        )
    return Paper(
        f"Deposits held {_money(held)} equal the liability and the trust bank covers it."
        if not ex
        else "Deposits do not tie: " + "; ".join(e["what"] for e in ex) + ".",
        ties=not ex,
        difference=diff,
        figures={"liability": str(liability), "register": str(held), "trust_bank": str(trust)},
        exceptions=ex,
    )


def payables(conn: Connection, s: Scope) -> Paper:
    """Entered invoices not yet issued for payment at month end against Vendor payables."""
    control = -balance(conn, s.entity_id, ("Vendor payables",), s.after)
    issued = (
        "EXISTS (SELECT 1 FROM payables.payment_bill pb JOIN payables.payment pm "
        "ON pm.id = pb.payment_id JOIN ledger.transaction it ON it.id = pm.issue_tx "
        "WHERE pb.bill_id = b.id AND it.transaction_date < :d AND pm.status <> 'returned')"
    )
    # Invoices entered through payables, and purchase order invoices, which post to Vendor
    # payables when matched (decision 0049), whether or not their bill is entered yet.
    rows = _rows(
        conn,
        "SELECT b.id, b.number, b.amount FROM payables.bill b JOIN ledger.transaction pt "
        "ON pt.id = b.posted_tx WHERE b.property_id = :e AND b.po_invoice_id IS NULL "
        "AND pt.transaction_date < :d "
        f"AND b.status <> 'voided' AND NOT {issued} "
        "UNION ALL SELECT i.id, i.invoice_number, i.amount FROM supply.vendor_invoice i "
        "JOIN supply.purchase_order o ON o.id = i.po_id WHERE o.property_id = :e "
        "AND EXISTS (SELECT 1 FROM ledger.transaction vt WHERE vt.id = i.transaction_id "
        "AND vt.transaction_date < :d) AND NOT EXISTS "
        f"(SELECT 1 FROM payables.bill b WHERE b.po_invoice_id = i.id AND {issued})",
        e=s.entity_id,
        d=s.after,
    )
    open_total = sum((_q(r["amount"]) for r in rows), ZERO)
    in_transit = -balance(conn, s.entity_id, ("Vendor payments in transit",), s.after)
    diff = control - open_total
    return Paper(
        f"Open invoices {_money(open_total)} equal Vendor payables."
        if diff == 0
        else f"Open invoices {_money(open_total)} differ from Vendor payables "
        f"{_money(control)} by {_money(diff)}.",
        ties=diff == 0,
        difference=diff,
        figures={
            "control": str(control),
            "open_invoices": len(rows),
            "open_total": str(open_total),
            "in_transit": str(in_transit),
        },
        exceptions=[]
        if diff == 0
        else [
            {
                "kind": "payables_difference",
                "ref": "",
                "what": f"Vendor payables {_money(control)} against {len(rows)} open invoice(s) "
                f"{_money(open_total)}: {_money(diff)} unexplained",
            }
        ],
    )


def accrual(conn: Connection, s: Scope) -> Paper:
    """Goods received and not yet invoiced against the Received not invoiced account."""
    control = -balance(conn, s.entity_id, ("Received not invoiced",), s.after)
    received = _q(
        _val(
            conn,
            "SELECT coalesce(sum(r.value), 0) FROM supply.receipt r JOIN supply.purchase_order o "
            "ON o.id = r.po_id JOIN ledger.transaction t ON t.id = r.transaction_id "
            "WHERE o.property_id = :e AND t.transaction_date < :d",
            e=s.entity_id,
            d=s.after,
        )
    )
    invoiced = _q(
        _val(
            conn,
            "SELECT coalesce(sum(i.received_value), 0) FROM supply.vendor_invoice i "
            "JOIN supply.purchase_order o ON o.id = i.po_id JOIN ledger.transaction t "
            "ON t.id = i.transaction_id WHERE o.property_id = :e AND t.transaction_date < :d",
            e=s.entity_id,
            d=s.after,
        )
    )
    open_value = received - invoiced
    diff = control - open_value
    return Paper(
        f"Received not invoiced {_money(control)} equals goods received and not yet invoiced."
        if diff == 0
        else f"Received not invoiced {_money(control)} differs from goods received and not "
        f"invoiced {_money(open_value)} by {_money(diff)}.",
        ties=diff == 0,
        difference=diff,
        figures={"control": str(control), "received": str(received), "invoiced": str(invoiced)},
        exceptions=[]
        if diff == 0
        else [{"kind": "rni_difference", "ref": "", "what": f"{_money(diff)} unexplained"}],
    )


def schedules(conn: Connection, s: Scope) -> Paper:
    """Every asset in service depreciated and every prepaid month expensed through month end
    (ASC 360-10-35-4; ASC 340-10; decision 0083)."""
    from upp.capital.service import unposted
    from upp.payables.service import unamortized

    assets = unposted(conn, s.entity_id, s.end)
    prepaid = unamortized(conn, s.entity_id, s.end)
    ex = [
        {
            "kind": "depreciation_unposted",
            "ref": str(a["id"]),
            "what": f"{a['name']}: depreciation from {a['month']:%B %Y} not posted",
        }
        for a in assets
    ] + [
        {
            "kind": "prepaid_unexpensed",
            "ref": str(p["id"]),
            "what": f"Invoice {p['number']}: {p['account'].lower()} for {p['month']:%B %Y}, "
            f"{_money(p['amount'])}, not expensed",
            "amount": str(p["amount"]),
        }
        for p in prepaid
    ]
    left = sum((Decimal(p["amount"]) for p in prepaid), ZERO)
    return Paper(
        "Every asset in service is depreciated and every prepaid month expensed."
        if not ex
        else f"{len(assets)} asset(s) owe depreciation and {len(prepaid)} prepaid month(s), "
        f"{_money(left)}, are not expensed: post depreciation and prepaids.",
        ties=not ex,
        difference=left,
        figures={"assets_owing": len(assets), "prepaid_months": len(prepaid)},
        exceptions=ex,
    )


def impairment(conn: Connection, s: Scope) -> Paper:
    """The register for the year's impairment review: every asset with its carrying amount,
    for a person to judge whether events show it may not be recoverable (ASC 360-10-35-21)."""
    from upp.capital.service import register_rows

    rows = register_rows(conn, [s.entity_id])
    live = [r for r in rows if r["disposed_on"] is None]
    total = sum((r["carrying"] for r in live), ZERO)
    return Paper(
        f"{len(live)} asset(s) in service, carrying {_money(total)}, listed for the review.",
        # A judgment, never a computation: a person signs off with what the review found.
        ties=False,
        difference=ZERO,
        figures={
            "assets": [
                {"name": r["name"], "class": r["class_words"], "carrying": str(r["carrying"])}
                for r in live
            ]
        },
        exceptions=[],
    )


def accruals(conn: Connection, s: Scope) -> Paper:
    """The month's accruals so far, for a person to confirm nothing consumed in the month is
    left unbilled and unaccrued. Signed off with a note: what was accrued, or why nothing."""
    rows = _rows(
        conn,
        "SELECT a.narration, a.reversal_transaction_id IS NOT NULL AS reverses "
        "FROM close.adjustment a WHERE a.entity_id = :e AND a.month = :m ORDER BY a.at",
        e=s.entity_id,
        m=s.start,
    )
    accrued = [r["narration"] for r in rows if r["reverses"]]
    return Paper(
        f"{len(accrued)} accrual(s) posted with their reversals. Confirm every service used "
        "in the month and not yet billed (utilities, contract services) is accrued."
        if accrued
        else "No accrual posted. Confirm nothing used in the month is unbilled, or post one "
        "as a close adjustment that reverses.",
        ties=False,
        difference=ZERO,
        figures={"accruals": accrued},
        exceptions=[],
    )


def credit_losses(conn: Connection, s: Scope) -> Paper:
    """Leases far behind that are still assessed probable, the leases held on a cash basis,
    and the allowance for credit losses on other receivables against the estimate. The
    allowance is a person's estimate: the step ties once it is set for the month (or there
    is nothing to set) and no lease is waiting for an assessment."""
    from upp.receivables.collectibility import estimate

    behind = _rows(
        conn,
        "SELECT a.id, a.reference, sum(oc.open_amount) AS open, min(oc.due_on) AS oldest "
        "FROM ledger.open_charge oc JOIN ledger.charge_kind k ON k.charge_id = oc.id "
        "JOIN agreement.agreement a ON a.id = oc.agreement_id WHERE a.issuing_entity_id = :e "
        "AND k.lease_income AND oc.open_amount > 0 AND oc.due_on < :cut "
        "AND coalesce((SELECT c.probable FROM ledger.collectibility c WHERE c.agreement_id = a.id "
        "ORDER BY c.at DESC LIMIT 1), true) GROUP BY a.id, a.reference ORDER BY a.reference",
        e=s.entity_id,
        cut=s.end - timedelta(days=90),
    )
    held = _rows(
        conn,
        "SELECT a.reference, sum(r.reserved) AS reserved FROM ledger.charge_reserved r "
        "JOIN ledger.charge c ON c.id = r.charge_id JOIN agreement.agreement a "
        "ON a.id = c.agreement_id WHERE a.issuing_entity_id = :e AND r.reserved > 0 "
        "GROUP BY a.reference ORDER BY a.reference",
        e=s.entity_id,
    )
    est = estimate(conn, s.entity_id, s.end)
    needs_set = (est["open"] > 0 or est["allowance"] > 0) and not est["set"]
    ex = [
        {
            "kind": "assess_collectibility",
            "ref": r["reference"],
            "what": f"{r['reference']}: {_money(_q(r['open']))} open since {r['oldest']} and "
            "still assessed probable; assess collectibility",
        }
        for r in behind
    ]
    if needs_set:
        ex.append(
            {
                "kind": "allowance_not_set",
                "ref": "",
                "what": f"Other receivables of {_money(est['open'])} are open; set the "
                "allowance for credit losses for the month",
            }
        )
    rate = est["loss_rate"]
    return Paper(
        "Collectibility is assessed and the allowance for credit losses is set."
        if not ex
        else "; ".join(e["what"] for e in ex) + ".",
        ties=not ex,
        difference=ZERO,
        figures={
            "other_receivables_open": str(est["open"]),
            "by_age": [{"age": w, "amount": str(a)} for _k, w, a in est["buckets"]],
            "billed_12m": str(est["billed_12m"]),
            "written_off_12m": str(est["written_off_12m"]),
            "loss_rate": None if rate is None else str(rate),
            "suggested_allowance": None if est["suggested"] is None else str(est["suggested"]),
            "allowance": str(est["allowance"]),
            "leases_on_cash_basis": [
                {"lease": r["reference"], "reserved": str(_q(r["reserved"]))} for r in held
            ],
        },
        exceptions=ex,
    )


def subsequent(conn: Connection, s: Scope) -> Paper:
    """What has posted since month end, for the subsequent events review (ASC 855-10-25-1
    to 25-3): an event confirming a condition at month end is recognized in the month (a
    close adjustment); one arising after it is disclosed, not recognized."""
    n = _val(
        conn,
        "SELECT count(DISTINCT j.transaction_id) FROM ledger.journal_line j "
        "WHERE j.entity_id = :e AND j.transaction_date >= :d",
        e=s.entity_id,
        d=s.after,
    )
    return Paper(
        f"{n or 0} entr(ies) posted since month end. Review them, and anything known of a "
        "lawsuit, casualty, insolvency or sale since then: record what was found.",
        ties=False,
        difference=ZERO,
        figures={"posted_since": int(n or 0)},
        exceptions=[],
    )


def intercompany(conn: Connection, s: Scope) -> Paper:
    """Across the portfolio, every amount due from an affiliate is due to another."""
    mine_from = balance(conn, s.entity_id, ("Due from affiliates",), s.after)
    mine_to = -balance(conn, s.entity_id, ("Due to affiliates",), s.after)
    net = _q(
        _val(
            conn,
            "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
            "JOIN ledger.account a ON a.id = j.account_id WHERE lower(a.name) IN "
            "('due from affiliates', 'due to affiliates') AND j.transaction_date < :d",
            d=s.after,
        )
    )
    unpaired = _rows(
        conn,
        "SELECT c.transaction_id FROM ledger.posting_context c JOIN ledger.transaction t "
        "ON t.id = c.transaction_id JOIN ledger.entity_book b ON b.ledger_entity_id = t.entity_id "
        "WHERE b.entity_id = :e AND c.subledger = 'intercompany' AND t.transaction_date < :d "
        "AND NOT EXISTS (SELECT 1 FROM ledger.posting_context o "
        "WHERE o.transaction_id = c.counterpart_transaction_id "
        "AND o.counterpart_transaction_id = c.transaction_id)",
        e=s.entity_id,
        d=s.after,
    )
    ex = [
        {
            "kind": "unpaired",
            "ref": str(r["transaction_id"]),
            "what": f"Intercompany entry {r['transaction_id']} has no matching half",
        }
        for r in unpaired
    ]
    if net:
        ex.append(
            {
                "kind": "portfolio_out",
                "ref": "",
                "what": f"Due from and due to affiliates are out by {_money(net)} across "
                "the portfolio",
            }
        )
    return Paper(
        "Intercompany balances agree across the portfolio."
        if not ex
        else f"Intercompany does not agree: {len(ex)} item(s).",
        ties=not ex,
        difference=net,
        figures={"due_from": str(mine_from), "due_to": str(mine_to), "portfolio_net": str(net)},
        exceptions=ex,
    )


def adjustments(conn: Connection, s: Scope) -> Paper:
    """Every close adjustment in the month, with who posted it; any posting marked as one
    that did not come through the close is an exception."""
    rows = _rows(
        conn,
        "SELECT a.transaction_id, a.narration, a.at, concat_ws(' ', p.given_name, p.family_name) "
        "AS who, (SELECT sum(signed_amount) FILTER (WHERE signed_amount > 0) FROM "
        "ledger.journal_line j WHERE j.transaction_id = a.transaction_id) AS amount "
        "FROM close.adjustment a JOIN identity.party p ON p.id = a.posted_by_party "
        "WHERE a.entity_id = :e AND a.month = :m ORDER BY a.at",
        e=s.entity_id,
        m=s.start,
    )
    stray = _rows(
        conn,
        "SELECT DISTINCT j.transaction_id FROM ledger.journal_line j WHERE j.entity_id = :e "
        "AND j.subledger::text = 'close_adjustment' AND j.transaction_date >= :s "
        "AND j.transaction_date < :d AND NOT EXISTS (SELECT 1 FROM close.adjustment a "
        "WHERE a.transaction_id = j.transaction_id)",
        e=s.entity_id,
        s=s.start,
        d=s.after,
    )
    return Paper(
        f"{len(rows)} close adjustment(s) this month, each posted by a named person."
        if not stray
        else f"{len(stray)} posting(s) marked as close adjustments did not come through the close.",
        ties=not stray,
        figures={
            "adjustments": [
                {
                    "entry": r["transaction_id"],
                    "narration": r["narration"],
                    "by": r["who"],
                    "amount": str(_q(r["amount"])),
                }
                for r in rows
            ]
        },
        exceptions=[
            {
                "kind": "stray_adjustment",
                "ref": str(r["transaction_id"]),
                "what": f"Entry {r['transaction_id']} is marked as a close adjustment but "
                "has no close record",
            }
            for r in stray
        ],
    )


def _account_movements(conn: Connection, entity, start: date, after: date) -> dict[int, dict]:
    return {
        r["id"]: r
        for r in _rows(
            conn,
            "SELECT a.id, a.account_code AS code, a.name, j.account_type::text AS type, "
            "sum(j.signed_amount) FILTER (WHERE j.transaction_date >= :s) AS movement, "
            "sum(j.signed_amount) AS closing FROM ledger.journal_line j "
            "JOIN ledger.account a ON a.id = j.account_id WHERE j.entity_id = :e "
            "AND j.transaction_date < :d GROUP BY a.id, a.account_code, a.name, j.account_type",
            e=entity,
            s=start,
            d=after,
        )
    }


def _flagged(cur: Decimal, base: Decimal) -> bool:
    change = cur - base
    if abs(change) < FLUX_DOLLARS:
        return False
    return base == 0 or abs(change) * 100 / abs(base) >= FLUX_PERCENT


def _flux(conn: Connection, s: Scope, comparisons: list[tuple[str, date, date]]) -> Paper:
    current = _account_movements(conn, s.entity_id, s.start, s.after)
    bases = {
        label: _account_movements(conn, s.entity_id, start, end + timedelta(days=1))
        for label, start, end in comparisons
    }
    lines, ex = [], []
    for acc_id in sorted(set(current) | {k for b in bases.values() for k in b}):
        row = current.get(acc_id) or next(b[acc_id] for b in bases.values() if acc_id in b)
        is_pl = row["type"] in PL_TYPES
        # Income and expense compare the period's movement; the balance sheet compares
        # the closing balance.
        key = "movement" if is_pl else "closing"
        cur = _q((current.get(acc_id) or {}).get(key))
        line = {
            "account_id": acc_id,
            "code": row["code"],
            "name": row["name"],
            "type": row["type"],
            "current": str(cur),
            "against": {},
        }
        hit = []
        for label, base_rows in bases.items():
            base = _q((base_rows.get(acc_id) or {}).get(key))
            line["against"][label] = str(base)
            if _flagged(cur, base):
                pct = "" if base == 0 else f" ({(cur - base) * 100 / abs(base):+.0f}%)"
                hit.append(f"{_money(cur - base)} against {label}{pct}")
        if cur or any(Decimal(v) for v in line["against"].values()):
            lines.append(line)
        if hit:
            line["flagged"] = True
            ex.append(
                {
                    "kind": "variance",
                    "ref": str(acc_id),
                    "what": f"{row['name']}: " + "; ".join(hit),
                }
            )
    return Paper(
        "No line moved by both 10% and $1,000."
        if not ex
        else f"{len(ex)} line(s) moved by 10% and $1,000 or more: each needs its explanation "
        "before sign-off.",
        ties=not ex,
        figures={
            "lines": lines,
            "threshold_percent": str(FLUX_PERCENT),
            "threshold_dollars": str(FLUX_DOLLARS),
        },
        exceptions=ex,
    )


def flux(conn: Connection, s: Scope) -> Paper:
    prev_end = s.start - timedelta(days=1)
    prev_start = prev_end.replace(day=1)
    ly_start = s.start.replace(year=s.start.year - 1)
    return _flux(
        conn,
        s,
        [("last month", prev_start, prev_end), ("last year", ly_start, month_end(ly_start))],
    )


def integrity(conn: Connection, s: Scope) -> Paper:
    net = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
            "WHERE entity_id = :e AND transaction_date < :d",
            e=s.entity_id,
            d=s.after,
        )
    )
    # This entity's own chain (decision 0070): a property's close vouches for its books, and
    # costs the same at one property or a thousand.
    lent = _val(
        conn, "SELECT ledger_entity_id FROM ledger.entity_book WHERE entity_id = :e", e=s.entity_id
    )
    broken = _val(
        conn,
        "SELECT ledger_id FROM ledger.verify_chain(ARRAY[CAST(:l AS integer)]) LIMIT 1",
        l=lent,
    )
    head = conn.execute(
        text("SELECT seq, digest FROM ledger.chain_head(CAST(:l AS integer))"), {"l": lent}
    ).first()
    ex = []
    if net:
        ex.append(
            {
                "kind": "out_of_balance",
                "ref": "",
                "what": f"Debits and credits differ by {_money(net)}",
            }
        )
    if broken is not None:
        ex.append(
            {
                "kind": "chain_broken",
                "ref": str(broken),
                "what": f"The ledger chain does not verify at ledger row {broken}",
            }
        )
    return Paper(
        "Debits equal credits and the ledger chain verifies."
        if not ex
        else "; ".join(e["what"] for e in ex) + ".",
        ties=not ex,
        difference=net,
        figures={"chain_seq": head.seq if head else 0, "chain_digest": head.digest if head else ""},
        exceptions=ex,
    )


def statements(conn: Connection, entity, start: date, end: date) -> dict:
    """Trial balance at `end` (income and expense from the fiscal year's start, prior years
    rolled into retained earnings) and the period's income statement and scorecard."""
    after = end + timedelta(days=1)
    fy = fiscal_year_start(conn, entity, end)
    tb = _rows(
        conn,
        "SELECT a.account_code AS code, a.name, j.account_type::text AS type, "
        "sum(j.signed_amount) FILTER (WHERE j.account_type::text <> ALL(:pl) "
        "OR j.transaction_date >= :fy) AS closing, "
        "sum(j.signed_amount) FILTER (WHERE j.transaction_date >= :s) AS movement "
        "FROM ledger.journal_line j JOIN ledger.account a ON a.id = j.account_id "
        "WHERE j.entity_id = :e AND j.transaction_date < :d "
        "GROUP BY a.account_code, a.name, j.account_type ORDER BY a.account_code, a.name",
        e=entity,
        pl=list(PL_TYPES),
        fy=fy,
        s=start,
        d=after,
    )
    retained = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :e "
            "AND account_type::text = ANY(:pl) AND transaction_date < :fy",
            e=entity,
            pl=list(PL_TYPES),
            fy=fy,
        )
    )
    # NOI is operating revenue less operating expense; non-operating income and other
    # expense fall below it, into net income, now shown beside it (decision 0081).
    revenue = -sum((_q(r["movement"]) for r in tb if r["type"] == "OPERATING_REVENUE"), ZERO)
    expense = sum(
        (
            _q(r["movement"])
            for r in tb
            if r["type"] in OPERATING_EXPENSE_TYPES
            and r["name"].lower() not in ("depreciation expense", "impairment loss")
        ),
        ZERO,
    )
    net_income = -sum((_q(r["movement"]) for r in tb if r["type"] in PL_TYPES), ZERO)
    collected = -_q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line WHERE entity_id = :e "
            "AND account_type = 'RECEIVABLE' AND signed_amount < 0 AND transaction_date >= :s "
            "AND transaction_date < :d",
            e=entity,
            s=start,
            d=after,
        )
    )
    homes = _val(conn, "SELECT count(*) FROM inventory.space WHERE property_id = :e", e=entity) or 0
    rows = [
        {
            "code": r["code"],
            "name": r["name"],
            "type": r["type"],
            "closing": str(_q(r["closing"])),
            "movement": str(_q(r["movement"])),
        }
        for r in tb
        if _q(r["closing"]) or _q(r["movement"])
    ]
    if retained:
        rows.append(
            {
                "code": None,
                "name": "Retained earnings (prior years)",
                "type": "EQUITY",
                "closing": str(retained),
                "movement": "0.00",
            }
        )
    debits = sum((Decimal(r["closing"]) for r in rows if Decimal(r["closing"]) > 0), ZERO)
    credits = -sum((Decimal(r["closing"]) for r in rows if Decimal(r["closing"]) < 0), ZERO)
    return {
        "period": [str(start), str(end)],
        "fiscal_year_start": str(fy),
        "trial_balance": rows,
        "debits": str(debits),
        "credits": str(credits),
        "revenue": str(revenue),
        "expense": str(expense),
        "noi": str(revenue - expense),
        "net_income": str(net_income),
        "financial_statements": gaap_dict(gaap_build(conn, [entity], start, end)),
        "collections": str(collected),
        "homes": homes,
        "revenue_per_home": str(_q(revenue / homes)) if homes else None,
    }


def package(conn: Connection, s: Scope) -> Paper:
    st = statements(conn, s.entity_id, s.start, s.end)
    fs = st["financial_statements"]
    tied = (
        Decimal(st["debits"]) == Decimal(st["credits"])
        and fs["balance_sheet"]["balances"]
        and fs["cash_flows"]["ties"]
    )
    return Paper(
        f"Package assembled: revenue {_money(Decimal(st['revenue']))}, NOI "
        f"{_money(Decimal(st['noi']))}, collections {_money(Decimal(st['collections']))}.",
        ties=tied,
        difference=Decimal(st["debits"]) - Decimal(st["credits"]),
        figures=st,
        exceptions=[]
        if tied
        else [{"kind": "out_of_balance", "ref": "", "what": "The trial balance does not balance"}],
    )


# Yearly agents --------------------------------------------------------------------------------


def fiscal_year_start(conn: Connection, entity, on: date) -> date:
    start_month = (
        _val(
            conn,
            "SELECT coalesce(le.year_start, 1) FROM ledger.entity_book b JOIN ledger.entity le "
            "ON le.id = b.ledger_entity_id WHERE b.entity_id = :e",
            e=entity,
        )
        or 1
    )
    year = on.year if on.month >= start_month else on.year - 1
    return date(year, start_month, 1)


def months(conn: Connection, s: Scope) -> Paper:
    rows = _rows(
        conn,
        "SELECT m::date AS month, close.month_state(:e, m::date) AS state, "
        "(SELECT state FROM close.run r WHERE r.entity_id = :e AND r.kind = 'month' "
        "AND r.month = m::date) AS run FROM close.fiscal_year_months(:s) m",
        e=s.entity_id,
        s=s.start,
    )
    ex = [
        {
            "kind": "month_open",
            "ref": str(r["month"]),
            "what": f"{r['month']:%B %Y} is {r['state'].replace('_', ' ')}"
            + ("" if r["run"] == "certified" else ", not certified"),
        }
        for r in rows
        if r["state"] != "locked" or r["run"] != "certified"
    ]
    return Paper(
        "All twelve months are certified and locked."
        if not ex
        else f"{len(ex)} month(s) are not yet certified and locked.",
        ties=not ex,
        figures={
            "months": [
                {"month": str(r["month"]), "state": r["state"], "run": r["run"]} for r in rows
            ]
        },
        exceptions=ex,
    )


def equity(conn: Connection, s: Scope) -> Paper:
    after = s.after
    pl = list(PL_TYPES)
    prior = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
            "WHERE entity_id = :e AND account_type::text = ANY(:pl) "
            "AND transaction_date < :s",
            e=s.entity_id,
            pl=pl,
            s=s.start,
        )
    )
    year = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
            "WHERE entity_id = :e AND account_type::text = ANY(:pl) "
            "AND transaction_date >= :s AND transaction_date < :d",
            e=s.entity_id,
            pl=pl,
            s=s.start,
            d=after,
        )
    )
    other = _q(
        _val(
            conn,
            "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
            "WHERE entity_id = :e AND account_type::text <> ALL(:pl) "
            "AND transaction_date < :d",
            e=s.entity_id,
            pl=pl,
            d=after,
        )
    )
    distributions = balance(conn, s.entity_id, ("Owner distributions",), after)
    # Retained earnings are credit balances: prior years' and this year's net income.
    opening_re, net_income = -prior, -year
    closing_re = opening_re + net_income
    diff = other - closing_re  # assets - liabilities - other equity must equal retained earnings
    return Paper(
        f"Retained earnings {_money(opening_re)} at the start of the year plus net income "
        f"{_money(net_income)} make {_money(closing_re)}, and the books balance."
        if diff == 0
        else f"The balance sheet is out by {_money(diff)} against retained earnings.",
        ties=diff == 0,
        difference=diff,
        figures={
            "opening_retained": str(opening_re),
            "net_income": str(net_income),
            "closing_retained": str(closing_re),
            "distributions": str(distributions),
        },
        exceptions=[]
        if diff == 0
        else [{"kind": "equity_out", "ref": "", "what": f"Out by {_money(diff)}"}],
    )


def returns(conn: Connection, s: Scope) -> Paper:
    year = s.end.year
    threshold = RETURN_THRESHOLDS.get(year, RETURN_THRESHOLDS[max(RETURN_THRESHOLDS)])
    rows = _rows(
        conn,
        "SELECT v.id, p.organization_name AS vendor, sum(pm.amount) AS paid "
        "FROM payables.payment pm JOIN payables.run r ON r.id = pm.run_id "
        "JOIN service.vendor v ON v.id = pm.vendor_id JOIN identity.party p ON p.id = v.party_id "
        "WHERE r.property_id = :e AND r.issued_at >= :s AND r.issued_at < :d "
        "AND pm.status <> 'returned' GROUP BY v.id, p.organization_name ORDER BY 3 DESC",
        e=s.entity_id,
        s=s.start,
        d=s.after,
    )
    over = [r for r in rows if _q(r["paid"]) >= threshold]
    note = (
        ""
        if year in RETURN_THRESHOLDS
        else (
            f" The threshold for {year} is indexed for inflation (IRC §6041(h)): confirm the "
            "published amount before filing."
        )
    )
    return Paper(
        f"{len(over)} vendor(s) paid {_money(threshold)} or more in {year}: each is reviewed "
        "for its information return (corporations are generally exempt)." + note,
        ties=True,
        figures={
            "threshold": str(threshold),
            "year": year,
            "vendors": [{"vendor": r["vendor"], "paid": str(_q(r["paid"]))} for r in over],
        },
    )


def capital(conn: Connection, s: Scope) -> Paper:
    rows = _rows(
        conn,
        "SELECT j.transaction_id, j.transaction_date::date AS on_day, j.signed_amount, "
        "t.narration FROM ledger.journal_line j JOIN ledger.account a ON a.id = j.account_id "
        "JOIN ledger.transaction t ON t.id = j.transaction_id WHERE j.entity_id = :e "
        "AND lower(a.name) = 'capital improvements' AND j.transaction_date >= :s "
        "AND j.transaction_date < :d ORDER BY j.transaction_date",
        e=s.entity_id,
        s=s.start,
        d=s.after,
    )
    total = sum((_q(r["signed_amount"]) for r in rows), ZERO)
    return Paper(
        f"{len(rows)} capital improvement entr(ies) in the year, {_money(total)}.",
        ties=True,
        figures={
            "total": str(total),
            "entries": [
                {
                    "entry": r["transaction_id"],
                    "on": str(r["on_day"]),
                    "amount": str(_q(r["signed_amount"])),
                    "narration": r["narration"],
                }
                for r in rows
            ],
        },
    )


def annual_flux(conn: Connection, s: Scope) -> Paper:
    prior = date(s.start.year - 1, s.start.month, 1)
    return _flux(conn, s, [("last year", prior, year_end(prior))])


def annual_package(conn: Connection, s: Scope) -> Paper:
    return package(conn, s)


AGENTS: dict[str, tuple[str, Callable[[Connection, Scope], Paper]]] = {
    "cutoff": ("Cutoff Agent", cutoff),
    "bank": ("Bank Reconciliation Agent", bank),
    "receivables": ("Receivables Agent", receivables),
    "deposits": ("Deposits Agent", deposits),
    "payables": ("Payables Agent", payables),
    "accrual": ("Accrual Agent", accrual),
    "schedules": ("Depreciation And Prepaids Agent", schedules),
    "accruals": ("Accrual Review Agent", accruals),
    "subsequent": ("Subsequent Events Agent", subsequent),
    "credit_losses": ("Collectibility Agent", credit_losses),
    "impairment": ("Asset Register Agent", impairment),
    "intercompany": ("Intercompany Agent", intercompany),
    "adjustments": ("Journal Agent", adjustments),
    "flux": ("Flux Agent", flux),
    "integrity": ("Integrity Agent", integrity),
    "package": ("Package Agent", package),
    "months": ("Year Agent", months),
    "equity": ("Equity Agent", equity),
    "returns": ("Information Returns Agent", returns),
    "capital": ("Capital Agent", capital),
    "annual_flux": ("Flux Agent", annual_flux),
    "annual_package": ("Package Agent", annual_package),
}
