# 0019. Open balance and service (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the institutional design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The fourth of the five pull requests that build the approved institutional design (decision
0016). The open balance screen was a list grouped by size, and the requests screen was a
list without figures or breakdowns. The audit (InstitutionalGradeAudit_2026-12-07_v01)
names finding 2 (figures without basis), finding 3 (density) and finding 4 (shallow
records). This change builds both on the approved mockups (MockupOpenBalance and
MockupService, 2026-12-07 v01).

## What changes

- **Open balance** (`/team/balances`): six figures (open balance, households owing of
  current households, share of monthly charges, over 30 days, credits, resident
  receivables per the ledger); the balance by age with a stacked bar; "how it adds up",
  from what households owe to the ledger's receivable; next steps by rule; and one dense
  table of every household that owes. The table has a column per age bucket, the amount
  carried in at conversion, months of charges owed and the last payment, with totals.
  Filters: everyone who owes, current, former, two months or more, carried in at
  conversion, and a search. Export as CSV filed under the asset's shortcode
  (`<SHORTCODE>_OpenBalance_<date>_v01.csv`). Each row's buckets add up to its balance,
  and the rows add up to the open balance.
- **Service** (`/team/requests`, labelled Service in the rail): six figures (open, past the
  clock, on time over 30 days, median response, resolved over 30 days, recovery cases);
  filters by status and category; a dense queue with each D02 §06 clock in words (response
  overdue by how long, respond by, resolve by, resolved in how long); and breakdowns by
  category and by asset.

## Traces

| Feature | Trace |
|---|---|
| Aging by household, carried line, tie to the ledger | Audit findings 3 and 4; decisions 0010 and 0017 |
| Figures with basis; not yet meaningful under ten | Audit findings 2 and 9; decision 0016 ruling 2 |
| Clock in words, past clock first | D02 §06 response and resolution clocks (ADR 0008); decision 0015 ruling (plum urgency) |
| Recovery cases counted | D02 Recovery Sequence (ADR 0008) |
| Export under the shortcode | Platform filing rule (owner, 2026-12-04) |
| "Open balance", "service request" | Canon vocabulary (D16) |

## Rulings held for the owner's veto

1. **Next steps are rules on today's balances**: two months or more of charges owed,
   former residents with a balance, balances carried in at conversion, and households in
   credit to review for refund. Promises to pay, contact history, payment plans and bulk
   actions arrive with the collections workflow. None of them are shown or estimated
   until then.
2. **Collection rate and days to collect are left off** until a rent run and payments have
   posted on the platform for a full month. In the demonstration no rent run has posted.
3. **Median response needs ten responses** in 30 days, like the on-time rate.
4. **Requests with no space name a site through their lease**, or show "Common".

## Not in this change

Reports and export library (PR 5); the collections workflow (promises, contacts, plans,
bulk actions); service priority levels, vendor costs and the board view, which need fields
the service schema does not yet hold.
