# 0009. Bank reconciliation and the Rent Manager parallel run

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

## Electronic bank reconciliation (F05.06)

The bank's own file is the input: OFX (SGML 1.x or XML 2.x) or a CSV export with its columns
named at import. The file is filed as a document under the entity's shortcode (retention
class `financial_statement`, the nearest D17 §14 class; ruling held for the owner's veto).
A statement is refused when the file names another account or when its lines do not add
from the opening to the closing balance. Each line is kept once by the bank's own
transaction id; statements for one account never overlap, so the same file cannot be
imported twice.

Matching runs against the journal's postings to the bank account's ledger account, never
against a copy. `auto_match` takes the matches that need no judgment, in order: one posting
of the same amount within three days (nearest date first), then a same-day batch of receipts
that adds to a bank deposit. Everything else is matched by a person. The database checks
every match at commit: a match clears the posting's whole amount, and a bank line's matches
add to exactly its amount. A fee the bank took is booked and matched in one step
(`record_bank_charge`).

The reconciliation is statement balance plus deposits in transit plus outstanding payments
equals book balance. It completes only at a zero difference with every bank line matched,
and once complete the reconciliation, its lines and its matches cannot be changed.

BAI2 files and automatic bank feeds are not built; each bank's feed needs its own outside
rail evaluation under D16 §11.

## The parallel run with Rent Manager (E08)

The roadmap cuts Kingsbrook over only after two consecutive month-end closes reconcile to
the cent. Each month end, Rent Manager's export is filed as a document and its figures
recorded as Rent Manager states them: tenant balances, deposits held and the trial balance.
Rent Manager's tenant ids and GL account numbers are mapped to the platform's agreements and
accounts in `parallel.key_map`. `compare` puts the platform's figure as of the same date
beside each and records every exception: a difference, a figure with no mapping, a lease
with a balance Rent Manager leaves out, and an account with a balance the trial balance
leaves out. A run ties only when there are no exceptions.

A month end may be run again after a correction; every run is kept, and the latest run for
each month end counts. `parallel.cutover_ready` is true only when the last two month ends
compared are consecutive months and both tie.

The export layout is not assumed. Column names are passed at import, because the Kingsbrook
Rent Manager reports and their columns are confirmed from the live system, which is still
an open Phase 0 item.
