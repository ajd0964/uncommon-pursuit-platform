"""Currencies (decision 0062; ASC 830): rates, postings in a foreign currency, revaluation of
foreign-currency monetary accounts at the closing rate, and translation of a trial balance
to the reporting currency with its cumulative translation adjustment."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from python_accounting.models import Account
from python_accounting.transactions import JournalEntry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate, db_raises
from upp.fx import rates as fx_rates
from upp.fx import service as fx
from upp.ledger import ledger_engine, unit_of_work
from upp.ledger.books import open_books, post, use_books

DB = "upp_test_fx"


def test_a_rate_is_found_inverted_refused_when_stale_and_one_for_the_same_currency(session):
    conn = session.connection()
    fx_rates.record(conn, "CAD", "USD", "spot", date(2026, 11, 2), "0.72", "test")
    r = fx_rates.rate_for(conn, "CAD", "USD", date(2026, 11, 4))
    assert r.rate == Decimal("0.72") and not r.inverted
    inv = fx_rates.rate_for(conn, "USD", "CAD", date(2026, 11, 4))
    assert inv.inverted and abs(inv.rate - Decimal(1) / Decimal("0.72")) < Decimal("1e-9")
    with pytest.raises(fx_rates.RateMissing, match="more than 7 days"):
        fx_rates.rate_for(conn, "CAD", "USD", date(2026, 11, 20))
    with pytest.raises(fx_rates.RateMissing):
        fx_rates.rate_for(conn, "EUR", "USD", date(2026, 11, 4))
    assert fx_rates.rate_for(conn, "USD", "USD", date(2026, 11, 4)).rate == 1
    # A correction is a new row; the latest recorded for the day stands. Rates never change.
    fx_rates.record(conn, "CAD", "USD", "spot", date(2026, 11, 2), "0.73", "test, corrected")
    assert fx_rates.rate_for(conn, "CAD", "USD", date(2026, 11, 3)).rate == Decimal("0.73")
    with db_raises(session, DBAPIError, "append-only"):
        session.execute(text("UPDATE fx.rate SET rate = 1"))


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    with plain.begin() as c:
        ids = {}
        for code, name in (("FXUS", "Harbour Holdings US LLC"), ("FXCA", "Harbour Canada ULC")):
            ids[code] = c.execute(
                text(
                    "INSERT INTO entity.entity (shortcode, legal_name, kind) "
                    "VALUES (:s, :n, 'spe') RETURNING id"
                ),
                {"s": code, "n": name},
            ).scalar_one()
    with unit_of_work(ledger) as s:
        open_books(s, ids["FXUS"], "Harbour Holdings US LLC")
    with plain.begin() as c:
        fx.set_currencies(c, ids["FXCA"], "CAD", "USD")
    with unit_of_work(ledger) as s:
        open_books(s, ids["FXCA"], "Harbour Canada ULC")
    with plain.begin() as c:
        for d, kind, rate in (
            (date(2026, 11, 2), "spot", "0.72"),
            (date(2026, 11, 30), "closing", "0.75"),
            (date(2026, 12, 31), "closing", "0.70"),
            (date(2026, 12, 31), "average", "0.73"),
        ):
            fx_rates.record(c, "CAD", "USD", kind, d, rate, "test")
    yield {"plain": plain, "ledger": ledger, **ids}
    plain.dispose()
    ledger.dispose()


def balance(world, account_id: int) -> Decimal:
    with world["plain"].connect() as c:
        return Decimal(
            c.execute(
                text(
                    "SELECT coalesce(sum(signed_amount), 0) FROM ledger.journal_line "
                    "WHERE account_id = :a"
                ),
                {"a": account_id},
            ).scalar()
        )


def test_a_foreign_posting_keeps_its_currency_and_revaluation_restates_it(world):
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXUS"])
        bank = fx.hold_in(s, books, "Toronto bank account", Account.AccountType.BANK, "CAD")
        t, r = fx.post_foreign(
            s,
            books,
            JournalEntry,
            books["Investment income"],
            [(bank, Decimal("1000.00"))],
            currency="CAD",
            on=date(2026, 11, 2),
            narration="Interest received in CAD",
            subledger="general",
            credited=True,
        )
        bank_id, tid = bank.id, t.id
    world["cad_bank"] = bank_id
    assert r.rate == Decimal("0.72")
    assert balance(world, bank_id) == Decimal("720.00")
    with world["plain"].connect() as c:
        row = c.execute(
            text(
                "SELECT currency, foreign_amount, functional_amount FROM fx.posting "
                "WHERE transaction_id = :t AND ledger_account_id = :a"
            ),
            {"t": tid, "a": bank_id},
        ).one()
    assert tuple(row) == ("CAD", Decimal("1000.0000"), Decimal("720.0000"))

    # November close: CAD 1,000 at 0.75 is $750, a $30 gain.
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXUS"])
        fx.revalue(s, books, date(2026, 11, 30))
        gl = books[fx.FX_ACCOUNT].id
    assert balance(world, bank_id) == Decimal("750.00")
    assert balance(world, gl) == Decimal("-30.00")  # a credit: a gain

    # December: at 0.70 it is $700; the run posts only the change from November, a $50 loss.
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXUS"])
        rid = fx.revalue(s, books, date(2026, 12, 31))
    assert balance(world, bank_id) == Decimal("700.00")
    assert balance(world, gl) == Decimal("20.00")
    with world["plain"].connect() as c:
        line = c.execute(
            text(
                "SELECT carrying, restated, difference FROM fx.revaluation_line "
                "WHERE revaluation_id = :r"
            ),
            {"r": rid},
        ).one()
    assert tuple(line) == (Decimal("750.0000"), Decimal("700.0000"), Decimal("-50.0000"))


def test_a_foreign_account_refuses_another_currency_and_unconverted_postings(world):
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXUS"])
        bank = s.get(Account, world["cad_bank"])
        with pytest.raises(fx.ForeignPostingRefused, match="held in CAD"):
            fx.post_foreign(
                s,
                books,
                JournalEntry,
                books["Investment income"],
                [(bank, Decimal("5"))],
                currency="EUR",
                on=date(2026, 12, 31),
                narration="x",
                subledger="general",
            )
    # A posting made around post_foreign leaves the account without its CAD amount; the
    # next revaluation refuses rather than restate a balance it cannot know.
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXUS"])
        post(
            s,
            JournalEntry,
            books["Investment income"],
            [(s.get(Account, world["cad_bank"]), Decimal("10"))],
            narration="Posted in dollars by mistake",
            subledger="general",
        )
    with (
        world["plain"].connect() as c,
        pytest.raises(fx.ForeignPostingRefused, match="post_foreign"),
    ):
        fx.revaluation_preview(c, world["FXUS"], date(2026, 12, 31))


def test_the_functional_currency_is_fixed_once_the_books_hold_postings(world):
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXCA"])
        post(
            s,
            JournalEntry,
            books["Owner equity"],
            [(books["Operating bank"], Decimal("10000"))],
            narration="Capital contributed",
            subledger="general",
        )
    with world["plain"].begin() as c, pytest.raises(DBAPIError, match="fixed"):
        fx.set_currencies(c, world["FXCA"], "USD", "USD")


def test_a_canadian_entity_translates_to_dollars_with_its_adjustment(world):
    with unit_of_work(world["ledger"]) as s:
        books = use_books(s, world["FXCA"])
        post(
            s,
            JournalEntry,
            books["Lot rent"],
            [(books["Operating bank"], Decimal("2000"))],
            narration="Lot rent",
            subledger="general",
        )
        equity = books["Owner equity"].id
    start, end = date(2026, 1, 1), date(2026, 12, 31)
    with (
        world["plain"].connect() as c,
        pytest.raises(fx.EquityHistoryMissing, match="(?i)owner equity"),
    ):
        fx.translate(c, world["FXCA"], start, end)
    with world["plain"].begin() as c:
        # CAD 10,000 contributed when a dollar bought 1.40 CAD.
        fx.record_equity_history(c, world["FXCA"], equity, date(2026, 11, 1), "-10000", "-7142.86")
    with world["plain"].connect() as c:
        tb = fx.translate(c, world["FXCA"], start, end)
    rows = {r["name"].lower(): r for r in tb.rows}
    assert rows["operating bank"]["reporting_amount"] == Decimal("8400.00")  # 12,000 at 0.70
    assert rows["lot rent"]["reporting_amount"] == Decimal("-1460.00")  # 2,000 at 0.73
    assert rows["owner equity"]["reporting_amount"] == Decimal("-7142.86")
    assert tb.cta == Decimal("202.86")  # 8,400 - 1,460 - 7,142.86 = -(-202.86)
    assert tb.total == 0


def test_the_console_shows_rates_foreign_accounts_and_the_translation(world):
    from fastapi.testclient import TestClient

    from upp.web.app import create_app
    from upp.web.demo import CONTROLLER, PASSWORD, build

    build(world["plain"], world["ledger"])
    app = create_app(world["plain"], world["ledger"])
    c = TestClient(app, base_url="https://testserver")
    c.post("/sign-in", data={"login": CONTROLLER, "password": PASSWORD})
    page = c.get("/team/currency")
    assert page.status_code == 200
    assert "Currency" in page.text and "CAD" in page.text
