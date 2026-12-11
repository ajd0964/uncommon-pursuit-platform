# 0081. US GAAP financial statements and revenue cutoff

Date: 2026-12-11
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-11 the owner required the platform's accounting to meet US GAAP without
exception. An audit of main at 97f2098 (`architecture/accounting/GAAPComplianceAudit_2026-12-11_v01.md`
in the project files) found the journal sound (double entry, append-only, hash chained,
closed periods refused) but the reporting and several recognition points short of GAAP.
This record covers the first fixes; the audit lists every finding, its ASC citation and the
pull request that closes it.

## Decision

1. **A complete set of statements (ASC 205-10-45-1A).** `upp.ledger.statements.build`
   produces a classified balance sheet, an income statement, a statement of changes in
   equity and a statement of cash flows (indirect method) for one entity or several
   combined. The reports library offers all four; the close package carries them, and the
   Package Agent no longer ties unless the balance sheet balances and the cash flows tie to
   the change in cash.
2. **No offset of different households' balances (ASC 210-20-45-1).** Receivables are
   summed household by household; a household's credit balance (rent paid ahead, an
   overpayment) is a current liability, "Prepaid rent and resident credits".
3. **Restricted cash (ASC 210-10-45-4; ASC 230-10-45-4).** A bank account held in trust for
   security deposits is shown as restricted cash and included with cash in the statement of
   cash flows.
4. **Intercompany eliminated in combined statements (ASC 810-10-45-1).** Due from and due
   to affiliates lines of an intercompany entry whose other half is in scope are left out.
   Intercompany income and expense (a management fee between affiliates) are not yet
   eliminated: they need designated accounts, queued as GAAP PR 5.
5. **NOI is operating only.** Net operating income takes operating revenue less operating
   expense; non-operating income (purchase discounts, exchange gains, investment income) and
   other expense (finance charges) fall below it, into net income, on the community page,
   the operating statement, benchmarks and the close package. NOI is not a GAAP measure;
   GAAP's measure is net income, now shown beside it.
6. **A night is earned when it is stayed (ASC 606-10-25-27(a)).** A stay's nights post one
   charge per month, each dated its last night. `post_nights_through` is the night audit;
   the Cutoff Agent (close step M01) refuses to tie while an in-house stay has unposted
   nights in the month. Procedure version 2026-12-11.1; agents version 2.
7. **A late fee is earned the day the grace runs out (ASC 842-30-25-11(b)),** not the day the
   rent fell due.
8. **An amenity fee is earned on the day of use (ASC 606-10-25-23),** not the day of
   booking. A fee paid ahead is the household's credit (rule 2). A fee credited before its
   day is credited on its day, so revenue and its reversal fall in one period.

## Rulings held for the owner's veto

- Due from affiliates is an investing flow and due to affiliates a financing flow in a
  single entity's cash flows.
- Security deposits held are an operating liability in the cash flows (their cash is
  restricted cash, so the two move together).
- Combined statements take the earliest fiscal year start in scope when entities differ.

## Consequences

- Statements a lender, investor or auditor reads now come from one builder, with its
  GAAP source named on each rule.
- The virtual year-end close (decision 0057) stands: GAAP requires the statements, not a
  closing entry, and retained earnings are computed the same way in the trial balance and
  the balance sheet.
