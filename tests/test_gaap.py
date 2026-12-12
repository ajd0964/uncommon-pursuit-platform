"""US GAAP (decision 0081): the four financial statements from the one journal, and revenue
cut off in the period it is earned (nights by night, late fees on the day owed)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import text

from tests.test_receivables import kb  # noqa: F401  (the Kingsbrook fixture)
from upp.ledger.statements import CREDITS_LINE, RESTRICTED_LINE, build
from upp.receivables.service import (
    assess_late_fees,
    month_segments,
    post_nights_through,
    post_stay,
    receive_deposit,
    record_payment,
    run_rent,
    unposted_nights,
)

D = Decimal


def _st(eng, ids, start, end):
    with eng.connect() as c:
        return build(c, [ids["property"]], start, end)


def _names(section):
    return {x.name: x.amount for x in section.lines}


def test_the_four_statements_balance_tie_and_show_a_credit_as_a_liability(kb):  # noqa: F811
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    # Lease 1 pays January and $100 ahead; lease 2 pays nothing.
    record_payment(
        eng,
        ids["lease1"],
        amount=D("725.00"),
        method="ach",
        received_on=date(2027, 1, 3),
        bank_account_id=ids["operating"],
    )
    st = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    assert st.balances
    assert st.cash_flows_tie
    assert st.equity_changes[-1].amount == st.equity.total
    ca, cl = _names(st.current_assets), _names(st.current_liabilities)
    # Receivables are lease 2's $322.58 alone, not net of lease 1's credit (ASC 210-20-45-1).
    assert ca["Resident Receivables"] == D("322.58")
    assert cl[CREDITS_LINE] == D("100.00")
    assert ca["Cash"] == D("725.00")
    revenue = sum((x.amount for x in st.income["period"]["revenue"]), D(0))
    assert revenue == D("947.58")
    assert st.net_income() == revenue
    assert _names(st.equity)["Net income, year to date"] == revenue


def test_cash_held_in_trust_is_restricted_cash(kb):  # noqa: F811
    eng, ids = kb
    receive_deposit(
        eng,
        ids["lease1"],
        amount=D("625.00"),
        received_on=date(2027, 1, 2),
        bank_account_id=ids["security_deposits"],
    )
    st = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    assert _names(st.current_assets)[RESTRICTED_LINE] == D("625.00")
    assert _names(st.current_liabilities)["Security Deposits Held"] == D("625.00")
    assert st.balances and st.cash_flows_tie


def test_a_late_fee_is_earned_the_day_the_grace_runs_out(kb):  # noqa: F811
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    assert assess_late_fees(eng, ids["property"], date(2027, 1, 7)) == 1
    with eng.connect() as c:
        on = c.execute(
            text(
                "SELECT t.transaction_date::date FROM ledger.charge ch "
                "JOIN ledger.transaction t ON t.id = ch.transaction_id WHERE ch.code = 'late_fee'"
            )
        ).scalar_one()
    # Due January 1 with five days' grace: owed January 7, not January 1.
    assert on == date(2027, 1, 7)


def test_month_segments_cut_nights_at_month_end():
    assert month_segments(date(2027, 1, 30), date(2027, 2, 3)) == [
        (date(2027, 1, 30), date(2027, 2, 1)),
        (date(2027, 2, 1), date(2027, 2, 3)),
    ]
    assert month_segments(date(2027, 1, 5), date(2027, 1, 6)) == [
        (date(2027, 1, 5), date(2027, 1, 6))
    ]


def test_nights_post_in_the_month_they_are_stayed(kb):  # noqa: F811
    eng, ids = kb
    with eng.begin() as c:
        c.execute(
            text(
                "INSERT INTO agreement.charge_schedule (agreement_id, code, description, amount, "
                "frequency, due_day, ledger_account, effective) VALUES (:a, 'room', 'Room', "
                "150.00, 'nightly', 1, 'Rooms revenue', daterange('2027-01-30', '2027-02-03'))"
            ),
            {"a": ids["lease1"]},
        )
    with eng.connect() as c:
        assert [r["f"] for r in unposted_nights(c, ids["property"], date(2027, 2, 1))] == [
            date(2027, 1, 30)
        ]
    # The night audit on February 1 posts January's two nights into January.
    assert post_nights_through(eng, ids["property"], date(2027, 2, 1)) == 1
    with eng.connect() as c:
        assert not [
            r
            for r in unposted_nights(c, ids["property"], date(2027, 2, 1))
            if r["f"] < date(2027, 2, 1)
        ]
    # Check-out on February 3 posts the rest into February.
    assert post_stay(eng, ids["lease1"], date(2027, 2, 3)) == 1
    jan = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    feb = _st(eng, ids, date(2027, 2, 1), date(2027, 2, 28))
    rooms = lambda st: {x.name: x.amount for x in st.income["period"]["revenue"]}.get(  # noqa: E731
        "Rooms Revenue"
    )
    assert rooms(jan) == D("300.00")
    assert rooms(feb) == D("300.00")


# Assets and expenses in their periods (decision 0083) ----------------------------------------


def test_an_asset_depreciates_monthly_from_the_month_after_service(kb):  # noqa: F811
    from upp.capital import service as capital

    eng, ids = kb
    aid = capital.register(
        eng,
        ids["property"],
        name="Clubhouse roof",
        asset_class="building_improvement",
        cost=D("12000.00"),
        placed_in_service=date(2027, 1, 15),
        life_months=120,
    )
    with eng.connect() as c:
        assert [u["month"] for u in capital.unposted(c, ids["property"], date(2027, 3, 31))] == [
            date(2027, 2, 1)
        ]
    assert capital.depreciate(eng, ids["property"], date(2027, 3, 31)) == 2
    assert capital.depreciate(eng, ids["property"], date(2027, 3, 31)) == 0
    with eng.connect() as c:
        assert capital.carrying(c, aid).amount == D("11800.00")
    st = _st(eng, ids, date(2027, 3, 1), date(2027, 3, 31))
    nca = _names(st.noncurrent_assets)
    assert nca["Buildings And Improvements"] == D("12000.00")
    assert nca["Accumulated Depreciation"] == D("-200.00")
    assert _names(st.current_assets).get("Capital Improvements") is None
    opex = {x.name: x.amount for x in st.income["period"]["operating_expense"]}
    assert opex["Depreciation Expense"] == D("100.00")
    assert st.balances and st.cash_flows_tie


def test_land_is_never_depreciated(kb):  # noqa: F811
    import pytest

    from upp.capital import service as capital

    eng, ids = kb
    with pytest.raises(capital.Refused, match="Land is not depreciated"):
        capital.register(
            eng,
            ids["property"],
            name="North parcel",
            asset_class="land",
            cost=D("50000.00"),
            placed_in_service=date(2027, 1, 1),
            life_months=360,
        )
    capital.register(
        eng,
        ids["property"],
        name="North parcel",
        asset_class="land",
        cost=D("50000.00"),
        placed_in_service=date(2027, 1, 1),
        moved_from=None,
    )
    assert capital.depreciate(eng, ids["property"], date(2027, 12, 31)) == 0


def test_impairment_then_disposal_at_a_gain(kb):  # noqa: F811
    from upp.capital import service as capital

    eng, ids = kb
    aid = capital.register(
        eng,
        ids["property"],
        name="Grounds mower",
        asset_class="equipment",
        cost=D("6000.00"),
        placed_in_service=date(2027, 1, 10),
        life_months=60,
    )
    capital.depreciate(eng, ids["property"], date(2027, 2, 28))  # February: 100.00
    capital.impair(
        eng, aid, fair_value=D("3540.00"), on=date(2027, 3, 1), why="Engine failure; dealer quote"
    )
    with eng.connect() as c:
        assert capital.carrying(c, aid).amount == D("3540.00")
    capital.depreciate(eng, ids["property"], date(2027, 3, 31))
    with eng.connect() as c:
        # The rest over the 59 months left: 3540 / 59 = 60.00.
        assert capital.carrying(c, aid).amount == D("3480.00")
    gain = capital.dispose(
        eng, aid, on=date(2027, 4, 5), proceeds=D("3600.00"), bank_account="Operating Bank"
    )
    assert gain == D("120.00")
    st = _st(eng, ids, date(2027, 4, 1), date(2027, 4, 30))
    assert st.balances and st.cash_flows_tie
    assert {x.name: x.amount for x in st.income["period"]["other_income"]}[
        "Gain Or Loss On Disposal Of Assets"
    ] == D("120.00")
    assert _names(st.noncurrent_assets).get("Accumulated Depreciation") is None
