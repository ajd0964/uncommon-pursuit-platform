"""Scale (decision 0070): one hash chain per entity, verified per entity, with each entity
posting under its own lock; the ledger's lookups indexed; and the scale benchmark runnable
on a small portfolio."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.ledger_helpers import open_books, rent_and_payment
from upp.ledger import ledger_engine, ledger_session, verify_chain


def _problems(c, entities=None):
    if entities is None:
        return c.execute(text("SELECT ledger_id, problem FROM ledger.verify_chain()")).all()
    return c.execute(
        text("SELECT ledger_id, problem FROM ledger.verify_chain(CAST(:e AS integer[]))"),
        {"e": entities},
    ).all()


@pytest.fixture
def two_entities(ledger_db):
    engine, s = ledger_db
    a = open_books(s, "Entity A")  # a library session is scoped to one entity
    rent_and_payment(s, a)
    s_b = ledger_session(engine)
    b = open_books(s_b, "Entity B")
    rent_and_payment(s_b, b)
    b_id = b.entity.id
    s_b.close()
    rent_and_payment(s, a)
    return engine, a.entity.id, b_id


def test_each_entity_has_its_own_gap_free_chain(two_entities):
    engine, a, b = two_entities
    with engine.connect() as c:
        rows = c.execute(text("SELECT entity_id, entity_seq FROM ledger.chain ORDER BY seq")).all()
        by_entity = {}
        for entity, seq in rows:
            by_entity.setdefault(entity, []).append(seq)
        assert by_entity == {a: [1, 2, 3, 4, 5, 6, 7, 8], b: [1, 2, 3, 4]}
        # The chain row's entity is always its ledger row's entity.
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM ledger.chain c JOIN ledger.ledger l "
                    "ON l.id = c.ledger_id WHERE l.entity_id <> c.entity_id"
                )
            ).scalar_one()
            == 0
        )
        assert verify_chain(c) == []
        assert _problems(c, [a]) == [] and _problems(c, [b]) == []


def test_a_tampered_row_shows_in_its_own_entity_only(two_entities, ledger_url):
    engine, a, b = two_entities
    eng = create_engine(ledger_url)
    with eng.connect() as c:
        target = c.execute(
            text("SELECT min(id) FROM ledger.ledger WHERE entity_id = :a"), {"a": a}
        ).scalar_one()
    with eng.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE ledger.ledger SET amount = 6.50 WHERE id = :i"), {"i": target})
    eng.dispose()
    with engine.connect() as c:
        expected = [(target, "ledger row differs from what was sealed")]
        assert _problems(c, [a]) == expected
        assert _problems(c, [b]) == []
        assert _problems(c) == expected


def test_a_link_cannot_be_moved_to_another_entitys_chain(two_entities, ledger_url):
    engine, a, b = two_entities
    eng = create_engine(ledger_url)
    with eng.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(
            text(
                "UPDATE ledger.chain SET entity_id = :b, entity_seq = 99 "
                "WHERE entity_id = :a AND entity_seq = 8"
            ),
            {"a": a, "b": b},
        )
    eng.dispose()
    with engine.connect() as c:
        problems = {p for _, p in _problems(c, [b])}
        assert "link is in another entity's chain" in problems
        assert "sequence gap before this link" in problems


def test_every_chain_commits_to_the_trunk_head(ledger_db):
    engine, _ = ledger_db
    with engine.connect() as c:
        head = c.execute(text("SELECT head_seq, head_digest FROM ledger.chain_trunk")).one()
        assert head == (0, "GENESIS")  # a fresh database: nothing sealed before sharding
        g1, g2 = c.execute(text("SELECT ledger.shard_genesis(1), ledger.shard_genesis(2)")).one()
        assert g1 != g2 and len(g1) == 64
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as c:
        c.execute(text("UPDATE ledger.chain_trunk SET head_digest = 'x'"))


def test_the_head_a_close_certifies_is_the_entitys_own(two_entities):
    engine, a, b = two_entities
    with engine.connect() as c:
        last_a = c.execute(
            text(
                "SELECT seq, digest FROM ledger.chain WHERE entity_id = :a "
                "ORDER BY entity_seq DESC LIMIT 1"
            ),
            {"a": a},
        ).one()
        assert c.execute(text("SELECT * FROM ledger.chain_head(:a)"), {"a": a}).one() == last_a
        # An entity with nothing posted certifies the trunk's head.
        assert c.execute(text("SELECT * FROM ledger.chain_head(999)")).one() == (0, "GENESIS")


def test_entities_post_in_parallel_but_one_entity_posts_in_order(ledger_url):
    """The point of sharding: a posting held open at one entity does not block another
    entity's posting (under the single chain it waited); a second posting at the same entity
    still waits for that entity's chain."""
    url = ledger_url.render_as_string(hide_password=False)
    first = ledger_engine(url)
    s = ledger_session(first)
    a = open_books(s, "Entity A")
    rent_and_payment(s, a)
    a_id = a.entity.id
    s.close()

    def hold(entity_id):
        conn = first.connect()
        tx = conn.begin()
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('upp.ledger.chain'), :e)"),
            {"e": entity_id},
        )
        return conn, tx

    second = ledger_engine(url, connect_args={"options": "-c lock_timeout=1000"})
    s2 = ledger_session(second)
    held = [hold(a_id)]
    try:
        c = open_books(s2, "Entity C")
        rent_and_payment(s2, c)  # A's chain is held; C posts at once
        held.append(hold(c.entity.id))
        with pytest.raises(DBAPIError, match="lock timeout"):
            rent_and_payment(s2, c)
        s2.rollback()
    finally:
        for conn, tx in held:
            tx.rollback()
            conn.close()
        s2.close()
        second.dispose()
        first.dispose()


# Indexes ----------------------------------------------------------------------------------

# Foreign keys on tables that grow with the number of entities, accounts or bank accounts,
# not with postings, people or bank lines, or whose lookups another index already leads
# (an entity's rows are always read through their transaction): an index would only cost
# writes.
UNINDEXED_BY_DESIGN = {
    ("ledger", t, c)
    for t, c in (
        ("account", "category_id"),
        ("account", "currency_id"),
        ("assignment", "entity_id"),
        ("balance", "currency_id"),
        ("balance", "reporting_period_id"),
        ("bank_account", "entity_id"),
        ("bank_statement", "source_document"),
        ("category", "entity_id"),
        ("currency", "entity_id"),
        ("deposit", "bank_account_id"),
        ("deposit", "statement_document"),
        ("entity", "currency_id"),
        ("entity", "reporting_period_id"),
        ("ledger", "currency_id"),
        ("ledger", "tax_id"),
        ("line_item", "entity_id"),
        ("line_item", "tax_id"),
        ("payment", "bank_account_id"),
        ("reconciliation", "bank_account_id"),
        ("recycled", "entity_id"),
        ("recycled", "recycled_id"),
        ("reporting_period", "entity_id"),
        ("tax", "account_id"),
        ("tax", "entity_id"),
        ("transaction", "currency_id"),
        ("user", "entity_id"),
    )
}


def test_every_ledger_lookup_column_has_an_index(engine):
    """Every single-column foreign key in the ledger schema leads some index, except those
    named above, so no posting or report reads a whole ledger table to find its rows."""
    with engine.connect() as c:
        missing = c.execute(
            text(
                """
                SELECT n.nspname, t.relname, a.attname
                  FROM pg_constraint k
                  JOIN pg_class t ON t.oid = k.conrelid
                  JOIN pg_namespace n ON n.oid = t.relnamespace
                  JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.conkey[1]
                 WHERE k.contype = 'f' AND n.nspname = 'ledger'
                   AND array_length(k.conkey, 1) = 1
                   AND a.attname <> 'id'
                   AND NOT EXISTS (
                       SELECT 1 FROM pg_index i
                        WHERE i.indrelid = t.oid AND i.indkey[0] = k.conkey[1])
                 ORDER BY 1, 2, 3
                """
            )
        ).all()
    assert {tuple(m) for m in missing} <= UNINDEXED_BY_DESIGN


# The benchmark itself -------------------------------------------------------------------


def test_the_scale_benchmark_runs_on_a_small_portfolio(ledger_url):
    from bench import portfolio, scale

    url = ledger_url.render_as_string(hide_password=False)
    built = portfolio.build(url, 1000, workers=2)
    assert built["units"] == 1000 and set(built["by_class"]) == {"mh", "mf", "mu", "hosp"}
    rent = scale.rent_run(url, 1, scale.MONTH, limit=1)
    assert rent["postings"] > 0
    audit = scale.night_audit(url, 2, scale.NIGHT, limit=1)
    assert audit["room_nights"] > 0
    again = scale.rent_run(url, 1, scale.MONTH, limit=1)
    assert again["postings"] == 0  # the rent run stays idempotent
    close = scale.close_property(url, "F001", scale.MONTH)
    assert "integrity" in close["by_agent"]
    with create_engine(url).connect() as c:
        assert verify_chain(c) == []
    # The totals the database keeps as postings land equal the journal they summarise
    # (decision 0070): by account and day, and each lease's receivable balance.
    with create_engine(url).connect() as c:
        by_day = c.execute(
            text(
                "SELECT entity_id, post_account_id, transaction_date::date AS day, "
                "sum(CASE entry_type WHEN 'DEBIT' THEN amount ELSE -amount END) AS amount "
                "FROM ledger.ledger GROUP BY 1, 2, 3 "
                "EXCEPT SELECT ledger_entity_id, account_id, day, amount FROM ledger.account_day"
            )
        ).all()
        assert by_day == []
        rolled = c.execute(text("SELECT count(*) FROM ledger.account_day")).scalar_one()
        assert rolled > 0
        owed = c.execute(
            text(
                "SELECT agreement_id, sum(signed_amount) FROM ledger.journal_line "
                "WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL "
                "GROUP BY agreement_id "
                "EXCEPT SELECT agreement_id, balance FROM ledger.agreement_receivable"
            )
        ).all()
        assert owed == []
        assert c.execute(text("SELECT count(*) FROM ledger.agreement_receivable")).scalar_one()


def test_the_rollups_match_the_journal_after_ordinary_postings(two_entities):
    engine, a, b = two_entities
    with engine.connect() as c:
        diff = c.execute(
            text(
                "SELECT entity_id, post_account_id, transaction_date::date, "
                "sum(CASE entry_type WHEN 'DEBIT' THEN amount ELSE -amount END) "
                "FROM ledger.ledger GROUP BY 1, 2, 3 "
                "EXCEPT SELECT ledger_entity_id, account_id, day, amount FROM ledger.account_day"
            )
        ).all()
        assert diff == []
        assert (
            c.execute(
                text(
                    "SELECT count(DISTINCT ledger_entity_id) FROM ledger.account_day "
                    "WHERE ledger_entity_id IN (:a, :b)"
                ),  # fmt: skip
                {"a": a, "b": b},
            ).scalar_one()
            == 2
        )
