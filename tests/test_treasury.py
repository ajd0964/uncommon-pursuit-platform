"""Treasury timing (decision 0064): the pure planner. When each invoice is paid and by what:
the last fee-free bank day, a discount only when it beats what the cash earns, and a card only
where a program is connected and the vendor charges no surcharge."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from upp.payables import treasury as t

D = Decimal


def test_federal_reserve_holidays_follow_the_published_rule():
    h = t.holidays(2027)
    assert date(2027, 1, 18) in h  # Birthday of Martin Luther King, Jr.: third Monday
    assert date(2027, 5, 31) in h  # Memorial Day: last Monday
    assert date(2027, 11, 25) in h  # Thanksgiving: fourth Thursday
    # Juneteenth 2027 is a Saturday: the Reserve Banks open the Friday before.
    assert date(2027, 6, 18) not in h and t.bank_day(date(2027, 6, 18))
    # Independence Day 2027 is a Sunday: closed the Monday after.
    assert date(2027, 7, 5) in h and not t.bank_day(date(2027, 7, 5))
    assert t.on_or_before(date(2027, 7, 5)) == date(2027, 7, 2)


def test_two_ten_net_thirty_is_about_thirty_seven_percent():
    assert t.annualized(D("2"), 10, 30) == D("37.2")
    assert t.annualized(D("1"), 10, 30) == D("18.4")
    assert t.annualized(D("2"), 30, 30) == D("0")


def test_the_due_date_is_met_on_the_last_bank_day_before_it():
    p = t.plan(
        bill_date=date(2027, 6, 5),
        due_on=date(2027, 7, 5),
        amount=D("100"),
        terms=t.Terms(),
        settings=t.Settings(),
        today=date(2027, 6, 7),
    )
    assert p.pay_on == date(2027, 7, 2) and p.method == "ach" and not p.discount
    assert "July 5 is not a bank day" in p.reason


def test_a_discount_is_taken_only_when_it_beats_the_cash_yield():
    terms = t.Terms(discount_pct=D("1"), discount_days=10)
    kw = dict(bill_date=date(2027, 3, 1), due_on=date(2027, 3, 31), amount=D("500"), terms=terms)
    take = t.plan(**kw, settings=t.Settings(cash_yield_pct=D("4")), today=date(2027, 3, 2))
    assert take.pay_on == date(2027, 3, 11) and take.discount == D("5.00")
    skip = t.plan(**kw, settings=t.Settings(cash_yield_pct=D("20")), today=date(2027, 3, 2))
    assert skip.pay_on == date(2027, 3, 31) and not skip.discount
    gone = t.plan(**kw, settings=t.Settings(), today=date(2027, 3, 12))
    assert gone.pay_on == date(2027, 3, 31)
    assert t.discount_if_paid(
        bill_date=date(2027, 3, 1),
        amount=D("500"),
        terms=terms,
        settings=t.Settings(),
        pay_on=date(2027, 3, 12),
    ) == D("0")


def test_past_due_is_paid_now_and_says_so():
    p = t.plan(
        bill_date=date(2027, 1, 1),
        due_on=date(2027, 1, 31),
        amount=D("10"),
        terms=t.Terms(),
        settings=t.Settings(),
        today=date(2027, 2, 3),
    )
    assert p.late and p.pay_on == date(2027, 2, 3) and "Past due" in p.reason


def test_a_card_only_with_a_program_and_no_surcharge():
    card = t.Settings(card_program="Demo Card", card_reward_pct=D("1.5"))
    assert t.method_for(t.Terms(accepts_card=True), t.Settings())[0] == "ach"
    assert t.method_for(t.Terms(accepts_card=False), card)[0] == "ach"
    assert t.method_for(t.Terms(accepts_card=True, card_surcharge_pct=D("1")), card)[0] == "ach"
    assert t.method_for(t.Terms(accepts_card=True, card_surcharge_pct=D("3")), card)[0] == "ach"
    assert t.method_for(t.Terms(accepts_card=True), card) == (
        "card",
        "Card through Demo Card: earns 1.5%",
    )
