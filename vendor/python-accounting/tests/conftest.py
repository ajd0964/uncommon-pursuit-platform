import os
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, make_url, text
from python_accounting.models import Entity, Base, Currency, LineItem
from python_accounting.database.session import get_session
from python_accounting.config import config


@pytest.fixture
def freeze_today(monkeypatch):
    """Returns a function that fixes the date the library takes to be today."""

    def freeze(year, month, day):
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(year, month, day, 12, tzinfo=tz)

            @classmethod
            def today(cls):
                return cls.now()

        for module in (
            "python_accounting.database.accounting_functions",
            "python_accounting.database.event_listeners",
            "python_accounting.models.reporting_period",
            "python_accounting.utils.dates",
        ):
            monkeypatch.setattr(f"{module}.datetime", FixedDateTime)

    return freeze


@pytest.fixture
def engine():
    # Fork change: PA_TEST_DATABASE_URL runs the suite on a real server (PostgreSQL),
    # starting each test from an empty public schema. Unset, upstream's in-memory SQLite.
    database = config.database
    template = os.environ.get("PA_TEST_TEMPLATE_URL")
    if template:
        # Fork change: run against the platform's migrated ledger schema, with its integrity
        # triggers and chain, from a fresh copy of a migrated template database per test.
        url = make_url(template)
        copy = f"{url.database}_pa"
        admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{copy}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{copy}" TEMPLATE "{url.database}"'))
        admin.dispose()
        engine = create_engine(
            url.set(database=copy),
            echo=database["echo"],
            connect_args={"options": "-c search_path=ledger"},
        )
        yield engine
        engine.dispose()
        return
    url = os.environ.get("PA_TEST_DATABASE_URL", database["url"])
    engine = create_engine(url, echo=database["echo"])
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    with get_session(engine) as session:
        yield session


@pytest.fixture
def entity(session):
    entity = Entity(name="Test Entity")
    session.add(entity)
    session.commit()
    return session.get(Entity, entity.id)


@pytest.fixture
def currency(session, entity):
    currency = Currency(name="US Dollars", code="USD", entity_id=entity.id)
    session.add(currency)
    session.commit()
    return session.get(Currency, currency.id)


@pytest.fixture
def post_document(session):
    """Returns a function that posts a single line document to the given account."""

    def post(document_type, account, line_account, date, amount):
        document = document_type(
            narration="Test document",
            transaction_date=date,
            account_id=account.id,
            entity_id=account.entity_id,
        )
        session.add(document)
        session.flush()
        line = LineItem(
            narration="Test line",
            account_id=line_account.id,
            amount=Decimal(amount),
            entity_id=account.entity_id,
        )
        session.add(line)
        session.flush()
        document.line_items.add(line)
        session.flush()
        document.post(session)
        return document

    return post


@pytest.fixture
def fixed_today(monkeypatch):
    """Freezes today to midday on 31 January of the current year for reports and bulk assignment."""
    year = datetime.now().year

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(year, 1, 31, 12, tzinfo=tz)

        @classmethod
        def today(cls):
            return cls.now()

    monkeypatch.setattr("python_accounting.utils.dates.datetime", FixedDateTime)
    monkeypatch.setattr("python_accounting.mixins.assigning.datetime", FixedDateTime)
    return FixedDateTime.today()
