"""Collectibility, write-offs, credit losses and deposits due (decision 0084; GAAP PR 3)."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

import pytest
from sqlalchemy import text

from tests.test_receivables import kb  # noqa: F401  (the Kingsbrook fixture)
from upp.close import agents
from upp.ledger import unit_of_work
from upp.ledger.statements import build
from upp.receivables import collectibility as col
from upp.receivables.service import _post_charge, receive_deposit, record_payment, run_rent

D = Decimal


def _st(eng, ids, start, end):
    with eng.connect() as c:
        return build(c, [ids["property"]], start, end)


def _revenue(st, period="year"):
    return sum((x.amount for x in st.income[period]["revenue"]), D(0))


def _ca(st):
    return {x.name: x.amount for x in st.current_assets.lines}


def _pay(eng, ids, lease, amount, on):
    record_payment(
        eng,
        ids[lease],
        amount=D(amount),
        method="ach",
        received_on=on,
        bank_account_id=ids["operating"],
    )


def test_lease_income_waits_for_cash_while_collection_is_not_probable(kb):  # noqa: F811
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    # Lease 2 owes January's $322.58. Assessed not probable: the income is held back.
    moved = col.assess(
        eng,
        ids["lease2"],
        probable=False,
        on=date(2027, 1, 20),
        why="Three returned payments and no reply",
        by_party=None,
    )
    assert moved == D("-322.58")
    st = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    assert _revenue(st) == D("625.00")  # lease 1 only
    ca = _ca(st)
    assert ca["Resident Receivables"] == D("947.58")
    assert ca["Allowance For Uncollectible Lease Income"] == D("-322.58")
    assert st.balances and st.cash_flows_tie

    # February's charge is held back as it posts; $500 arrives and is income as it is applied.
    run_rent(eng, ids["property"], date(2027, 2, 1))
    _pay(eng, ids, "lease2", "500.00", date(2027, 2, 5))
    with eng.connect() as c:
        assert col.reserved_on(c, ids["lease2"]) == D("447.58")
    feb = _st(eng, ids, date(2027, 2, 1), date(2027, 2, 28))
    lease2_income = _revenue(feb) - D("625.00") * 2  # lease 1's two months
    assert lease2_income == D("500.00")

    # Probable again: what was held back is recognized at once (ASC 842-30-25-13).
    assert col.assess(
        eng,
        ids["lease2"],
        probable=True,
        on=date(2027, 2, 20),
        why="Paid in full plan agreed and first payment made",
        by_party=None,
    ) == D("447.58")
    feb = _st(eng, ids, date(2027, 2, 1), date(2027, 2, 28))
    assert _revenue(feb) == D("625.00") * 2 + D("322.58") + D("625.00")
    assert "Allowance For Uncollectible Lease Income" not in _ca(feb)
    with pytest.raises(col.Refused):
        col.assess(
            eng, ids["lease2"], probable=True, on=date(2027, 2, 21), why="again", by_party=None
        )


def test_a_write_off_takes_lease_income_back_never_a_bad_debt_expense(kb):  # noqa: F811
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    # A live, collectible lease is not written off: that would be a concession.
    with pytest.raises(col.Refused, match="concession"):
        col.write_off(eng, ids["lease1"], on=date(2027, 1, 20), why="Moved away", by_party=None)
    col.assess(
        eng, ids["lease2"], probable=False, on=date(2027, 1, 20), why="Skipped", by_party=None
    )
    assert col.write_off(
        eng, ids["lease2"], on=date(2027, 1, 25), why="Left without notice", by_party=None
    ) == D("322.58")
    st = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    ca = _ca(st)
    assert ca["Resident Receivables"] == D("625.00")
    assert "Allowance For Uncollectible Lease Income" not in ca
    assert _revenue(st) == D("625.00")
    expenses = {x.name for x in st.income["year"]["operating_expense"]}
    assert "Credit Loss Expense" not in expenses
    with eng.connect() as c:
        rows = c.execute(
            text("SELECT lease_income, amount FROM ledger.write_off ORDER BY at")
        ).all()
        assert rows == [(True, D("322.58"))]
        assert (
            c.execute(
                text("SELECT sum(open_amount) FROM ledger.open_charge WHERE agreement_id = :a"),
                {"a": ids["lease2"]},
            ).scalar_one()
            == 0
        )
    assert st.balances and st.cash_flows_tie


def _amenity_charge(eng, ids, amount, due):
    with unit_of_work(eng) as s:
        a = dict(
            s.connection()
            .execute(text("SELECT * FROM agreement.agreement WHERE id = :a"), {"a": ids["lease1"]})
            .mappings()
            .one()
        )
        party = (
            s.connection()
            .execute(
                text(
                    "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a LIMIT 1"
                ),
                {"a": ids["lease1"]},
            )
            .scalar_one()
        )
        return _post_charge(
            s,
            agreement=a,
            party=party,
            code="amenity:CLUB",
            description="Clubhouse booking",
            amount=D(amount),
            account_name="Damage recoveries",
            due_on=due,
            period=None,
            schedule_id=None,
            space_id=None,
        )


def test_other_receivables_carry_an_allowance_for_credit_losses(kb):  # noqa: F811
    eng, ids = kb
    first = _amenity_charge(eng, ids, "200.00", date(2027, 1, 5))
    _amenity_charge(eng, ids, "300.00", date(2027, 1, 10))
    with eng.connect() as c:
        kinds = c.execute(
            text("SELECT lease_income FROM ledger.charge_kind WHERE charge_id = :c"), {"c": first}
        ).scalar_one()
    assert kinds is False
    # A non-lease charge is written off against the allowance (ASC 326-20-35-8).
    col.write_off(
        eng,
        ids["lease1"],
        on=date(2027, 1, 20),
        why="Disputed and abandoned",
        by_party=None,
        charge_ids=[first],
    )
    with eng.connect() as c:
        est = col.estimate(c, ids["property"], date(2027, 1, 31))
    assert est["open"] == D("300.00")
    assert est["billed_12m"] == D("500.00")
    assert est["written_off_12m"] == D("200.00")
    assert est["loss_rate"] == D("0.4000")
    assert est["suggested"] == D("120.00")
    assert est["allowance"] == D("-200.00")  # the write-off ran ahead of the allowance
    with unit_of_work(eng) as s:
        col.record_allowance(
            s,
            ids["property"],
            as_of=date(2027, 1, 31),
            allowance=D("120.00"),
            basis="Twelve-month loss rate of 40% on $300 open; no adjustment",
            by_party=None,
            when=datetime.combine(date(2027, 1, 31), time(23)),
            subledger="receivables",
        )
    st = _st(eng, ids, date(2027, 1, 1), date(2027, 1, 31))
    assert _ca(st)["Allowance For Credit Losses"] == D("-120.00")
    expenses = {x.name: x.amount for x in st.income["period"]["operating_expense"]}
    assert expenses["Credit Loss Expense"] == D("320.00")
    assert st.balances and st.cash_flows_tie
    with eng.connect() as c:
        paper = agents.credit_losses(
            c, agents.Scope(ids["property"], date(2027, 1, 1), date(2027, 1, 31))
        )
    assert paper.ties, paper.summary


def test_the_close_flags_a_lease_far_behind_still_assessed_probable(kb):  # noqa: F811
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    scope = agents.Scope(ids["property"], date(2027, 4, 1), date(2027, 4, 30))
    with eng.connect() as c:
        paper = agents.credit_losses(c, scope)
    assert not paper.ties
    assert {e["ref"] for e in paper.exceptions} == {"KE-A-001", "KE-A-002"}
    col.assess(
        eng, ids["lease1"], probable=False, on=date(2027, 4, 30), why="No pay", by_party=None
    )
    with eng.connect() as c:
        paper = agents.credit_losses(c, scope)
    assert {e["ref"] for e in paper.exceptions} == {"KE-A-002"}
    assert paper.figures["leases_on_cash_basis"] == [{"lease": "KE-A-001", "reserved": "625.00"}]


def test_a_deposit_due_is_flagged_until_it_is_received(kb):  # noqa: F811
    eng, ids = kb
    with eng.begin() as c:
        c.execute(
            text(
                "INSERT INTO agreement.charge_schedule (agreement_id, code, description, amount, "
                "frequency, ledger_account, effective) VALUES (:a, 'security_deposit', "
                "'Security deposit', 625.00, 'one_time', 'Security deposits held', "
                "daterange('2027-01-01', NULL))"
            ),
            {"a": ids["lease1"]},
        )
    scope = agents.Scope(ids["property"], date(2027, 1, 1), date(2027, 1, 31))
    with eng.connect() as c:
        paper = agents.deposits(c, scope)
    assert [e["kind"] for e in paper.exceptions] == ["deposit_due"]
    receive_deposit(
        eng,
        ids["lease1"],
        amount=D("625.00"),
        received_on=date(2027, 1, 2),
        bank_account_id=ids["security_deposits"],
    )
    with eng.connect() as c:
        paper = agents.deposits(c, scope)
    assert paper.ties, paper.summary
