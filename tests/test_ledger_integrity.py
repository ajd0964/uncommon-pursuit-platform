from datetime import datetime

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.ledger_helpers import open_books, rent_and_payment
from upp.ledger import ledger_engine, ledger_session, verify_chain


def sql(engine, statement, **params):
    with engine.begin() as c:
        return c.execute(text(statement), params)


COPY_ROW = (
    "INSERT INTO ledger.recyclable (id, recycled_type, created_at, updated_at) "
    "VALUES (:n, 'Ledger', now(), now())",
    "INSERT INTO ledger.ledger "
    "SELECT :n, transaction_date, entry_type, amount, {hash}, transaction_id, currency_id, "
    "post_account_id, folio_account_id, line_item_id, tax_id, entity_id "
    "FROM ledger.ledger WHERE id = :i",
)


def copy_row(c, source_id, new_id, keep_hash=False):
    """Insert a duplicate of a ledger row directly, with or without its hash."""
    c.execute(text(COPY_ROW[0]), {"n": new_id})
    c.execute(
        text(COPY_ROW[1].format(hash="hash" if keep_hash else "NULL")),
        {"n": new_id, "i": source_id},
    )


def first_ledger_id(engine, transaction_id):
    return sql(
        engine, "SELECT min(id) FROM ledger.ledger WHERE transaction_id = :t", t=transaction_id
    ).scalar_one()


@pytest.fixture
def posted(ledger_db):
    engine, s = ledger_db
    books = open_books(s)
    invoice, receipt = rent_and_payment(s, books)
    return engine, s, books, invoice, receipt


# The chain ------------------------------------------------------------------------------


def test_every_posted_row_is_sealed_into_the_chain(posted):
    engine, *_ = posted
    with engine.connect() as c:
        ledger_rows = c.execute(text("SELECT count(*) FROM ledger.ledger")).scalar_one()
        links = c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one()
        assert ledger_rows == links == 4  # two balanced postings, two rows each
        assert verify_chain(c) == []
        # Each entity's chain starts from a genesis that commits to the trunk (decision 0063).
        first, genesis = c.execute(
            text(
                "SELECT prev_digest, ledger.shard_genesis(entity_id) FROM ledger.chain "
                "WHERE entity_seq = 1"
            )
        ).one()
        assert first == genesis != "GENESIS"


def test_the_library_still_reports_its_own_rows_secure(posted):
    _, s, _, invoice, receipt = posted
    assert invoice.is_secure(s) and receipt.is_secure(s)


def _bypassing_triggers(url, statement=None, action=None, **params):
    """A superuser who switches off triggers: the attack the chain exists to catch."""
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        if action:
            action(c)
        else:
            c.execute(text(statement), params)
    eng.dispose()


def test_chain_detects_an_altered_row(posted, ledger_url):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    _bypassing_triggers(
        ledger_url, "UPDATE ledger.ledger SET amount = 6.50 WHERE id = :i", i=target
    )
    with engine.connect() as c:
        problems = verify_chain(c)
    assert [(p.ledger_id, p.problem) for p in problems] == [
        (target, "ledger row differs from what was sealed")
    ]


def test_chain_detects_a_deleted_row(posted, ledger_url):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    _bypassing_triggers(ledger_url, "DELETE FROM ledger.ledger WHERE id = :i", i=target)
    with engine.connect() as c:
        problems = verify_chain(c)
    assert [(p.ledger_id, p.problem) for p in problems] == [(target, "ledger row is missing")]


def test_chain_detects_a_row_slipped_in_without_a_seal(posted, ledger_url):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    _bypassing_triggers(ledger_url, action=lambda c: copy_row(c, target, 9999, keep_hash=True))
    with engine.connect() as c:
        problems = verify_chain(c)
    assert [(p.ledger_id, p.problem) for p in problems] == [
        (9999, "ledger row is not in the chain")
    ]


def test_the_chain_itself_cannot_be_edited(posted):
    engine, *_ = posted
    with pytest.raises(DBAPIError, match="append-only"):
        sql(engine, "UPDATE ledger.chain SET digest = 'x' WHERE seq = 1")
    with pytest.raises(DBAPIError, match="append-only"):
        sql(engine, "DELETE FROM ledger.chain WHERE seq = 4")


def test_an_unsealed_row_is_refused_at_commit(posted):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    with pytest.raises(DBAPIError, match="not sealed"), engine.begin() as c:
        copy_row(c, target, 9998)


# Posted rows cannot change ---------------------------------------------------------------


def test_posted_ledger_rows_cannot_be_changed_or_deleted(posted):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    with pytest.raises(DBAPIError, match="cannot be changed"):
        sql(engine, "UPDATE ledger.ledger SET amount = 1 WHERE id = :i", i=target)
    with pytest.raises(DBAPIError, match="cannot be changed"):
        sql(engine, "UPDATE ledger.ledger SET hash = 'resealed' WHERE id = :i", i=target)
    with pytest.raises(DBAPIError, match="cannot be deleted"):
        sql(engine, "DELETE FROM ledger.ledger WHERE id = :i", i=target)


def test_posted_transaction_cannot_change_but_narration_can(posted):
    engine, _, _, invoice, _ = posted
    with pytest.raises(DBAPIError, match="posted transaction"):
        sql(
            engine,
            "UPDATE ledger.transaction SET transaction_date = transaction_date - interval '1 day' "
            "WHERE id = :i",
            i=invoice.id,
        )
    with pytest.raises(DBAPIError, match="posted transaction"):
        sql(engine, "DELETE FROM ledger.transaction WHERE id = :i", i=invoice.id)
    sql(
        engine,
        "UPDATE ledger.transaction SET narration = 'December lot rent' WHERE id = :i",
        i=invoice.id,
    )


def test_line_items_of_a_posted_transaction_cannot_change(posted):
    engine, _, _, invoice, _ = posted
    with pytest.raises(DBAPIError, match="line item"):
        sql(
            engine, "UPDATE ledger.line_item SET amount = 1 WHERE transaction_id = :i", i=invoice.id
        )


def test_posted_records_cannot_be_soft_deleted(posted):
    engine, _, _, invoice, _ = posted
    target = first_ledger_id(engine, invoice.id)
    for record in (invoice.id, target):
        with pytest.raises(DBAPIError, match="cannot be deleted"):
            sql(engine, "UPDATE ledger.recyclable SET deleted_at = now() WHERE id = :i", i=record)


def test_unposted_records_can_still_be_soft_deleted(ledger_db):
    engine, s = ledger_db
    books = open_books(s)
    sql(engine, "UPDATE ledger.recyclable SET deleted_at = now() WHERE id = :i", i=books.bank.id)


# Reporting periods -------------------------------------------------------------------------


def _set_period(engine, entity_id, year, state):
    sql(
        engine,
        "UPDATE ledger.reporting_period SET status = :s "
        "WHERE entity_id = :e AND calendar_year = :y",
        s=state,
        e=entity_id,
        y=year,
    )


def _copy_row(engine, source_id, new_id):
    with engine.begin() as c:
        copy_row(c, source_id, new_id)


def test_no_posting_into_a_closed_period(posted):
    engine, _, books, invoice, _ = posted
    _set_period(engine, books.entity.id, datetime.now().year, "CLOSED")
    with pytest.raises(DBAPIError, match="is closed"):
        _copy_row(engine, first_ledger_id(engine, invoice.id), 9997)


def test_only_journal_entries_into_an_adjusting_period(posted):
    engine, _, books, invoice, _ = posted
    _set_period(engine, books.entity.id, datetime.now().year, "ADJUSTING")
    with pytest.raises(DBAPIError, match="only journal entries"):
        _copy_row(engine, first_ledger_id(engine, invoice.id), 9996)


# Roles ---------------------------------------------------------------------------------------


def _as_role(url, role):
    eng = ledger_engine(url.render_as_string(hide_password=False))

    @event.listens_for(eng, "connect")
    def _set_role(dbapi_connection, _):
        with dbapi_connection.cursor() as cur:
            cur.execute(f"SET ROLE {role}")

    return eng


def test_the_ledger_writer_role_can_post_and_the_chain_still_seals(ledger_url):
    eng = _as_role(ledger_url, "upp_ledger_writer")
    s = ledger_session(eng)
    try:
        rent_and_payment(s, open_books(s))
        with eng.connect() as c:
            assert c.execute(text("SELECT current_user")).scalar_one() == "upp_ledger_writer"
            assert c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one() == 4
            assert verify_chain(c) == []
    finally:
        s.close()
        eng.dispose()


def test_the_ledger_writer_cannot_write_the_chain(posted, ledger_url):
    eng = _as_role(ledger_url, "upp_ledger_writer")
    try:
        with pytest.raises(ProgrammingError, match="permission denied"):
            sql(eng, "INSERT INTO ledger.chain VALUES (99, 1, 'x', 'y', now())")
    finally:
        eng.dispose()


def test_the_application_role_cannot_write_the_ledger(posted, ledger_url):
    # What the application role may read is scoped by property (decision 0004,
    # tests/test_privacy_controls.py); with no signed-in team member it reads nothing.
    eng = _as_role(ledger_url, "upp_app")
    try:
        assert sql(eng, "SELECT count(*) FROM ledger.ledger").scalar_one() == 0
        with pytest.raises(ProgrammingError, match="permission denied"):
            sql(
                eng,
                "INSERT INTO ledger.recyclable (recycled_type, created_at, updated_at) "
                "VALUES ('Currency', now(), now())",
            )
        with pytest.raises(ProgrammingError, match="permission denied"):
            sql(eng, "UPDATE ledger.transaction SET narration = 'x'")
    finally:
        eng.dispose()
