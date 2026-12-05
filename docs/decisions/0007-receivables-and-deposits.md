# 0007. Receivables, payments and security deposits

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

## How money moves

Every charge, payment and deposit is an operational row posted through the library in the
same unit of work, one posting per unit (decision 0003). Balances are read from
`ledger.journal_line` and never stored. A charge posts as a client invoice to the account its
lease schedule line names; a payment posts as a client receipt into a named bank account and
is applied to open charges through `payment_application`, mirrored as library assignments so
the library's own `cleared()` agrees. A failure anywhere leaves nothing behind (tested: a
payment refused for carrying a card number never reaches the journal).

**The rent run** bills every monthly line in force at the property for the month and records
each bill against its line and period, so a second run bills nothing twice. **Late fees**
follow the lease's own policy row (grace days, amount, which charges it covers), once per
charge due date. **Card numbers are never stored** (D16 §08); the database refuses a
reference that looks like one.

## Security deposits

Deposits are held in a bank account flagged trust and refused anywhere else. The Michigan
Security Deposit Act rules are in the jurisdiction library, each with its section and URL,
read from the act's text at legislature.mi.gov on 2026-12-05 and marked for counsel review:
mobile home spaces are rental units (MCL 554.601(c)); the cap is 1 1/2 months' rent
(554.602), which the platform enforces; deposits sit in a regulated financial institution
unless bonded (554.604(1)); the tenant's forwarding address within 4 days (554.611); the
itemized notice within 30 days with a 7-day response (554.609); return or suit within 45
days (554.613(1)).

At settlement each deduction carries its basis: damage needs photographs, unpaid rent names
the charge it settles, and the date the resident was told is recorded (D05 v73 §07: no
surprises, plain language, photographic documentation). The statement is due at the earlier
of the canon's 21 days and the statute's 30 (so 21 at Kingsbrook); the statute's 45-day
return date is recorded beside it. Deductions can never exceed the deposit; any balance is
billed, not taken.

## Rulings held for the owner's veto

1. **Proration** of a partial month is by the days of the month covered (16 of 31 days of
   $625.00 is $322.58). Rent Manager's method at Kingsbrook must match for the parallel run
   to tie to the cent; that is checked against the first Rent Manager close.
2. **Application order**: oldest open charge first; on the same due date, rent before fees.
3. **Reporting periods** open automatically for a new calendar year when a posting needs one;
   closing a period stays a deliberate act.

## Not yet done

Returned (NSF) payments and their reversal; the transfer of deposit damages from the trust
account to operating; the card and ACH processing rail (F05.08), which needs its own D16 §03
evaluation and your authorization before activation; deposit interest where a jurisdiction
requires it (Michigan's act, as read, sets none).
