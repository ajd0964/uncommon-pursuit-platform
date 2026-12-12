"""Stage 1 of running our own card processing (decision 0033): card payments from
authorization to settlement in our own books. Simulated processor; synthetic community; no
money moves."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.payments.service import (
    PaymentRefused,
    charge_card,
    import_settlement,
    parse_settlement,
    return_payment,
    void,
)
from upp.receivables.service import agreement_balance
from upp.web.demo import build

DB = "upp_test_cards"
DAY = date(2026, 12, 8)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    prop = (
        plain.connect()
        .execute(text("SELECT entity_id FROM inventory.property_profile LIMIT 1"))
        .scalar()
    )
    yield {"plain": plain, "ledger": ledger, "prop": prop, **demo}
    plain.dispose()
    ledger.dispose()


def q(world, sql, **params):
    with world["ledger"].connect() as c:
        return c.execute(text(sql), params).scalar()


_used: set = set()


def household(world):
    with world["ledger"].connect() as c:
        ids = c.execute(
            text(
                "SELECT a.id FROM agreement.agreement a WHERE a.status IN ('active', 'draft') "
                "AND a.type = 'lot_lease' AND EXISTS (SELECT 1 FROM agreement.agreement_party "
                "ap WHERE ap.agreement_id = a.id AND ap.role = 'lessee') ORDER BY a.id"
            )
        ).scalars()
        for i in ids:
            if i not in _used:
                _used.add(i)
                return i
    raise AssertionError("no household left")


def balance(world, agreement_id) -> Decimal:
    with world["ledger"].connect() as c:
        return agreement_balance(c, agreement_id)


def clearing_balance(world, prop) -> Decimal:
    return q(
        world,
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN ledger.bank_account b ON b.ledger_account_id = j.account_id "
        "WHERE b.entity_id = :p AND b.purpose = 'card_clearing'",
        p=prop,
    )


def test_approved_card_credits_the_household_into_card_clearing(world):
    a = household(world)
    before = balance(world, a)
    r = charge_card(
        world["ledger"], a, amount=Decimal("125.00"), token="tok_visa_4242", received_on=DAY
    )
    assert r.status == "captured" and r.payment_id
    assert balance(world, a) == before - Decimal("125.00")
    # The money is in card clearing, not the operating bank, until it settles.
    assert (
        q(
            world,
            "SELECT b.purpose FROM ledger.payment p JOIN ledger.bank_account b ON b.id = "
            "p.bank_account_id WHERE p.id = :p",
            p=r.payment_id,
        )
        == "card_clearing"
    )
    assert q(world, "SELECT reference FROM ledger.payment WHERE id = :p", p=r.payment_id) == (
        "Visa ending 4242"
    )
    kinds = q(
        world,
        "SELECT string_agg(kind, ',' ORDER BY at) FROM payments.intent_event WHERE intent_id = :i",
        i=r.intent_id,
    )
    assert kinds == "created,authorized,captured"


def test_decline_is_recorded_and_nothing_is_posted(world):
    a = household(world)
    before = balance(world, a)
    r = charge_card(
        world["ledger"], a, amount=Decimal("80.00"), token="tok_insufficient", received_on=DAY
    )
    assert r.status == "declined" and r.decline_reason == "Not enough funds on the card"
    assert r.payment_id is None
    assert balance(world, a) == before
    assert q(world, "SELECT status FROM payments.intent WHERE id = :i", i=r.intent_id) == "declined"


def test_card_numbers_are_refused(world):
    a = household(world)
    with pytest.raises(DBAPIError):
        charge_card(
            world["ledger"], a, amount=Decimal("10.00"), token="4111111111111111", received_on=DAY
        )


def test_status_only_moves_forward(world):
    a = household(world)
    r = charge_card(
        world["ledger"], a, amount=Decimal("20.00"), token="tok_visa_4242", received_on=DAY
    )
    with (
        pytest.raises(DBAPIError, match="cannot go from captured to authorized"),
        world["ledger"].begin() as c,
    ):
        c.execute(
            text("UPDATE payments.intent SET status = 'authorized' WHERE id = :i"),
            {"i": r.intent_id},
        )
    with pytest.raises(DBAPIError, match="recorded once"), world["ledger"].begin() as c:
        c.execute(text("UPDATE payments.intent SET amount = 1 WHERE id = :i"), {"i": r.intent_id})
    with pytest.raises(PaymentRefused):
        void(world["ledger"], r.intent_id)


def _file(rows):
    head = "batch_ref,deposit_on,processor_ref,kind,amount,fee\n"
    return head + "\n".join(",".join(str(x) for x in r) for r in rows)


def test_settlement_matches_moves_net_to_bank_and_books_fees(world):
    prop = world["prop"]
    a, b = household(world), household(world)
    r1 = charge_card(
        world["ledger"], a, amount=Decimal("300.00"), token="tok_visa_4242", received_on=DAY
    )
    r2 = charge_card(
        world["ledger"], b, amount=Decimal("200.00"), token="tok_mastercard_5100", received_on=DAY
    )
    ref = {
        i: q(world, "SELECT processor_ref FROM payments.intent WHERE id = :i", i=i)
        for i in (r1.intent_id, r2.intent_id)
    }
    clearing_before = clearing_balance(world, prop)
    sid = import_settlement(
        world["ledger"],
        prop,
        _file(
            [
                ("B-1001", "2026-12-10", ref[r1.intent_id], "sale", "300.00", "8.70"),
                ("B-1001", "2026-12-10", ref[r2.intent_id], "sale", "200.00", "5.80"),
            ]
        ),
        file_name="settlement_B-1001.csv",
    )
    s = dict(
        world["ledger"]
        .connect()
        .execute(text("SELECT gross, fees, net FROM payments.settlement WHERE id = :s"), {"s": sid})
        .mappings()
        .one()
    )
    assert s == {"gross": Decimal("500.00"), "fees": Decimal("14.50"), "net": Decimal("485.50")}
    assert clearing_balance(world, prop) == clearing_before - Decimal("500.00")
    assert (
        q(
            world,
            "SELECT count(*) FROM payments.intent WHERE id IN (:a, :b) AND status = 'settled'",
            a=r1.intent_id,
            b=r2.intent_id,
        )
        == 2
    )
    fee_total = q(
        world,
        "SELECT sum(j.signed_amount) FROM ledger.journal_line j JOIN ledger.account ac ON "
        "ac.id = j.account_id WHERE ac.name ILIKE 'card processing fees'",
    )
    assert abs(fee_total) == Decimal("14.50")
    # One fees account, however many deposits.
    assert (
        q(world, "SELECT count(*) FROM ledger.account WHERE name ILIKE 'card processing fees'") == 1
    )
    # The same deposit is never imported twice.
    with pytest.raises(PaymentRefused, match="imported already"):
        import_settlement(
            world["ledger"],
            prop,
            _file([("B-1001", "2026-12-10", ref[r1.intent_id], "sale", "300.00", "8.70")]),
        )


def test_unmatched_lines_become_exceptions(world):
    prop = world["prop"]
    a = household(world)
    r = charge_card(
        world["ledger"], a, amount=Decimal("150.00"), token="tok_visa_4242", received_on=DAY
    )
    ref = q(world, "SELECT processor_ref FROM payments.intent WHERE id = :i", i=r.intent_id)
    sid = import_settlement(
        world["ledger"],
        prop,
        _file(
            [
                ("B-1002", "2026-12-11", ref, "sale", "155.00", "4.50"),
                ("B-1002", "2026-12-11", "sim_unknown", "sale", "40.00", "1.20"),
            ]
        ),
    )
    with world["ledger"].connect() as c:
        problems = dict(
            c.execute(
                text(
                    "SELECT processor_ref, exception FROM payments.settlement_line "
                    "WHERE settlement_id = :s"
                ),
                {"s": sid},
            ).all()
        )
    assert problems[ref].startswith("Amount differs")
    assert problems["sim_unknown"] == "No card payment has this reference"
    assert q(world, "SELECT status FROM payments.intent WHERE id = :i", i=r.intent_id) == "captured"
    assert (
        q(world, "SELECT count(*) FROM ledger.account WHERE name ILIKE 'card processing fees'") == 1
    )


def test_refund_reopens_the_balance(world):
    a = household(world)
    before = balance(world, a)
    r = charge_card(
        world["ledger"], a, amount=Decimal("60.00"), token="tok_visa_4242", received_on=DAY
    )
    charge = return_payment(
        world["ledger"], r.intent_id, kind="refunded", on=DAY, reason="Paid twice"
    )
    assert balance(world, a) == before
    assert q(world, "SELECT code FROM ledger.charge WHERE id = :c", c=charge) == "returned_payment"
    assert q(world, "SELECT status FROM payments.intent WHERE id = :i", i=r.intent_id) == "refunded"
    with pytest.raises(PaymentRefused):
        return_payment(world["ledger"], r.intent_id, kind="charged_back", on=DAY)


def test_settlement_file_is_checked_before_anything_posts(world):
    with pytest.raises(PaymentRefused, match="columns"):
        parse_settlement("ref,amount\nx,1")
    with pytest.raises(PaymentRefused, match="one deposit"):
        parse_settlement(
            _file(
                [
                    ("B1", "2026-12-10", "x", "sale", "1", "0"),
                    ("B2", "2026-12-10", "y", "sale", "1", "0"),
                ]
            )
        )
    with pytest.raises(PaymentRefused, match="nets to nothing"):
        import_settlement(
            world["ledger"], world["prop"], _file([("B-9", "2026-12-10", "x", "refund", "10", "0")])
        )


def test_events_and_settlements_are_append_only(world):
    with pytest.raises(DBAPIError), world["ledger"].begin() as c:
        c.execute(text("UPDATE payments.intent_event SET amount = 1"))
    with pytest.raises(DBAPIError), world["ledger"].begin() as c:
        c.execute(text("DELETE FROM payments.settlement"))


def test_a_chargeback_on_a_lease_not_probable_is_never_income(world):
    """Decision 0084: cash that comes back on a lease assessed not probable of collection
    reopens the balance with its income held back again."""
    from upp.receivables import collectibility as col

    a = household(world)
    col.assess(world["ledger"], a, probable=False, on=DAY, why="Months behind", by_party=None)
    r = charge_card(
        world["ledger"], a, amount=Decimal("40.00"), token="tok_visa_4242", received_on=DAY
    )
    charge = return_payment(world["ledger"], r.intent_id, kind="charged_back", on=DAY)
    assert q(
        world, "SELECT reserved FROM ledger.charge_reserved WHERE charge_id = :c", c=charge
    ) == (Decimal("40.00"))
