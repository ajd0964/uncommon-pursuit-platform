"""Household bank accounts, ACH debits and autopay (decision 0053). Synthetic community;
simulated bank and processor; no money moves."""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.payables import nacha
from upp.payables.bank import BankRefused
from upp.payments import ach, autopay, wallet
from upp.payments.vault import tokenize
from upp.receivables.service import agreement_balance, run_rent
from upp.web.demo import build

DB = "upp_test_autopay"
# A routing number with a good check digit (the Federal Reserve's published test number).
ROUTING = "011000015"
TODAY = date(2026, 12, 9)


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    demo = build(plain, ledger)
    run_rent(ledger, demo["property"], date(2026, 12, 1))
    yield {"plain": plain, "ledger": ledger, **demo}
    plain.dispose()
    ledger.dispose()


def home(world, i):
    _login, h = world["logins"][i]
    return h


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def owe(world, h, amount="400.00"):
    """Give the household something to pay, as a charge in the books."""
    from upp.ledger import unit_of_work
    from upp.receivables.service import _post_charge

    with unit_of_work(world["ledger"]) as s:
        a = (
            s.connection()
            .execute(text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": h.id})
            .mappings()
            .one()
        )
        _post_charge(
            s,
            agreement=dict(a),
            party=h.party_id,
            code="late_fee",
            description="Test charge",
            amount=Decimal(amount),
            account_name="Late fees",
            due_on=date(2026, 12, 1),
            period=None,
            schedule_id=None,
            space_id=None,
        )


def add_verified(world, h) -> str:
    token = wallet.add_bank_account(
        world["ledger"],
        property_id=world["property"],
        party_id=h.party_id,
        routing=ROUTING,
        account="000123456789",
        account_type="checking",
        holder_name=f"{h.given_name} {h.family_name}",
        today=TODAY,
    )
    sent = wallet.demonstration_amounts(token)
    assert (
        wallet.confirm(world["ledger"], token, h.party_id, str(sent.first), str(sent.second))
        == "verified"
    )
    return token


def test_bank_account_is_sealed_and_must_be_confirmed(world):
    h = home(world, 0)
    token = wallet.add_bank_account(
        world["ledger"],
        property_id=world["property"],
        party_id=h.party_id,
        routing=ROUTING,
        account="0001-2345-6789",
        account_type="checking",
        holder_name="Test Holder",
        today=TODAY,
    )
    # The number is sealed: nothing in the payments schema or the vault row holds it.
    sealed = q(world, "SELECT sealed_account FROM vault.bank_account WHERE token = :t", t=token)
    assert b"000123456789" not in bytes(sealed)
    with world["plain"].connect() as c:
        accounts = wallet.bank_accounts(c, h.party_id)
    assert accounts[0]["words"] == "Checking ending 6789"
    assert accounts[0]["status"] == "pending"
    # Not usable until confirmed.
    with pytest.raises(ach.DebitRefused):
        ach.debit(
            world["ledger"],
            h.id,
            token=token,
            amount=Decimal("10"),
            today=TODAY,
            party_id=h.party_id,
        )
    # The same account twice is refused.
    with pytest.raises(BankRefused):
        wallet.add_bank_account(
            world["ledger"],
            property_id=world["property"],
            party_id=h.party_id,
            routing=ROUTING,
            account="000123456789",
            account_type="savings",
            holder_name="Test Holder",
            today=TODAY,
        )
    # Three wrong answers fail it.
    assert wallet.confirm(world["ledger"], token, h.party_id, "0.01", "0.02") == "pending"
    assert wallet.confirm(world["ledger"], token, h.party_id, "x", "0.02") == "pending"
    assert wallet.confirm(world["ledger"], token, h.party_id, "0.01", "0.03") == "failed"
    with pytest.raises(BankRefused):
        wallet.confirm(world["ledger"], token, h.party_id, "0.01", "0.03")
    # The amounts are never stored, only a keyed hash.
    stored = q(world, "SELECT check_hash FROM payments.bank_method WHERE token = :t", t=token)
    sent = wallet.demonstration_amounts(token)
    assert f"{sent.first}" not in stored


def test_bad_routing_number_is_refused(world):
    h = home(world, 0)
    with pytest.raises(BankRefused):
        wallet.add_bank_account(
            world["ledger"],
            property_id=world["property"],
            party_id=h.party_id,
            routing="123456789",
            account="12345678",
            account_type="checking",
            holder_name="X",
            today=TODAY,
        )


def test_another_household_cannot_confirm_or_draw(world):
    h, other = home(world, 1), home(world, 2)
    token = add_verified(world, h)
    with pytest.raises(BankRefused):
        wallet.confirm(world["ledger"], token, other.party_id, "0.10", "0.20")
    with pytest.raises(ach.DebitRefused):
        ach.debit(
            world["ledger"],
            other.id,
            token=token,
            amount=Decimal("5"),
            today=TODAY,
            party_id=other.party_id,
        )


def test_debit_file_and_return(world):
    h = home(world, 3)
    token = add_verified(world, h)
    before = agreement_balance(world["ledger"], h.id)
    r = ach.debit(
        world["ledger"],
        h.id,
        token=token,
        amount=Decimal("100.00"),
        today=TODAY,
        party_id=h.party_id,
    )
    assert agreement_balance(world["ledger"], h.id) == before - Decimal("100.00")
    file_id = ach.send_file(world["ledger"], world["property"], now=datetime(2026, 12, 9, 17))
    assert file_id is not None
    assert q(world, "SELECT status FROM payments.ach_debit WHERE id = :i", i=r.debit_id) == "sent"
    assert q(world, "SELECT effective_on FROM payments.ach_file WHERE id = :i", i=file_id) == date(
        2026, 12, 10
    )
    # Nothing waiting: no second file.
    assert ach.send_file(world["ledger"], world["property"], now=datetime(2026, 12, 9, 18)) is None
    # A debit cannot be edited once sent.
    with world["plain"].begin() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE payments.ach_debit SET amount = 1 WHERE id = :i"), {"i": r.debit_id})
    ach.record_return(world["ledger"], r.debit_id, code="R01", on=date(2026, 12, 11))
    assert agreement_balance(world["ledger"], h.id) == before
    # R01 keeps the account on file.
    assert (
        q(world, "SELECT status FROM payments.bank_method WHERE token = :t", t=token) == "verified"
    )
    msg = q(
        world,
        "SELECT body FROM comms.message WHERE party_id = :p AND subject = "
        "'Your bank payment was returned' ORDER BY created_at DESC LIMIT 1",
        p=h.party_id,
    )
    assert "nothing added" in msg


def test_debit_file_layout():
    body, traces = nacha.build_debits(
        nacha.Origin("011000015", "BANK", "1000000000", "COMMUNITY"),
        [
            nacha.Debit(ROUTING, "123456789", "checking", Decimal("1250.00"), "A B", "X1", True),
            nacha.Debit(ROUTING, "987654321", "savings", Decimal("10.01"), "C D", "X2", False),
        ],
        sec="WEB",
        description="RENT",
        effective=date(2026, 12, 10),
        created=datetime(2026, 12, 9, 17, 0),
    )
    lines = body.splitlines()
    assert all(len(x) == 94 for x in lines)
    assert len(lines) % 10 == 0
    assert lines[1][1:4] == "225" and lines[1][50:53] == "WEB"
    assert lines[2][1:3] == "27" and lines[2][76:78] == "R "
    assert lines[3][1:3] == "37" and lines[3][76:78] == "S "
    # Batch control: debits total in the debit field, credits zero.
    assert lines[4][20:32] == "000000126001" and lines[4][32:44] == "0" * 12
    assert len(traces) == 2


def _choice(token, rule="balance", limit="2000.00", day=9):
    return autopay.Choice(token=token, rule=rule, limit_amount=Decimal(limit), pay_day=day)


def _enroll(world, h, choice):
    household = f"{h.given_name} {h.family_name}"
    with world["ledger"].connect() as c:
        words, _w, _s = autopay.preview(
            c,
            agreement_id=h.id,
            party_id=h.party_id,
            household=household,
            choice=choice,
            today=date(2026, 12, 1),
        )
    return autopay.enroll(
        world["ledger"],
        agreement_id=h.id,
        party_id=h.party_id,
        household=household,
        choice=choice,
        shown_sha256=hashlib.sha256(words.encode()).hexdigest(),
        signed_name=household,
        today=date(2026, 12, 1),
        signed_from="203.0.113.7",
    ), words


def test_autopay_by_bank_draws_once_a_month(world):
    h = home(world, 4)
    token = add_verified(world, h)
    owe(world, h)
    owed = agreement_balance(world["ledger"], h.id)
    autopay_id, words = _enroll(world, h, _choice(token))
    assert "authorize" in words and "not a condition of my lease" in words
    stored = q(world, "SELECT authorization_text FROM payments.autopay WHERE id = :i", i=autopay_id)
    assert stored == words
    copy = q(
        world,
        "SELECT purpose FROM comms.message WHERE party_id = :p AND subject = "
        "'Your autopay authorization'",
        p=h.party_id,
    )
    assert copy == "legal"
    # Reminder three days ahead (pay day 9: on the 6th).
    autopay.remind(world["ledger"], on=date(2026, 12, 6))
    assert autopay.remind(world["ledger"], on=date(2026, 12, 6)) == 0  # once only
    out = autopay.run(world["ledger"], on=date(2026, 12, 9), property_id=world["property"])
    mine = [x for x in out if x["autopay_id"] == autopay_id]
    assert mine and mine[0]["outcome"] == "paid" and mine[0]["amount"] == owed
    assert agreement_balance(world["ledger"], h.id) == 0
    # Running again the same month draws nothing more.
    again = autopay.run(world["ledger"], on=date(2026, 12, 10), property_id=world["property"])
    assert autopay_id not in [x["autopay_id"] for x in again]
    # The authorization cannot be edited.
    with world["plain"].begin() as c, pytest.raises(DBAPIError):
        c.execute(
            text("UPDATE payments.autopay SET limit_amount = 1 WHERE id = :i"), {"i": autopay_id}
        )


def test_autopay_limit_and_fixed(world):
    h = home(world, 5)
    token = add_verified(world, h)
    owe(world, h)
    owed = agreement_balance(world["ledger"], h.id)
    autopay_id, _ = _enroll(world, h, _choice(token, rule="fixed", limit="50.00"))
    out = autopay.run(world["ledger"], on=date(2026, 12, 9), property_id=world["property"])
    mine = [x for x in out if x["autopay_id"] == autopay_id][0]
    assert mine["amount"] == Decimal("50.00")
    assert agreement_balance(world["ledger"], h.id) == owed - Decimal("50.00")


def test_signed_name_and_changed_words_are_refused(world):
    h = home(world, 6)
    token = add_verified(world, h)
    household = f"{h.given_name} {h.family_name}"
    with pytest.raises(autopay.AutopayRefused):
        autopay.enroll(
            world["ledger"],
            agreement_id=h.id,
            party_id=h.party_id,
            household=household,
            choice=_choice(token),
            shown_sha256="0" * 64,
            signed_name=household,
            today=date(2026, 12, 1),
        )
    with pytest.raises(autopay.AutopayRefused):
        autopay.enroll(
            world["ledger"],
            agreement_id=h.id,
            party_id=h.party_id,
            household=household,
            choice=_choice(token),
            shown_sha256="0" * 64,
            signed_name="Somebody Else",
            today=date(2026, 12, 1),
        )


def test_return_r10_ends_autopay_and_retires_account(world):
    h = home(world, 7)
    token = add_verified(world, h)
    autopay_id, _ = _enroll(world, h, _choice(token))
    owe(world, h)
    autopay.run(world["ledger"], on=date(2026, 12, 9), property_id=world["property"])
    debit_id = q(
        world,
        "SELECT ach_debit_id FROM payments.autopay_run WHERE autopay_id = :a",
        a=autopay_id,
    )
    ach.send_file(world["ledger"], world["property"], now=datetime(2026, 12, 9, 17))
    ach.record_return(world["ledger"], debit_id, code="R10", on=date(2026, 12, 14))
    assert q(world, "SELECT status FROM payments.autopay WHERE id = :i", i=autopay_id) == "ended"
    assert (
        q(world, "SELECT status FROM payments.bank_method WHERE token = :t", t=token) == "removed"
    )
    assert q(
        world, "SELECT removed_at IS NOT NULL FROM vault.bank_account WHERE token = :t", t=token
    )


def test_autopay_by_card_and_card_decline(world):
    h = home(world, 0)
    good = tokenize(
        world["ledger"],
        party_id=h.party_id,
        pan="4242424242424242",
        exp_month=12,
        exp_year=2030,
        cvc="123",
        funding="credit",
        today=TODAY,
        save=True,
    )
    autopay_id, words = _enroll(world, h, _choice(good, day=10))
    assert "Visa card ending 4242" in words
    out = autopay.run(world["ledger"], on=date(2026, 12, 10), property_id=world["property"])
    mine = [x for x in out if x["autopay_id"] == autopay_id][0]
    assert mine["outcome"] in ("paid", "nothing_owed")
    bad = tokenize(
        world["ledger"],
        party_id=h.party_id,
        pan="4000000000000002",
        exp_month=12,
        exp_year=2030,
        cvc="123",
        funding="credit",
        today=TODAY,
        save=True,
    )
    second, _ = _enroll(world, h, _choice(bad, day=11))
    assert q(world, "SELECT status FROM payments.autopay WHERE id = :i", i=autopay_id) == "ended"
    assert second != autopay_id


def test_end_by_household_only(world):
    h, other = home(world, 1), home(world, 2)
    token = q(
        world,
        "SELECT token FROM payments.bank_method WHERE party_id = :p AND status = 'verified' "
        "LIMIT 1",
        p=h.party_id,
    )
    autopay_id, _ = _enroll(world, h, _choice(token, day=20))
    assert not autopay.end(
        world["ledger"], autopay_id, by="x", reason="mine now", party_id=other.party_id
    )
    assert autopay.end(
        world["ledger"], autopay_id, by="household", reason="I'll pay myself", party_id=h.party_id
    )
    assert (
        q(
            world,
            "SELECT purpose FROM comms.message WHERE party_id = :p AND subject = "
            "'Your autopay has ended'",
            p=h.party_id,
        )
        == "legal"
    )
