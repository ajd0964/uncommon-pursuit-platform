# 0002. Ledger integrity in the database

Date: 2026-12-04. Status: accepted for Phase 0, subject to the owner's veto.

## Context

The accounting foundation memo (2026-12-04) chose python-accounting and named its main
weakness: the library enforces immutability in Python, so a direct database write
bypasses it. Reading the library's source for this work found a second weakness. Each
ledger row's hash includes the hash of the row whose id is one less (`Ledger.get_hash`),
but every library record (accounts, transactions, line items, ledger rows) draws its id
from one shared sequence. In a test posting of an invoice and a receipt, the second row of
each posting linked to the first, but the first row of each posting had a non-ledger record
one id below and fell back to the fixed salt. Postings are therefore not chained to each
other, and deleting every row of a posting goes undetected. The library's default salt is also a
published constant (`config.toml`).

## Decision

Migration `0004_ledger_integrity` adds four controls in PostgreSQL. The library is not
modified, and its full suite passes on the hardened schema.

1. **Posted rows are immutable.** A ledger row is inserted and sealed with its hash once,
   then never updated or deleted. A transaction that has ledger rows, and its line items,
   cannot change in any field that affects the books (narration and reference may be
   corrected), and none of them can be soft-deleted. Corrections are reversing entries.
2. **Reporting periods.** No posting into a closed period, and only journal entries into
   an adjusting period, mirroring the library's own rule.
3. **A real chain.** Sealing a ledger row appends it to `ledger.chain` under a
   transaction-scoped advisory lock, so the chain has one order across concurrent
   postings. Each link stores SHA-256 over the previous digest and every column of the
   row. `ledger.verify_chain()` reports altered, missing and unchained rows and broken
   links; `python -m upp.ledger.verify` exits 1 on any problem, for a scheduler to alert
   on. A ledger row still unsealed at commit is refused. The chain table is append-only
   and writable only through the sealing trigger.
4. **Roles.** `upp_ledger_writer` alone may write the ledger tables; `upp_app` may read
   them. Neither may write the chain directly.

## Consequences and open items

- A superuser can still switch off triggers. That is the case the chain exists to catch,
  and the tests do exactly that and confirm detection. Production connections must log in
  as roles that are members of `upp_app` or `upp_ledger_writer`, never as the owner.
- The advisory lock serialises postings at the moment of sealing. Its cost at the night
  audit and rent run peaks is measured in the Phase 0 load test.
- The library's hash salt must be set to a secret per environment
  (`config.configure_hashing`) before any real posting. Deployment configuration comes
  with the first environment.
- Scheduling the verification job belongs to the first deployed environment.
