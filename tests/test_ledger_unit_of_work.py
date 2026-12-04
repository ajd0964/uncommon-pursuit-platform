"""The library commits inside every posting. These tests pin that behaviour and show that
platform code, which posts through unit_of_work, gets all-or-nothing transactions."""

from __future__ import annotations

import pytest
from python_accounting.transactions import ClientInvoice
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.entity import EntityKind, create_entity
from upp.ledger import ledger_engine, ledger_session, unit_of_work, verify_chain
from upp.ledger.books import open_books, post, use_books


class Boom(Exception):
    pass


@pytest.fixture
def setup(ledger_url):
    url = ledger_url.render_as_string(hide_password=False)
    plain = create_engine(url)
    with Session(plain) as s:
        e = create_entity(
            s, shortcode="KEP", legal_name="Kingsbrook Estates", kind=EntityKind.PROPERTY
        ).id
        s.commit()
    plain.dispose()
    engine = ledger_engine(url)
    with unit_of_work(engine) as s:
        open_books(s, e, "Kingsbrook Estates")
    yield engine, e
    engine.dispose()


def count(engine, table):
    with engine.connect() as c:
        return c.execute(text(f"SELECT count(*) FROM ledger.{table}")).scalar_one()


def rent(s, e, amount="650.00"):
    b = use_books(s, e)
    return post(
        s,
        ClientInvoice,
        b["Resident receivables"],
        [(b["Lot rent"], amount)],
        narration="Lot rent",
        subledger="receivables",
        property_id=e,
    )


def test_an_engine_bound_library_session_commits_each_posting_on_its_own(setup):
    engine, e = setup
    s = ledger_session(engine)
    rent(s, e)
    s.rollback()  # too late: the library already committed the posting
    s.close()
    assert count(engine, "ledger") == 2


def test_unit_of_work_posts_everything_or_nothing(setup):
    engine, e = setup
    with pytest.raises(Boom), unit_of_work(engine) as s:
        rent(s, e)
        rent(s, e, "50.00")
        raise Boom("the charge write after the postings failed")
    assert count(engine, "ledger") == 0
    assert count(engine, "chain") == 0
    assert count(engine, "posting_context") == 0

    with unit_of_work(engine) as s:
        rent(s, e)
        rent(s, e, "50.00")
    assert count(engine, "ledger") == 4
    with engine.connect() as c:
        assert verify_chain(c) == []
