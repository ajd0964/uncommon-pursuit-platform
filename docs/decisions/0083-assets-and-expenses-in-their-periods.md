# 0083. Assets and expenses in their periods

Date: 2026-12-12
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

GAAP PR 2 of six (the audit is `architecture/accounting/GAAPComplianceAudit_2026-12-11_v02.md`
in the project files; decision 0081 was PR 1). It closes findings G09 (no depreciation),
G10 (prepaid expenses expensed at once), G11 (no accruals of unbilled services), G12 (no
subsequent events review), G21 (inventory never reviewed for obsolescence) and the chart
findings G28 to G30 from the entry walkthrough.

## Decision

1. **A fixed asset register (ASC 360).** Schema `capital`: each asset with its class, cost,
   salvage, date placed in service and useful life; each posting for it (registration,
   depreciation by month, impairment, disposal), append-only. Registering moves the cost
   out of Capital improvements, where an invoice codes capital spending, into Land,
   Buildings and improvements, or Furniture, fixtures and equipment.
2. **Depreciation (ASC 360-10-35-4).** Straight-line, monthly, from the month after the
   month placed in service, to salvage: Dr Depreciation expense, Cr Accumulated
   depreciation. Each month takes what remains over the months that remain, so rounding
   and an impairment are absorbed and the last month lands on salvage. Land is never
   depreciated: the database refuses a life for it.
3. **Impairment (ASC 360-10-35-17, 35-20) and disposal (ASC 360-10-40-5).** A person
   writes an asset down to fair value with the reason; depreciation continues on the new
   carrying amount. A disposal takes cost and accumulated depreciation off the books; the
   difference from the proceeds is a gain or loss on disposal (other income).
4. **Prepaid expenses (ASC 340-10).** An invoice line carries an optional service period.
   A service running into a later month posts to Prepaid expenses and is expensed month by
   month by days of service, the last month taking the cents. A voided invoice with a month
   already expensed is refused (a credit memo is asked for).
5. **Accruals that reverse.** A close adjustment can be marked an accrual: it posts at month
   end with its reversal on the first day of the next month, so the invoice that follows is
   entered as usual and the expense lands once, in the month incurred.
6. **The close.** New steps: M13 Depreciation And Prepaids (business day 2, before the soft
   close; a button posts both), M14 Accrued Expenses (day 7), M15 Subsequent Events (day 9,
   ASC 855-10-25-1 to 25-3), Y07 Impairment And Obsolescence (day 17, ASC 360-10-35-21 and
   ASC 330-10-35-1B). M14, M15 and Y07 are judgments: their agents assemble the context and
   a person signs off with what was found. Procedure version 2026-12-12.1, agents version 3.
   A scheduled posting for a month already closed lands in the current month.
7. **NOI stays before depreciation.** Depreciation expense and Impairment loss are operating
   expenses in the GAAP income statement and are left out of NOI everywhere it is shown.
8. **Chart fixes.** The opening count of stock credits Retained earnings adjustments, not
   Owner equity (stock found was expensed in earlier periods; ASC 250-10-45-23). The vendor
   account "Late fees and finance charges" is renamed "Vendor late charges and interest" so
   it is not mistaken for residents' late fees. Add Account has no default type.

## Rulings held for the owner's veto

- Useful lives: buildings 40 years, building and land improvements 15, equipment 10,
  furniture 7, vehicles 5, computers 3. A life can be set per asset.
- Depreciation starts the month after the month placed in service.
- Prepaid expense is spread by days of service.
- Gain or loss on disposal is other income, below operating income.
- Retained earnings adjustments shows as its own equity line.

## Consequences

- Migration 0074 (schema capital, payables.prepaid, close.adjustment reversal column,
  the account rename, subledger value 'capital').
- The account codes still come from the accounting library's numbering, not a conventional
  chart (finding G29, second half): queued with GAAP PR 6.
