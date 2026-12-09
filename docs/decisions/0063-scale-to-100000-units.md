# 0063. Scale to 100,000 units: an indexed ledger and one chain per entity

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-09: the system needs the "ability to scale to 100,000 units", across manufactured housing, multifamily, mixed use and hospitality.

Canon trace: D16 v80 §02 Standard 3, This Place Runs Like a Clock: "A digital experience that lags or drifts undermines the operational standard the rest of the canon establishes. Speed is the proof that the operational discipline extends through the technology." and "The proactive rent reminder arrives before the due date, not after." D16 v80 Key Digital Metrics and the signature "This Place Runs Like a Clock" measure "system uptime" and "systems available" (read on the canon folder, 2026-12-09). No canon document sets a portfolio size or a throughput figure; the targets below are rulings.

Decision 0003 measured 10,000 postings on a near-empty ledger and set provisional targets (10,000 spaces in 10 minutes, 2,000 rooms in 5 minutes). It listed what it did not measure: many entities' history in one journal, and the read side. This decision measures both.

## The benchmark

`bench/portfolio.py` builds a synthetic portfolio through the platform's own tables with every trigger live: 445 properties and 100,000 units (manufactured housing 160 x 250 lots, multifamily 160 x 250 apartments, mixed use 50 x 100 with one suite in five commercial, hospitality 75 x 200 rooms), 91,340 residents, guests and commercial tenants with roles, agreements, claims on the one calendar and charge lines, and each property's books opened through the forked library. It loads in 95 seconds. Names and companies are invented.

`bench/scale.py` then runs, through the platform's code with row-level security and the chain live: the December rent run for every monthly line (`run_rent`, 370 properties over 4 worker processes), the night audit for every room in house (modelled: no night audit service exists yet, so a room night posts as a folio charge through the same path as rent), one property's month-end close with every agent task prepared, 17 team console pages as a portfolio-wide and a one-community team member, row-level security counts, and verification of the chain.

Measured 2026-12-09 in this project's build container: 4 vCPUs shared by the workers and PostgreSQL 16 on the same host (shared_buffers 3 GB). Before is main at bdc4fe9; after is this change.

| Path | Before | After |
|---|---|---|
| Rent run, 79,640 lines, 4 workers | 1,066 s (74.7 per second), falling from 100 to 45 per second as the ledger grew | 720 s (110.6 per second), 6,300 to 7,200 a minute, never falling |
| Night audit, 11,700 room nights, 4 workers | 306 s (38.2 per second) | 109 s (107.1 per second) |
| One property's close, every agent task | 8.26 s, of which 7.65 s verifying the whole portfolio's chain | 0.21 s |
| One entity's chain verified | the whole chain, 184,000 links, 5.9 s | its own 464 links, 25 ms |
| Home sites page, one community | 7,734 ms | 94 ms |
| Worst console page, one community | 7,734 ms | 227 ms |
| Today, portfolio scope (445 properties) | did not finish in 5 minutes | 131 ms |
| Dashboard, Portfolio, Benchmarks, Properties, portfolio scope | minutes | 39 s, 35 s, 26 s, 11 s: not yet acceptable (see Not yet done) |

Row-level security as the portfolio-wide team member counted 91,869 parties in 91 ms and 100,601 spaces in 14 ms.

## What was wrong

1. **The library's tables had no index on any foreign key.** Every lookup of a transaction's ledger rows, every count the library makes to number a new transaction (`Transaction._transaction_no`: an entity's transactions of the type this year), every account's postings, and the integrity triggers' own checks (`ledger.is_posted` looks for a transaction's ledger rows) read the whole table. Posting time grew with the size of the whole portfolio's history; this is the slowdown decision 0003 saw from 13 to 19 ms and inferred. At a year of postings for 100,000 units (several million ledger rows) every posting would scan millions of rows.
2. **One chain, one lock.** Every sealed ledger row was appended to one chain under one advisory lock held until commit, so every posting in the portfolio queued behind every other. Four workers on four cores did not reach the ceiling here, but the ceiling is fixed: one commit at a time for the whole company, whatever the hardware.
3. **Verification of the whole chain wherever one entity was vouched for.** The close's integrity agent, the general ledger account page and the journal entry page each ran `ledger.verify_chain()` over every link in the portfolio.
4. **The benchmarks measured each property twice** on a portfolio view, and gathered peers pair by pair.

## Decision

1. **Indexes** (migration 0058): every lookup column of the ledger's tables that grows with postings, people or bank lines leads an index: the library's ledger, transaction, line item, account, assignment and balance tables, and the platform's charge, credit, payment, application, deposit, posting context and bank tables. `tests/test_ledger_scale.py` fails if a new foreign key in the ledger schema lands without one, unless it is named as growing only with entities or accounts.
2. **One chain per entity.** Each ledger entity's sealed rows form their own chain (`entity_id`, gap-free `entity_seq`) under that entity's own advisory lock; other entities post in parallel. `seq` stays unique and ordered by sealing, from a sequence. Links sealed before this change are not rewritten: they are the trunk, verified in their one global order as before, and `ledger.chain_trunk` holds the trunk's head. Every entity's chain starts from `ledger.shard_genesis(entity)`, a SHA-256 of the entity and the trunk's head, so nothing sealed before can change or be dropped without breaking every chain after it. A link filed under another entity's chain is reported.
3. **Verification by entity.** `ledger.verify_chain(entities)` verifies the named entities' chains at a cost that follows their own history; `ledger.verify_chain()` still verifies the trunk and every chain. `ledger.chain_head(entity)` is the head a close certifies (`close.certify` now records the entity's own head). The close's integrity agent, the general ledger account page and the journal entry page verify only the entities in view.
4. **Benchmarks** measure each property once on a portfolio view and gather each asset class's figures once for peers.

## Rulings held for the owner's veto

- **Design scale**: 100,000 units in the mix above (40% manufactured housing, 40% multifamily, 5% mixed use, 15% hospitality; 445 properties), until the portfolio's real counts replace it. Supersedes decision 0003's provisional targets.
- **Targets at that scale**, measured with `bench/scale.py` on this container class: the whole rent run within 30 minutes (met: 12 minutes); every room in house through the night audit within 15 minutes (met: 1.8 minutes); posting speed never more than 10% below the first full minute of a run as history grows (met; main fell by more than half); one property's close agents within 10 seconds at any history length (met: 0.2 s); every team console page within 1.5 seconds at one-community scope (met: worst 227 ms) and within 3 seconds at portfolio scope (not yet met: four pages).
- **Intercompany postings** touch two entities' chains and so take two locks; two such postings in opposite directions at the same instant can deadlock, and PostgreSQL then refuses one, which the unit of work rolls back whole. Accepted rather than serialising the whole company again.
- **Full verification** of every chain stays available (`python -m upp.ledger.verify`) and runs in about 32 microseconds a link; it belongs in a nightly job, not on a page.

## Not yet done

- **Portfolio summary pages** (Dashboard, Portfolio, Benchmarks, Properties at portfolio scope) re-add the whole journal, or every property's figures one by one, on every view. The fix is an account-by-month balance rollup kept by the ledger's own trigger (append-only, so it only ever adds) and set-based portfolio benchmarks: the next change.
- **Per-posting cost in Python.** About 33 statements per posting through the library's ORM; the rent run is bound by the workers' processors, not by the database. Caching an entity's chart for a run and bulk numbering are the next levers. With the chain sharded, throughput now rises with application cores; that is inferred, not measured here.
- **Production hardware**, a separate database server, network latency and connection pooling are not measured. Hospitality's night audit is modelled until the hospitality build (Phase 5) gives it a service.
- **A year of history**: the runs here post one month on top of the synthetic portfolio; the indexes make each lookup logarithmic in history, but year-scale read paths remain to be measured once the rollup lands.
