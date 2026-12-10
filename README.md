# The Uncommon Pursuit Platform

One platform for asset management and operations across manufactured housing, multifamily,
mixed use and hospitality: one identity, one inventory and one ledger, behind six front
doors (guest, resident, team member, owner, investor, vendor).

This repository holds Phase 0, the foundation, and the Phase 1 build for the Kingsbrook
Estates pilot. Nothing here is used at a property yet: Kingsbrook runs in parallel with
Rent Manager until two month-end closes reconcile to the cent.

## What is built

| Domain | Status |
|---|---|
| Foundation: domain schemas, time-ordered UUIDs, audit context | Built |
| Entity register: shortcodes (never reused, changeable with history), effective-dated ownership | Built |
| Ledger: python-accounting fork vendored in `vendor/python-accounting`, its 162-test suite passing on PostgreSQL 16 | Built |
| Ledger: tables in the `ledger` schema; posted rows immutable in the database; closed periods enforced; SHA-256 chain with `ledger.verify_chain()`; ledger writer and application roles | Built |
| Identity: one party per person or organization with logged merges, effective-dated roles, households, consent ledger, dossier categories enforced, one sign-in per person with scrypt passwords and TOTP two-factor | Built |
| Inventory: property profiles for all four asset classes, one space tree per property, categories, homes as assets placed on lots, one availability calendar that refuses any double booking, even under concurrency | Built |
| Single-ledger proof: the four exit-gate scenarios (lot rent with late fee and partial payment, guest folio split to a company, CAM reconciliation, owner distribution) on one journal | Built |
| Privacy controls: sign-in sessions carry identity into the database; row-level security limits every team to its own properties' people, spaces and books; password hashes and second-factor secrets readable only by the sign-in role; second-factor secrets sealed with AES-256-GCM under a rotating key ring; a secret ledger salt per environment (decision 0004) | Built |
| Governance: canon standards as data with their citations (D02 §06 response clocks and authority guidelines, D24 rights deadlines), the D17 retention schedule, a jurisdiction rules library, a monthly append-only audit trail that records which columns changed but never their values, documents filed under shortcodes, legal holds that block erasure (decision 0005) | Built |
| Agreements: the lot lease from draft to move-out; terms as signed versions; charges by ledger account; signatures over the filed document's digest with consent to electronic records; the lot held on the one calendar; renewals on the D02 clock; departures typed per D05 (decision 0006) | Built |
| Receivables: the monthly rent run (idempotent, prorated), late fees per the lease, payments applied oldest first, card numbers refused, security deposits in trust under the Michigan Security Deposit Act rules (cap enforced, deadlines computed against the canon's 21 days) and itemized settlement (decision 0007) | Built |
| Service: one record for every need from any channel with D02 §06 response and resolution clocks fixed at reporting, work orders with resident-facing summaries and bounded vendor access, the five-step Recovery Sequence held in order, gestures over the authority guideline logged with their judgment, keys refused before a complete punch list, incident clocks from discovery, the Daily Lineup with the Seven Standards in rotation (decision 0008) | Built |
| Bank reconciliation: OFX and CSV statements filed and refused when for another account or out of balance, lines kept once by the bank's id, automatic exact and same-day batch matching against the journal, reconciliation complete only at zero difference and then fixed (decision 0009) | Built |
| Parallel run: Rent Manager month-end exports filed and compared to the platform figure by figure (tenant balances, deposits, trial balance), every exception recorded, cutover ready only after two consecutive month ends tie to the cent (decision 0009) | Built |
| Conversion: a property stood up from a Rent Manager month-end pull, residents under pseudonyms, opening balances by lease, Rent Manager's own gaps posted and named, then tied out (Kingsbrook MVP+, decision 0010) | Built |
| Home details from Rent Manager: model, size, rooms measured, colors and finishes, condition, title and ownership history; site lot size and readiness; color labels on sites and households; custom fields for every other Rent Manager field, by section (decision 0075) | Built |
| Doors: team console (Today with the next actions, residents, service requests, billing), resident portal (home, two-tap pay, service requests, account) and lease signing that activates a lease for the rent run; server-rendered, mobile first, canon palette, row-level security per request (decision 0011) | Built (MVP+, synthetic data) |
| Peak load: 10,000-lot rent run in 204 s and 2,000-room night audit in 38 s on one worker; near-linear across parallel properties (`bench/ledger_load.py`, decision 0003) | Built |
| Scale to 100,000 units: a synthetic 445-property portfolio across all four asset classes (`bench/portfolio.py`); the rent run, night audit, close and team console measured over it (`bench/scale.py`); the ledger indexed for every lookup and the hash chain sharded by entity, so posting holds its speed as history grows and a close verifies only its own books; balances kept by account and day and by lease as postings land, portfolio benchmarks computed for every property at once, and row-level security that compares a column instead of calling a function per row (decision 0070) | Built |

## Principles in the code

- **The database enforces the rules.** Shortcode form and permanence, ownership totals,
  cycles and the refusal to delete history are constraints and triggers, so no writer,
  including a direct SQL session, can bypass them. The Python layer validates early and
  gives clear errors; it is not the last line of defence.
- **Nothing is deleted.** Entities are dissolved, shortcodes retired, ownership ranges
  closed. History is a table, not a log file.
- **Migrations are hand-written SQL** and forward-only. The schema is the source of truth.

## Running it

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and PostgreSQL 16 (or Docker).

Secrets come from the environment (`UPP_<NAME>` or `UPP_<NAME>_FILE`). Outside
`UPP_ENV=development` or `test` the platform refuses to start without `UPP_DATA_KEYS`
(`<id>:<base64 32-byte key>`, comma-separated, first one active) and `UPP_LEDGER_SALT`
(32 characters or more). An unset `UPP_ENV` is treated as production.

```sh
export UPP_ENV=development
docker compose up -d db
uv sync --group dev
uv run alembic upgrade head      # migrates DATABASE_URL (default: local upp database)
uv run pytest                    # builds a fresh upp_test database from the migrations
uv run ruff check . && uv run ruff format --check .
uv run python -m upp.ledger.verify   # exit 1 if the ledger chain is broken
uv run python -m bench.ledger_load --lots 10000 --rooms 2000 --workers 4   # disposable DB only
uv run python -m bench.portfolio --units 100000 && uv run python -m bench.scale   # disposable DB only
```

To see the doors on synthetic Kingsbrook data (development only):

```sh
createdb upp_demo
export DATABASE_URL=postgresql+psycopg://upp:upp@localhost:5432/upp_demo
uv run alembic upgrade head
uv run python -m upp.web.demo        # prints the sign-ins; password "welcome home to kingsbrook"
uv run uvicorn upp.web.app:create_app --factory --port 8077
```

Outside development the web app needs `UPP_WEB_SECRET`.

`DATABASE_URL` and `TEST_DATABASE_URL` override the defaults
(`postgresql+psycopg://upp:upp@localhost:5432/upp` and `.../upp_test`).

## Layout

```
migrations/versions/   schema, constraints and triggers, one file per step
src/upp/               application code, one package per domain
tests/                 run against a real PostgreSQL database, never a mock
bench/                 peak-load benchmark for the ledger
docs/decisions/        technology and design decision records
vendor/python-accounting/  the ledger library fork (MIT); UPSTREAM.md records every change
```
