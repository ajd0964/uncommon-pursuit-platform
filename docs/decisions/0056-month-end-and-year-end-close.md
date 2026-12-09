# 0056. Month-end and year-end close: agents prepare, a person certifies

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-09: "accounting has to have a formal monthly and year end close procedure, finalized by human, tasks delegated to AI agents that completed specialized reconciliation and month end / year end close tasks."

The general ledger is the platform's own (python-accounting fork, decision 0002 chain), with bank reconciliation (decision 0009), receivables and deposits (0007), purchase orders (0049) and payables (0050) posting into it. The library knows only annual reporting periods; nothing stopped a posting into a month already reported, and the trial balance carried income and expense from inception, with no retained earnings.

Canon trace, read on the canon folder 2026-12-09 (no canon document governs an accounting close, a reconciliation, a controller, separation of duties or AI agents; those trace to the cohort):

- D06 v64 §06 Report Delivery: "The quarterly report is delivered within 45 days of quarter-end. The internal target is 30 days." §06 Financial Performance: "Every variance is explained. Not in footnotes, in the body of the report."
- D12 v87 §11 Monthly Scorecard Review: financial performance is "Rent collections, revenue per home, expense variance, NOI".
- D02 v157 §19: "Variances greater than 10% are explained at the next Quarterly Review." §25: "December: … Year-end investor reporting." §22: the Principal holds capital allocation and investor communication.
- D17 v94 §06 S-03: Q4 adds "year-end financial close support", "staged beginning in Week 9 of Q4". §14: "All invoices route to the central accounting lead the same day received"; "Financial statements | Permanent".
- D16 v80 §03 Technology Selection Standard; D06 v64 §02 Standard 4: systems give the team freed time; people decide.

Cohort trace (public pages read 2026-12-08 and 2026-12-09; the benchmark is in /mnt/project-files/architecture/accounting/MonthEndYearEndCloseSpec_2026-12-09_v01.md): BlackLine Verity Prepare (multi-agent reconciliation preparation, human sign-off, GA 2026-07-27), FloQast AI agents (staff become reviewers), Numeric (flux thresholds), Yardi Voyager (Period Close Dashboard; lock prior periods; year-end checklist), Sage Intacct (close books, reopen, virtual close), AppFolio Realm-X Accounting Performer (5 of 8 close tasks, under supervision). Register v04 F05.01 (general ledger and close). AI register A25 and A27 (agreed with the AI thread: this module owns them inside the close).

## Decision

1. **Periods** (`close.period`, `close.period_event`): each entity's months are open, soft closed or locked, changed only by functions that name a person and a reason, every change logged append-only.
2. **Posting guard** (`ledger_close_guard`, BEFORE INSERT on `ledger.ledger`, beside the library's own guard): a locked month refuses every posting; a soft-closed month refuses everything but a posting whose context is `close_adjustment`.
3. **The procedure** (`upp.close.procedure`, version 2026-12-09.1): twelve monthly steps (cutoff, soft close, bank, receivables, deposits, payables, received not invoiced, intercompany, close adjustments review, flux, trial balance and chain, package) and six yearly (twelve months certified, retained earnings rollforward, information returns at the IRC §6041(a) threshold, capital improvements, annual flux, year-end package), each with its due business day and its trace. A run records the version it was opened under.
4. **Agents** (`upp.close.agents`): one per task, computed from the one ledger and its subledgers, no model, so they run on any data. An agent reads and leaves an append-only workpaper (figures, exceptions, difference, ties, SHA-256 digest); it never posts, signs off, certifies or locks. Words (variance explanations, reconciling items) are drafted through the AI foundation (decision 0054) in the next stage, off by default, and a person approves, edits or discards each draft.
5. **People** (held in the database): a task is signed off only by a person (`identity.party.kind = 'person'`), never by the one who prepared it; a workpaper with exceptions needs a note; a flux task needs an explanation of every flagged line (`close.flux_note`). A person soft closes, posts close adjustments (`close.adjustment`), certifies (`close.certify`) and reopens (`close.reopen_month`, `close.reopen_year`), each with a reason.
6. **Certification**: every task signed off or not applicable with a reason, the month soft closed; the month locks in the same transaction. The package (statements, D12 scorecard figures, every task and its reviewer) is filed under the entity's shortcode as a financial statement, and `close.certification` keeps its digest and the ledger chain's head. A year certifies only when all twelve months are locked; the fiscal year's library reporting period goes to CLOSED.
7. **Reopening**: a locked month goes back to soft closed and its agent tasks are prepared again; a closed year is reopened by the Principal, goes to ADJUSTING (journal entries only), and its last month soft closes.
8. **Retained earnings** (virtual close): the general ledger accounts screen and the trial balance start income and expense accounts at the fiscal year's start and show prior years as one "Retained earnings (prior years)" line. No closing entry is posted, so any year's income statement stays whole.
9. **Access**: `acct.close` (V view, A open and run agents, E sign off, soft close, adjust, D reopen), `acct.close_certify` (E certify a month), `acct.year_end` (A open, E certify a year). Controller: everything but certifying the year; accountant: prepare and sign off; property manager: view.
10. **Screens**: /team/close (periods strip, every close with progress, open a month or a year) and /team/close/{run} (tasks in order, each workpaper, sign off, return, not applicable, explanations, close adjustment, certify, reopen, certification history). Rail: Accounting > Month-End Close, counting tasks waiting for review.

## Rulings held for the owner's veto

- A month is certified by the central accounting lead (controller role); the year by the Principal.
- Calendar: certify the month by business day 10 (holidays not yet observed), the year by business day 20; year-end preparation opens Week 9 of Q4.
- Flux threshold: 10% and $1,000, both, against last month and the same month last year (no budget module yet).
- Agents never post; every adjustment is a person's.
- Year-end is a virtual close, not a closing entry.
- Reopening a month needs Delete on acct.close; a year, the Principal.

## Not yet built

- AI drafting of variance explanations and reconciling-item notes (A25, A27) through upp.ai: next PR.
- A budget module, so flux can compare to budget (D02 §19).
- Holiday calendar for business days; consolidation across entities; compound (multi-line) close adjustments.
