"""Test database: rebuilt from the migrations once per run; each test runs inside a
transaction that is rolled back, so tests never see each other's rows."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from upp.migrate import upgrade

TEST_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://upp:upp@localhost:5432/upp_test"
)


@pytest.fixture(scope="session")
def engine():
    url = make_url(TEST_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        c.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    upgrade(TEST_URL)
    eng = create_engine(url)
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


def run_deferred_checks(session: Session) -> None:
    """Fire constraint triggers that would otherwise wait for commit."""
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
