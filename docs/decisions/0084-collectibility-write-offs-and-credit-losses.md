# 0084. Collectibility, write-offs and credit losses

Date: 2026-12-12
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

This is GAAP PR 3 of six. The audit is `architecture/accounting/GAAPComplianceAudit_2026-12-11_v02.md`
in the project files, and decisions 0081 and 0083 were PRs 1 and 2. This PR closes two
findings:

- **G13.** The books had no collectibility assessment, no write-off and no allowance.
- **G31.** A lease's security deposit was a term that nothing showed as due or received.

US GAAP splits a community's receivables in two:

- **Lease income** is under ASC 842. Operating lease receivables are outside the
  credit-loss model (ASC 326-20-15-3(g)). A lessor assesses whether a lease's payments are
  probable of collection (ASC 842-30-25-12). While they are not, lease income is limited to
  the cash received. Income already recognized beyond that is reversed as a current-period
  adjustment, and it is recognized again once collection becomes probable
  (ASC 842-30-25-13).
- **Every other receivable** is under ASC 326-20. This covers stays (ASC 606), amenity
  bookings and fees for services. Each carries an allowance for expected credit losses
  (ASC 326-20-30-1), and a write-off is charged to that allowance (ASC 326-20-35-8).

Both splits are read from Deloitte's Financial Reporting Alert 19-1 (842-30-25-12/13,
326-20-15-3(g)), retrieved 2026-12-11 and marked Verified in the audit. The ASC 326-20-30-1,
30-9 and 35-8 citations are Working, because the Codification is not reachable from the
build network.

## Decision

1. **Which charges are lease income.** The view `ledger.charge_kind` decides. A charge on
   a residential, lot or commercial lease is lease income: rent, the lease's other charges
   and its late fees (variable lease payments). An amenity booking on a lease is not, and
   neither is any charge on a stay.
2. **Collectibility of each lease.** `ledger.collectibility` holds a person's assessment
   with the reason. It is append-only, and the latest assessment stands. When a lease is
   assessed not probable:
   - each open lease charge's income is reserved (Dr the charge's income account, Cr
     Allowance for uncollectible lease income);
   - each later charge is reserved as it posts;
   - cash applied to a reserved charge releases the reserve, so income equals cash. A
     deposit applied to unpaid rent counts as cash, and a refunded or charged-back card
     payment is reserved again.

   Assessing the lease as probable again releases the whole reserve that day. Each
   movement is a row in `ledger.charge_reserve` (append-only). The charge, its posting and
   the household's balance never change.
3. **Write-offs (`ledger.write_off`).** Each write-off credits the charge
   (`ledger.charge_credit`) and the receivable, with the reason.
   - Lease income comes off its reserve first, then off lease income. No bad debt expense
     is recorded for lease income.
   - Any other receivable is charged to the Allowance for credit losses.
4. **Credit losses on other receivables.** `ledger.credit_loss` holds each month's
   allowance and its basis, and the change posts to Credit loss expense, which is in NOI.
   The close shows the inputs:
   - the open non-lease receivables by age;
   - the last twelve months' loss rate (non-lease write-offs over non-lease billing);
   - the allowance that rate gives.

   A person sets the allowance, adjusted for current conditions and the outlook
   (ASC 326-20-30-9), from the soft-closed month. The change posts as a close adjustment
   dated month end, so it is listed in M09.
5. **The balance sheet.** Both allowances sit in current assets as negative lines beneath
   the receivables they reduce. On the cash flow statement, a contra asset's growth reads as
   an increase.
6. **The close.** New step M16, Collectibility And Credit Losses (business day 7). It ties
   when no lease more than 90 days behind is still assessed probable, and the month's
   allowance is set (or nothing is open). Its figures list the leases being recognized on a
   cash basis. The procedure is version 2026-12-12.2 and the agents are version 4.
7. **Security deposits (G31).** The household page shows the deposit due: the lease's
   deposit less what has been received. A Receive Deposit form takes it into the trust
   account, within the jurisdiction's cap. The deposit is a liability when it is received
   and is not booked before then. The Deposits Agent (M05) lists each active lease with a
   deposit due.
8. **Who acts.**
   - Collectibility and write-offs need the Close feature's Add or Edit right, which the
     controller and accountant hold.
   - Receiving a deposit needs the household feature's right, the same as taking a
     payment.

## Rulings held for the owner's veto

- A lease is probable until a person assesses it otherwise, with the reason.
- Lease charges are written off only once the lease is assessed not probable or has ended.
  Forgiving rent on a live, collectible lease is a concession (a lease modification), not a
  write-off.
- Late fees and a lease's other charges count as lease income. Amenity bookings do not.
- The close flags a lease more than 90 days behind that is still assessed probable.
- The allowance for credit losses is set from the twelve-month loss rate on non-lease
  charges, adjusted by a person with a written basis.
- Collectibility and write-offs belong to the controller and accountant, not to
  collections staff.

## Consequences

- Migration 0075 adds:
  - `ledger.collectibility`, `ledger.charge_reserve`, `ledger.write_off` and
    `ledger.credit_loss`;
  - the views `ledger.charge_reserved` and `ledger.charge_kind`;
  - grants and row-level security.
- The chart gains three accounts: Allowance for uncollectible lease income, Allowance for
  credit losses and Credit loss expense. Books opened earlier gain them on first use.
- A balance carried over from another system as an opening balance is not a charge, so it
  cannot be written off until it is billed as one. The household page offers a write-off
  only for open charges.
