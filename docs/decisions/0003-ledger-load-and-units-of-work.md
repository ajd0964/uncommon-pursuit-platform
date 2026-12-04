# 0003. Ledger peak load, and one posting per unit of work

Date: 2026-12-04. Status: accepted for Phase 0, subject to the owner's veto.

## The library commits inside every posting

`Ledger.post` in python-accounting calls `session.commit()` after each pair of ledger rows
(`models/ledger.py`, lines 115 and 219 at the pinned commit). A library session bound to an
engine therefore commits each posting the moment it is made, and a compound posting can be
left half-written if it fails between pairs. Changing those commits to flushes in the fork
made 44 of the library's 162 tests fail, so the fork is left as it is.

**Decision.** Platform code always posts through `upp.ledger.unit_of_work`: a database
transaction the platform owns, with accounting sessions bound to its connection. The
library's commits then become savepoints, and the charge, its posting, its context and
any second entity's half commit together or not at all. `tests/test_ledger_unit_of_work.py`
pins both behaviours.

## Peak load

Measured 2026-12-04 with `bench/ledger_load.py`, in this project's build container
(4 vCPUs, PostgreSQL 16 on the same host, Python 3.13), with every integrity trigger and
the chain live. Each posting is a single-line invoice with its posting context.

| Run | Postings | Unit of work | Seconds | Per second | p50 / p99 per posting |
|---|---|---|---|---|---|
| Rent run, one property | 10,000 | 1 posting | 204.4 | 48.9 | 17.2 / 27.0 ms |
| Night audit, one hotel | 2,000 | 1 posting | 38.3 | 52.3 | 15.3 / 27.5 ms |
| Rent run, 4 properties in parallel | 4,000 | 1 posting | 20.4 | 196.2 | worst p99 30.5 ms |
| Rent run, 4 properties in parallel | 4,000 | 100 postings | 78.7 | 50.8 | worst p99 5,039.5 ms |

Chain verification over 24,000 links took 0.49 s and found no problems.

**Reading.** With one posting per unit of work, four properties' runs scale almost linearly
(196 per second against 49 for one), so the chain lock is not a bottleneck. With 100
postings per unit of work, the lock is held until each commit and the four runs serialise
to the speed of one, with waits of five seconds. **Postings are therefore committed one
charge at a time**, never batched into long transactions.

Per-posting time rose from about 13 ms (p50) in a 500-posting run to about 17 to 19 ms at
10,000. The likely cause is the library counting an entity's existing transactions of the
same type to number each new one (`Transaction._transaction_no`). That cause is inferred,
not yet profiled; it matters for entities with far more postings per year than tested here.

## Targets (a ruling held for veto)

No peak figure is set in the roadmap or the data model. The provisional targets are a
10,000-space rent run within 10 minutes and a 2,000-room night audit within 5 minutes on a
single worker. Both are met with wide margins (204 s and 38 s). They should be replaced
with the portfolio's real peak counts once the property list for Phases 1 to 5 is fixed.

## Not measured

Production hardware, network latency between application and database, many entities'
history in one journal (each run here started on a near-empty ledger), and the read side
(statements, folios and reports under load).
