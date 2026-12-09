# 0070. Scale to 100,000 units: an indexed ledger, one chain per entity, and reads that follow what is shown

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-09: the system needs the "ability to scale to 100,000 units", across manufactured housing, multifamily, mixed use and hospitality.

Canon trace: D16 v80 §02 Standard 3, This Place Runs Like a Clock: "A digital experience that lags or drifts undermines the operational standard the rest of the canon establishes. Speed is the proof that the operational discipline extends through the technology." and "The proactive rent reminder arrives before the due date, not after." D16 v80 Key Digital Metrics and the signature "This Place Runs Like a Clock" measure "system uptime" and "systems available" (read on the canon folder, 2026-12-09). No canon document sets a portfolio size or a throughput figure; the targets below are rulings.

Decision 0003 measured 10,000 postings on a near-empty ledger and set provisional targets (10,000 spaces in 10 minutes, 2,000 rooms in 5 minutes). It listed what it did not measure: many entities' history in one journal, and the read side. This decision measures both.

## The benchmark

`bench/portfolio.py` builds a synthetic portfolio through the platform's own tables with every trigger live: 445 properties and 100,000 units (manufactured housing 160 x 250 lots, multifamily 160 x 250 apartments, mixed use 50 x 100 with one suite in five commercial, hospitality 75 x 200 rooms), 91,340 residents, guests and commercial tenants with roles, agreements, claims on the one calendar and charge lines, and each property's books opened through the forked library. It loads in 95 seconds. Names and companies are invented.

`bench/scale.py` then runs, through the platform's code with row-level security and the chain live: the December rent run for every monthly line (`run_rent`, 370 properties over 4 worker processes), the night audit for every room in house (modelled: no night audit service exists yet, so a room night posts as a folio charge through the same path as rent), one property's month-end close with every agent task prepared, 17 team console pages as a portfolio-wide and a one-community team member, row-level security counts, and verification of the chain.

Measured 2026-12-09 in this project's build container: 4 vCPUs shared by the workers and PostgreSQL 16 on the same host (shared_buffers 3 GB). Before is main at bdc4fe9; after is this change, measured again on main at f907469 (after security hardening, decision 0062) for the read side.

| Path | Before | After |
|---|---|---|
| Rent run, 79,640 lines, 4 workers | 1,066 s (74.7 per second), falling from 100 to 45 per second as the ledger grew | 720 s (110.6 per second), 6,300 to 7,200 a minute, never falling |
| Night audit, 11,700 room nights, 4 workers | 306 s (38.2 per second) | 109 s (107.1 per second) |
| One property's close, every agent task | 8.26 s, of which 7.65 s verifying the whole portfolio's chain | 0.21 s |
| One entity's chain verified | the whole chain, 184,000 links, 5.9 s | its own 464 links, 25 ms |
| Home sites page, one community | 7,734 ms | 94 ms |
| Worst console page, one community | 7,734 ms | 227 ms |
| Today, portfolio scope (445 properties) | did not finish in 5 minutes | 131 ms |
| Dashboard, portfolio scope | did not finish in 5 minutes | 2,106 ms (39 s with the ledger fixes alone) |
| Portfolio, portfolio scope | did not finish in 5 minutes | 2,063 ms (35 s with the ledger fixes alone) |
| Benchmarks, portfolio scope | did not finish in 5 minutes | 1,324 ms (26 s with the ledger fixes alone) |
| Properties, portfolio scope | did not finish in 5 minutes | 1,087 ms (11 s with the ledger fixes alone) |
| Reports, portfolio scope | did not finish in 5 minutes | 254 ms |
| Worst console page, portfolio scope | did not finish in 5 minutes | 2,203 ms (Dashboard, slowest of three) |

Console times are the median of three requests through the platform's own web application. Row-level security as the portfolio-wide team member counted 91,869 parties in 77 ms, 91,859 agreements in 77 ms and 100,601 spaces in 13 ms; counting occupancy claims went from 509 ms to 16 ms with the policy change below.

## What was wrong

1. **The library's tables had no index on any foreign key.** Every lookup of a transaction's ledger rows, every count the library makes to number a new transaction (`Transaction._transaction_no`: an entity's transactions of the type this year), every account's postings, and the integrity triggers' own checks (`ledger.is_posted` looks for a transaction's ledger rows) read the whole table. Posting time grew with the size of the whole portfolio's history; this is the slowdown decision 0003 saw from 13 to 19 ms and inferred. At a year of postings for 100,000 units (several million ledger rows) every posting would scan millions of rows.
2. **One chain, one lock.** Every sealed ledger row was appended to one chain under one advisory lock held until commit, so every posting in the portfolio queued behind every other. Four workers on four cores did not reach the ceiling here, but the ceiling is fixed: one commit at a time for the whole company, whatever the hardware.
3. **Verification of the whole chain wherever one entity was vouched for.** The close's integrity agent, the general ledger account page and the journal entry page each ran `ledger.verify_chain()` over every link in the portfolio.
4. **The benchmarks measured each property twice** on a portfolio view, and gathered peers pair by pair; then ran about twelve queries per property (445 properties, some 5,000 queries a page), and the portfolio's market lines two more per property.
5. **Portfolio balances re-added the whole journal on every view**: year-to-date income and expense, cash, deposits and the receivable trend summed every journal line in view (about 6 s and 1.9 s at this size, growing with every month of history), and what households owe re-grouped every receivable line by lease (about 1 s, on four pages).
6. **Row-level security called a function for every row** of the tables under an agreement, a space or a service request (`agreement.in_scope`, `inventory.space_in_scope`, `service.issue_in_scope`): each a SECURITY DEFINER lookup of the parent that PostgreSQL cannot fold into the query, about 5 microseconds a row, half a second for every 92,000 rows a page reads.

## Decision

1. **Indexes** (migration 0065): every lookup column of the ledger's tables that grows with postings, people or bank lines leads an index: the library's ledger, transaction, line item, account, assignment and balance tables, and the platform's charge, credit, payment, application, deposit, posting context and bank tables. `tests/test_ledger_scale.py` fails if a new foreign key in the ledger schema lands without one, unless it is named as growing only with entities or accounts.
2. **One chain per entity.** Each ledger entity's sealed rows form their own chain (`entity_id`, gap-free `entity_seq`) under that entity's own advisory lock; other entities post in parallel. `seq` stays unique and ordered by sealing, from a sequence. Links sealed before this change are not rewritten: they are the trunk, verified in their one global order as before, and `ledger.chain_trunk` holds the trunk's head. Every entity's chain starts from `ledger.shard_genesis(entity)`, a SHA-256 of the entity and the trunk's head, so nothing sealed before can change or be dropped without breaking every chain after it. A link filed under another entity's chain is reported.
3. **Verification by entity.** `ledger.verify_chain(entities)` verifies the named entities' chains at a cost that follows their own history; `ledger.verify_chain()` still verifies the trunk and every chain. `ledger.chain_head(entity)` is the head a close certifies (`close.certify` now records the entity's own head). The close's integrity agent, the general ledger account page and the journal entry page verify only the entities in view.
4. **Benchmarks** measure each property once on a portfolio view and gather each asset class's figures once for peers. Every figure behind them (twelve-month income and expense, leases ended, open balances, charges and base rent, response times, online ratings, comps, decisions) is read for all properties in one grouped query each, and the readings once per asset class and region; the portfolio's market lines likewise.
5. **Balances by account and day** (migration 0066): `ledger.account_day` holds each ledger entity's signed total by account and day, added to by a trigger on every ledger insert. Ledger rows are never deleted or changed in amount, so the total only ever adds, and a rolled-back posting takes its addition with it. Portfolio balances, the receivable trend, the trailing twelve-month operating statement and the benchmarks' income and expense read it. By day, not month, so a trailing twelve months ending mid-month is exact.
6. **What each lease owes**: `ledger.agreement_receivable` holds each agreement's receivable balance, added to by whichever of a posting's ledger rows and its posting context lands second (a context cannot change once its transaction has rows), so open balances by property read one row per lease.
7. **Row-level security by column**: each table under an agreement, a space or a service request carries its parent's property, set by the database from the parent on every insert and update (never by a writer), and a parent's property can no longer change. The read policies compare that column with the team's properties, as the parent tables' own policies already did. Who sees what is unchanged: the column holds the very value the function looked up. Write checks keep the function.

The rollup triggers cost posting little: a January rent run over 40 properties (9,480 lines, 4 workers, on top of December) posted 107.5 a second against 110.6 for the whole December run before them.

`tests/test_ledger_scale.py` checks that both rollups equal the journal they summarise after the benchmark's rent run and night audit and after ordinary postings.

## Rulings held for the owner's veto

- **Design scale**: 100,000 units in the mix above (40% manufactured housing, 40% multifamily, 5% mixed use, 15% hospitality; 445 properties), until the portfolio's real counts replace it. Supersedes decision 0003's provisional targets.
- **Targets at that scale**, measured with `bench/scale.py` on this container class: the whole rent run within 30 minutes (met: 12 minutes); every room in house through the night audit within 15 minutes (met: 1.8 minutes); posting speed never more than 10% below the first full minute of a run as history grows (met; main fell by more than half); one property's close agents within 10 seconds at any history length (met: 0.2 s); every team console page within 1.5 seconds at one-community scope (met: worst 320 ms) and within 3 seconds at portfolio scope (met: worst 2.2 s).
- **Intercompany postings** touch two entities' chains and so take two locks; two such postings in opposite directions at the same instant can deadlock, and PostgreSQL then refuses one, which the unit of work rolls back whole. Accepted rather than serialising the whole company again.
- **Full verification** of every chain stays available (`python -m upp.ledger.verify`) and runs in about 32 microseconds a link; it belongs in a nightly job, not on a page.

## Not yet done

- **Portfolio pages near the line.** Dashboard and Portfolio at 445 properties are at about 2.1 s of a 3 s target, mostly counting occupied spaces and summing the charge schedule for every property. A further rollup of occupancy and scheduled charges is the next lever if the portfolio grows past this size.
- **Two smaller readers** still group receivable lines by lease (the Today page's open balance and the AI figures); both read one property or a small scope and measure well inside target here.
- **Per-posting cost in Python.** About 33 statements per posting through the library's ORM; the rent run is bound by the workers' processors, not by the database. Caching an entity's chart for a run and bulk numbering are the next levers. With the chain sharded, throughput now rises with application cores; that is inferred, not measured here.
- **Production hardware**, a separate database server, network latency and connection pooling are not measured. Hospitality's night audit is modelled until the hospitality build (Phase 5) gives it a service.
- **A year of history**: the runs here post one month on top of the synthetic portfolio; the indexes make each lookup logarithmic in history, and the balance rollups make the portfolio pages independent of history length; a year-scale run remains to be measured.
