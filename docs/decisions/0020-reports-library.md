# 0020. Reports library and export (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the institutional design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The last of the five pull requests that build the approved institutional design (decision
0016). The audit (InstitutionalGradeAudit_2026-12-07_v01) names finding 7: no reports
library, no export a reader can take into a board pack or a lender file. The cohort sets the
bar: a library of standard reports run on any scope and period, exported with a name that
says what the file is. This change builds the library on the approved mockup
(MockupReports_2026-12-07_v01).

## What changes

- **Reports** (`/team/reports`, under Insight in the rail): a library grouped by subject,
  with a finder, beside the selected report. Each report is one table built once; the
  screen and the CSV are written from the same rows, so the export always says what the
  screen says.
- **Five reports** that run on the platform's own data:
  - Operating statement, twelve months to a chosen month: revenue and operating expense by
    account and month, the twelve-month total and the figure per home site, NOI, and the
    NOI margin once an expense has posted.
  - Trial balance at a chosen month end, debits and credits apart; across a portfolio,
    accounts with the same code and name are combined.
  - Aging by household, with the amount carried in at conversion on its own column.
  - Rent roll: each home site's household, lease status, monthly charges and balance, with
    the occupied share.
  - Response clock compliance: each service category's requests, open, past the clock, and
    the share answered and resolved on time against the D02 §06 clocks.
- **Scope**: reports run on the whole portfolio when the caller has chosen it (or has not
  chosen), and on one asset when one is chosen. The asset screens still open to one asset.
- **Export**: `<SHORTCODE>_<Report>_<date>_v01.csv` for one asset, and
  `Portfolio<Report>_<date>_v01.csv` across assets, as the portfolio export does
  (decision 0016).

## Traces

| Feature | Trace |
|---|---|
| Library, scope and period, export | Audit finding 7; cohort gap (reports library with export) |
| Shortcode in the file name | Platform requirement (entity shortcodes, 2026-12-04) |
| Screen and file from one set of rows | Audit finding 2 (figures with basis) |
| Response clock compliance | D02 §06 clocks (ADR 0008) |
| Rates shown from ten clocked requests | Decision 0016 ruling 2 |

## Rulings held for the owner's veto

1. **Only reports that run are listed.** Budget comparison, balance sheet, cash flow,
   payables, owner distribution, hospitality (ADR, RevPAR, pace), covenant and investor
   reports need data the platform does not yet hold. They join the library when their data
   does; none is shown as a placeholder.
2. **Scheduled deliveries are left out** until the platform sends notifications. A schedule
   that cannot deliver would be a dead end.
3. **CSV only.** PDF and XLSX with formulas wait for the document build tooling (E07).
4. **A month with nothing posted is blank on screen** and 0.00 in the file.
5. **Whole dollars on the operating statement**, cents everywhere else; the file keeps the
   cents.
6. **Portfolio files carry "Portfolio"**, not an enterprise code, until the entity register
   names the holding entity for a scope.

## Not in this change

Saved views, scheduling, PDF and XLSX export, drill from a statement figure to its journal
lines (the general ledger screen holds them), and the reports listed under ruling 1.
