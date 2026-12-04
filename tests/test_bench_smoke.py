"""Keeps the load benchmark runnable: a tiny run on a fresh database."""

from sqlalchemy import create_engine, text

from bench.ledger_load import _entity, run_batch
from upp.ledger import ledger_engine, verify_chain


def test_benchmark_runs_and_leaves_an_intact_chain(ledger_url):
    url = ledger_url.render_as_string(hide_password=False)
    engine = ledger_engine(url)
    try:
        run = run_batch(
            engine,
            _entity(url, "BRR", "Bench"),
            "Bench",
            20,
            revenue="Lot rent",
            receivable="Resident receivables",
            amount="650.00",
            subledger="receivables",
            label="smoke",
        )
        assert run.postings == 20 and run.per_second > 0
        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM ledger.chain")).scalar_one() == 40
            assert verify_chain(c) == []
    finally:
        engine.dispose()
    create_engine(url).dispose()
