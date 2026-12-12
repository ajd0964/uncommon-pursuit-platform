"""The written close procedure (decision 0057). One version at a time; a run records the
version it was opened under, so a change to the procedure never rewrites a past close.

Each step names its phase, who prepares it (an agent's code, or None for a person's act),
the business day after period end by which it is due (ruling held for Ara's veto: certify
by business day 10, so a quarter's last month closes about two weeks after quarter-end and
the D06 §06 quarterly report can meet its 30-day target), and what it traces to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

VERSION = "2026-12-12.2"


@dataclass(frozen=True)
class Step:
    code: str
    phase: str
    title: str
    agent: str | None  # None: a person's act
    business_day: int
    trace: str
    ties_when: str


MONTH: tuple[Step, ...] = (
    Step(
        "M01",
        "Cutoff",
        "Invoices And Receipts Cut Off",
        "cutoff",
        2,
        "D17 v94 §14 (invoices to the central accounting lead the same day); cohort: "
        "Yardi pre-close (REdirect 2026-03-03); ASC 606-10-25-27 (a night is earned when "
        "stayed, decision 0081)",
        "No invoice received in the month is left unentered, and every night stayed is posted",
    ),
    Step(
        "M02",
        "Cutoff",
        "Soft Close The Month",
        None,
        3,
        "Cohort: Yardi lock and restrict late entries (JMCO); Sage Intacct close books",
        "A person soft closes: the subledgers stop and only close adjustments post",
    ),
    Step(
        "M03",
        "Reconcile",
        "Bank Reconciliations",
        "bank",
        5,
        "Register F05.06; AI register A25; cohort: BlackLine Verity Prepare",
        "Every bank account reconciled through month end at a zero difference",
    ),
    Step(
        "M04",
        "Reconcile",
        "Resident Receivables Tie-Out",
        "receivables",
        5,
        "Cohort: Yardi aged receivables to trial balance (REdirect 2026-03-03)",
        "Household balances equal the receivable control accounts",
    ),
    Step(
        "M05",
        "Reconcile",
        "Security Deposits Tie-Out",
        "deposits",
        5,
        "D17 v94 §14 security deposit accounting; MCL 554.604 trust account; cohort: "
        "Yardi security deposit reconciliation",
        "Deposits held equal the liability, and the trust bank covers it",
    ),
    Step(
        "M06",
        "Reconcile",
        "Payables Tie-Out",
        "payables",
        5,
        "Decision 0050 (seven stages); D07 v68 §06 payment within terms",
        "Entered, unissued invoices equal Vendor payables",
    ),
    Step(
        "M07",
        "Reconcile",
        "Received Not Invoiced",
        "accrual",
        6,
        "Decision 0049 (three-way match)",
        "Goods received and not yet invoiced equal the account",
    ),
    Step(
        "M08",
        "Reconcile",
        "Intercompany",
        "intercompany",
        6,
        "Decision 0002 (intercompany halves posted together)",
        "Due from affiliates equals due to affiliates across the portfolio",
    ),
    Step(
        "M09",
        "Review",
        "Close Adjustments Review",
        "adjustments",
        7,
        "Cohort: Yardi journal entry approvals before the period closes (JMCO)",
        "Every close adjustment is listed with the person who posted it",
    ),
    Step(
        "M10",
        "Review",
        "Flux Analysis",
        "flux",
        7,
        "D06 v64 §06 (every variance is explained); D02 v157 §19 (variances over 10%); "
        "AI register A27; cohort: BlackLine Verity Flux, Numeric thresholds",
        "Every line over 10% and $1,000 against last month or last year is explained",
    ),
    Step(
        "M11",
        "Review",
        "Trial Balance And Ledger Chain",
        "integrity",
        8,
        "Decision 0002 (own SHA-256 chain)",
        "Debits equal credits and the ledger chain verifies",
    ),
    Step(
        "M12",
        "Report",
        "Close Package",
        "package",
        8,
        "D12 v87 §11 (collections, revenue per home, expense variance, NOI); D17 v94 §14 "
        "(financial statements kept permanently)",
        "Trial balance, statements and scorecard figures are assembled",
    ),
    Step(
        "M13",
        "Cutoff",
        "Depreciation And Prepaids",
        "schedules",
        2,
        "ASC 360-10-35-4 (depreciation); ASC 340-10 (prepaid expense); decision 0083",
        "Every asset in service is depreciated and every prepaid month expensed through month end",
    ),
    Step(
        "M14",
        "Review",
        "Accrued Expenses",
        "accruals",
        7,
        "Accrual basis: expense in the month incurred (decision 0083); close adjustment with "
        "reversal",
        "Every service consumed in the month and not yet billed (utilities, contract "
        "services) is accrued, or a person records that none is owed",
    ),
    Step(
        "M15",
        "Review",
        "Subsequent Events",
        "subsequent",
        9,
        "ASC 855-10-25-1 to 25-3 (decision 0083)",
        "Events after month end and before certification are reviewed: recognized if they "
        "confirm a condition at month end, disclosed if they arose after it",
    ),
    Step(
        "M16",
        "Review",
        "Collectibility And Credit Losses",
        "credit_losses",
        7,
        "ASC 842-30-25-12, 25-13 (lease collectibility); ASC 326-20-30-1, 35-8 (credit losses "
        "on other receivables); decision 0084",
        "Every lease more than 90 days behind is assessed for collectibility, and the "
        "allowance for credit losses on other receivables is set for the month with its basis",
    ),
)

YEAR: tuple[Step, ...] = (
    Step(
        "Y01",
        "Confirm",
        "Twelve Months Certified",
        "months",
        15,
        "D17 v94 S-03 (year-end close support from Week 9 of Q4)",
        "Every month of the fiscal year is certified and locked",
    ),
    Step(
        "Y02",
        "Reconcile",
        "Retained Earnings Rollforward",
        "equity",
        15,
        "Cohort: Sage Intacct virtual close; Yardi year-end close",
        "Prior retained earnings plus the year's net income balance the books",
    ),
    Step(
        "Y03",
        "Reconcile",
        "Information Returns",
        "returns",
        15,
        "IRC §6041(a): $2,000 for 2026 payments (Federal Register 2026-07519); cohort: "
        "Yardi 1099 preparation (REdirect 2026-03-03)",
        "Every vendor paid at or above the threshold is listed for its return",
    ),
    Step(
        "Y04",
        "Review",
        "Capital Improvements",
        "capital",
        17,
        "D02 v157 §22 (capital allocation is the Principal's)",
        "Every capital improvement posted in the year is listed",
    ),
    Step(
        "Y05",
        "Review",
        "Annual Flux Analysis",
        "annual_flux",
        17,
        "D06 v64 §06; D12 v87 §11 Annual Assessment; AI register A27",
        "Every line over 10% and $1,000 against the prior year is explained",
    ),
    Step(
        "Y06",
        "Report",
        "Year-End Package",
        "annual_package",
        20,
        "D02 v157 §25 (year-end investor reporting); D17 v94 §14 (kept permanently)",
        "The year's trial balance and statements are assembled",
    ),
    Step(
        "Y07",
        "Review",
        "Impairment And Obsolescence",
        "impairment",
        17,
        "ASC 360-10-35-21 (impairment indicators); ASC 330-10-35-1B (inventory at the lower "
        "of cost and net realizable value); decision 0083",
        "Every asset is reviewed for impairment indicators and slow or obsolete parts are "
        "written down by count adjustment",
    ),
)

BY_CODE = {s.code: s for s in MONTH + YEAR}
CERTIFY_MONTH_BY = 10
CERTIFY_YEAR_BY = 20


def business_day(period_end: date, n: int) -> date:
    """The nth business day (Monday to Friday) after `period_end`. Holidays are not yet
    observed (ruling: a holiday calendar is a later refinement)."""
    d, counted = period_end, 0
    while counted < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            counted += 1
    return d


def month_end(month: date) -> date:
    nxt = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def year_end(first_month: date) -> date:
    return date(first_month.year + 1, first_month.month, 1) - timedelta(days=1)


def year_opens_on(first_month: date) -> date:
    """The day year-end preparation may start: Week 9 of the fiscal year's last quarter
    (D17 v94 S-03, "staged beginning in Week 9 of Q4")."""
    q4 = date(first_month.year + (first_month.month + 9 > 12), (first_month.month + 8) % 12 + 1, 1)
    return q4 + timedelta(weeks=8)
