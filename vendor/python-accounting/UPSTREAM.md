# python-accounting (forked)

| | |
|---|---|
| Upstream | https://github.com/ekmungai/python-accounting |
| Pinned commit | `b77367ebd1c31b24cc11a597ed0aa361be23eb5e` (2026-11-12) |
| Upstream version | 2.1.0 |
| License | MIT, Copyright (c) 2024 Edward Mungai (see `LICENSE`, kept unchanged) |
| Vendored | 2026-12-04 |

This directory is our fork. The first commit that added it is a byte-for-byte copy of
`python_accounting/`, `tests/`, `config.toml`, `LICENSE`, `README.md` and `CHANGELOG` at the
pinned commit, so `git diff` against that commit shows every change we have made. We take
upstream fixes only when they suit us, by hand, recorded below.

## Changes from upstream

| Date | File | Change | Why |
|---|---|---|---|
| 2026-12-04 | `tests/conftest.py` | With `PA_TEST_TEMPLATE_URL` set, each test runs on a fresh copy of the platform's migrated database, in the `ledger` schema, under the integrity triggers and chain of migration 0004. | Proves the database controls never get in the library's way: all 162 tests pass under them. |
| 2026-12-04 | `tests/conftest.py` | The `engine` fixture reads `PA_TEST_DATABASE_URL` and, on PostgreSQL, starts each test from an empty `public` schema; it disposes the engine after the test. Unset, it uses upstream's in-memory SQLite as before. | The platform runs the ledger on PostgreSQL, so the library's own suite must pass there. All 162 upstream tests pass on PostgreSQL 16 and on SQLite. |

Packaging: the library is installed from this directory (see `pyproject.toml`); its
`mysqlclient` and `psycopg2` requirements are not carried, because the platform uses
psycopg 3 and does not use MySQL. `config.toml` stays beside the package, where
`python_accounting/config.py` looks for it.

## Running its suite

```sh
cd vendor/python-accounting
uv run --project ../.. python -m pytest -q                                  # SQLite
PA_TEST_DATABASE_URL=postgresql+psycopg://upp:upp@localhost:5432/pa_test \
  uv run --project ../.. python -m pytest -q                                # PostgreSQL
PA_TEST_TEMPLATE_URL=postgresql+psycopg://upp:upp@localhost:5432/upp_test_template \
  uv run --project ../.. python -m pytest -q                                # hardened schema
```

The template database is built by the platform's own test run (`uv run pytest`).
