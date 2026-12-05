"""Test databases.

A template database is built from the migrations once per run. Most tests use a copy of
it inside a transaction that is rolled back. Ledger tests, which commit (the accounting
library commits as part of its API), get a fresh copy of the template for each test.
"""

from __future__ import annotations

import os
from contextlib import contextmanager

# Tests run with the published development secrets; production refuses them (upp.config).
os.environ.setdefault("UPP_ENV", "test")

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from upp.ledger import ledger_engine, ledger_session
from upp.migrate import upgrade

TEST_URL = make_url(
    os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://upp:upp@localhost:5432/upp_test")
)
TEMPLATE = f"{TEST_URL.database}_template"
LEDGER_DB = f"{TEST_URL.database}_ledger"


def _admin():
    return create_engine(TEST_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")


def _recreate(admin, name: str, template: str | None = None) -> None:
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        suffix = f' TEMPLATE "{template}"' if template else ""
        c.execute(text(f'CREATE DATABASE "{name}"{suffix}'))


@pytest.fixture(scope="session")
def admin():
    eng = _admin()
    _recreate(eng, TEMPLATE)
    upgrade(TEST_URL.set(database=TEMPLATE).render_as_string(hide_password=False))
    _recreate(eng, TEST_URL.database, TEMPLATE)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def engine(admin):
    eng = create_engine(TEST_URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    connection = engine.connect()
    outer = connection.begin()
    s = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield s
    finally:
        s.close()
        outer.rollback()
        connection.close()


@pytest.fixture
def ledger_url(admin) -> URL:
    _recreate(admin, LEDGER_DB, TEMPLATE)
    return TEST_URL.set(database=LEDGER_DB)


@pytest.fixture
def ledger_db(ledger_url):
    """(engine, accounting session) on a fresh, fully migrated database."""
    eng = ledger_engine(ledger_url.render_as_string(hide_password=False))
    s = ledger_session(eng)
    try:
        yield eng, s
    finally:
        s.close()
        eng.dispose()


def run_deferred_checks(session: Session) -> None:
    """Fire constraint triggers that would otherwise wait for commit."""
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))


@contextmanager
def db_raises(session: Session, exc, match: str | None = None):
    """Expect a database error inside a savepoint, so the test can keep using the session."""
    with pytest.raises(exc, match=match), session.begin_nested():
        yield


@contextmanager
def as_role(session: Session, role: str, session_token: str | None = None):
    """Run the block as a database role (upp_app, upp_auth), optionally carrying a sign-in
    session token, as the doors and the sign-in service will."""
    session.flush()
    session.execute(text(f"SET ROLE {role}"))
    session.execute(text("SELECT set_config('upp.session', :t, false)"), {"t": session_token or ""})
    try:
        yield session
    finally:
        session.execute(text("RESET ROLE"))
        session.execute(text("SELECT set_config('upp.session', '', false)"))
