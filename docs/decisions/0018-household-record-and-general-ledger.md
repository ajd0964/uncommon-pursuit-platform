# 0018. The household record and the general ledger (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the institutional design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

The third of the five pull requests that build the approved institutional design (decision
0016). The household screen was a list of cards. The console had a trial balance and no
general ledger: no account detail, no journal entry and no path from a figure to the
postings behind it. The audit (InstitutionalGradeAudit_2026-12-07_v01) names these as
finding 4 (shallow records), finding 6 (no visible audit trail) and finding 8 (accounting
depth missing from the navigation). This change builds both on the approved mockups
(MockupHousehold and MockupGeneralLedger, 2026-12-07 v01).

## What changes

- **Household record** (`/team/residents/{id}`): a breadcrumb, status and balance pills, a
  facts line (home site, move-in and tenure, monthly charges, lease), record tabs with
  counts, and the existing actions (send the lease, Moment Two, record a payment, record a
  request) kept where they were. The main column holds the household's ledger (newest
  first, with type, entry, charge, payment, running balance and who posted it), its
  service requests with the D02 §06 clock state, and its activity. The rail holds the
  balance, with months of charges, the balance by age and the last payment, then the
  lease, the home site and the people.
- **Household ledger** (`/statement`): the same grammar, oldest first, with a totals row.
- **General ledger** (`/team/ledger`): every account with a balance or activity in the
  chosen month, grouped as the trial balance groups them, with opening, debits, credits,
  closing and line counts. Debits equal credits and the ledger closes at $0.00, both shown.
- **Account detail** (`/team/ledger/{account}`): opening, debits, credits and closing for
  the month, every line with its entry, source, household and running balance, and the
  hash chain checked on every view. For the resident receivable, the closing balance is
  tied to the household balances and the difference is shown. Export as CSV filed under the
  asset's shortcode (`<SHORTCODE>_GeneralLedger<code><Mon><year>_<date>_v01.csv`; `PORT`
  when the scope is the whole portfolio).
- **Journal entry** (`/team/ledger/entry/{id}`): both sides, balanced; the household,
  payment or charge behind it and who recorded it; what a payment was applied to; and each
  line's sequence and digests in the ledger's SHA-256 chain (ADR 0002), with its link to
  the line before it.
- Every page reads the journal for the assets in scope only. An account or an entry on
  another asset is a 404.

## Traces

| Feature | Trace |
|---|---|
| Household record, ledger, rail | Audit finding 4 |
| Who posted each line; entry provenance | Audit finding 6; ADR 0004 actor |
| General ledger, account detail, journal entry | Audit finding 8 |
| Hash chain on account and entry | ADR 0002 own SHA-256 chain |
| Subledger tie for the resident receivable | Decision 0010 tie-out (534 of 534) |
| Export under the shortcode | Platform filing rule (owner, 2026-12-04) |
| Service clock state per request | D02 §06 response clock (ADR 0008) |

## Rulings held for the owner's veto

1. **Signed balances.** The general ledger shows balances signed, with debits positive and
   credits negative, so the column sums to zero when the ledger is in balance. Credit-normal
   accounts (liabilities, equity, revenue) therefore show as negative figures in plain ink,
   not red: decision 0015 keeps red for unfavourable values, and a credit balance on a
   credit-normal account is not one.
2. **The period is a calendar month**, defaulting to the latest month with postings in
   scope. There is no fiscal calendar or close status yet; both come with the close
   workflow.
3. **Chain verification runs on every account and entry view** (`ledger.verify_chain()`).
   At pilot volume this is immediate. Once the ledger is large it moves to a scheduled
   check whose time is shown.

## Not in this change

Accounts receivable aging and collections (PR 4), service (PR 4), reports (PR 5), payables,
bank reconciliation screens, budgets and the close, which follow in the accounting build.

## Also in this change: ids ordered within the millisecond

Migration 0018 changes `governance.uuid_v7()` to carry the sub-millisecond fraction in the
12 bits after the version (RFC 9562 §6.2 method 3), in place of random bits. Two ids made
in the same millisecond used to sort at random, so `ORDER BY id` read as "in the order
recorded" was unstable. That was the root cause of the intermittent `test_signing` failure
on the order of two lessees' names. Existing ids are unchanged.
