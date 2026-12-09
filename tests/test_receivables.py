"""Receivables (migration 0011, decision 0007): the Kingsbrook rent run, late fees,
payments and security deposits, end to end on the one journal."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from python_accounting.database.session import get_session
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_inventory import build_community
from upp.agreement import (
    Charge,
    activate,
    attach_document,
    create_lot_lease,
    record_move_out,
    send_for_signature,
    sign,
)
from upp.governance import file_document
from upp.identity.service import create_person, grant_role
from upp.ledger import ledger_engine, verify_chain
from upp.ledger.books import open_books
from upp.receivables.service import (
    Deduction,
    DepositRefused,
    agreement_balance,
    assess_late_fees,
    deposit_held,
    prorate,
    receive_deposit,
    record_payment,
    run_rent,
    settle_deposit,
)

D = Decimal
PDF = b"%PDF lease"


@pytest.fixture
def kb(ledger_url):
    """Kingsbrook with books, an operating and a trust account, and two signed lot leases."""
    url = ledger_url.render_as_string(hide_password=False)
    plain = create_engine(url)
    ids: dict = {}
    with Session(plain) as s:
        c = build_community(s)
        prop = c["property"]
        ids["property"] = prop
        ids["avery"] = create_person(s, "Avery", "Stone", registered_at=prop)
        ids["sam"] = create_person(s, "Sam", "Lee", registered_at=prop)
        for p in (ids["avery"], ids["sam"]):
            grant_role(s, p, "resident", prop, start=datetime(2026, 1, 1, tzinfo=UTC))
        leases = []
        for ref, lot, who, start in (
            ("KE-A-001", c["lot1"], ids["avery"], date(2027, 1, 1)),
            ("KE-A-002", c["lot2"], ids["sam"], date(2027, 1, 16)),
        ):
            lease = create_lot_lease(
                s,
                property_id=prop,
                issuing_entity_id=prop,
                reference=ref,
                lot_id=lot,
                lessees=[who],
                starts_on=start,
                ends_on=date(2028, 1, 1),
                charges=[Charge("lot_rent", "Lot rent", D("625.00"), "Lot rent")],
            )
            doc = file_document(
                s,
                prop,
                title=ref,
                media_type="application/pdf",
                content=PDF,
                retention_class="lease_agreement",
            )
            attach_document(s, lease, doc)
            send_for_signature(s, lease)
            import hashlib

            sign(s, lease, who, document_sha256=hashlib.sha256(PDF).digest(), method="wet_ink")
            activate(s, lease)
            s.execute(
                text(
                    "INSERT INTO agreement.late_fee_policy (agreement_id, grace_days, amount, "
                    "effective) VALUES (:a, 5, 50.00, daterange('2027-01-01', NULL))"
                ),
                {"a": lease},
            )
            leases.append(lease)
        ids["lease1"], ids["lease2"] = leases
        s.commit()
    plain.dispose()

    eng = ledger_engine(url)
    ls = get_session(eng)
    books = open_books(ls, prop, "Kingsbrook Estates")
    ls.commit()
    with eng.begin() as c:
        for name, purpose, trust in (
            ("Operating bank", "operating", False),
            ("Trust bank", "security_deposits", True),
        ):
            ids[purpose] = c.execute(
                text(
                    "INSERT INTO ledger.bank_account (entity_id, ledger_account_id, name, "
                    "institution, account_last4, is_trust, purpose, opened_on) VALUES "
                    "(:e, :l, :n, 'Community Bank', '1234', :t, :p, '2026-01-01') RETURNING id"
                ),
                {"e": prop, "l": books[name].id, "n": name, "t": trust, "p": purpose},
            ).scalar_one()
    ls.close()
    yield eng, ids
    eng.dispose()


def q(eng, sql, **p):
    with eng.connect() as c:
        return c.execute(text(sql), p).all()


def test_proration_is_by_days_of_the_month():
    assert prorate(D("625.00"), 31, 31) == D("625.00")
    assert prorate(D("625.00"), 16, 31) == D("322.58")


def test_the_rent_run_bills_each_lease_once_and_prorates_a_mid_month_start(kb):
    eng, ids = kb
    assert run_rent(eng, ids["property"], date(2027, 1, 1)).posted == 2
    again = run_rent(eng, ids["property"], date(2027, 1, 1))
    assert (again.posted, again.already_billed) == (0, 2)
    rows = dict(q(eng, "SELECT agreement_id, amount FROM ledger.charge"))
    assert rows[ids["lease1"]] == D("625.00")
    assert rows[ids["lease2"]] == D("322.58")  # 16 of 31 days
    assert agreement_balance(eng, ids["lease1"]) == D("625.00")
    with eng.connect() as c:
        assert verify_chain(c) == []


def test_a_partial_payment_then_a_late_fee_then_the_rest(kb):
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    record_payment(
        eng,
        ids["lease1"],
        amount=D("400.00"),
        method="ach",
        received_on=date(2027, 1, 3),
        bank_account_id=ids["operating"],
    )
    assert agreement_balance(eng, ids["lease1"]) == D("225.00")
    # Grace runs through January 6; on January 7 the fee is due, once.
    assert assess_late_fees(eng, ids["property"], date(2027, 1, 6)) == 0
    # Lease 2 began January 16, so its first rent is not due until then.
    assert assess_late_fees(eng, ids["property"], date(2027, 1, 7)) == 1
    assert assess_late_fees(eng, ids["property"], date(2027, 1, 8)) == 0
    assert agreement_balance(eng, ids["lease1"]) == D("275.00")
    record_payment(
        eng,
        ids["lease1"],
        amount=D("300.00"),
        method="cashiers_check",
        received_on=date(2027, 1, 9),
        bank_account_id=ids["operating"],
    )
    assert agreement_balance(eng, ids["lease1"]) == D("-25.00")  # a credit on account
    open_ = q(
        eng,
        "SELECT code, open_amount FROM ledger.open_charge WHERE agreement_id = :a",
        a=ids["lease1"],
    )
    assert all(o.open_amount == 0 for o in open_)


def test_a_card_number_is_never_stored(kb):
    eng, ids = kb
    run_rent(eng, ids["property"], date(2027, 1, 1))
    with pytest.raises(DBAPIError, match="payment_no_card_number"):
        record_payment(
            eng,
            ids["lease1"],
            amount=D("10.00"),
            method="card",
            received_on=date(2027, 1, 3),
            bank_account_id=ids["operating"],
            reference="4111111111111111",
        )
    # Nothing of the failed payment reached the journal.
    assert agreement_balance(eng, ids["lease1"]) == D("625.00")


def test_the_michigan_deposit_cap_and_trust_account_are_enforced(kb):
    eng, ids = kb
    with pytest.raises(DepositRefused, match="1.5 months"):
        receive_deposit(
            eng,
            ids["lease1"],
            amount=D("937.51"),
            received_on=date(2027, 1, 1),
            bank_account_id=ids["security_deposits"],
        )
    with pytest.raises(DepositRefused, match="trust"):
        receive_deposit(
            eng,
            ids["lease1"],
            amount=D("625.00"),
            received_on=date(2027, 1, 1),
            bank_account_id=ids["operating"],
        )
    receive_deposit(
        eng,
        ids["lease1"],
        amount=D("937.50"),
        received_on=date(2027, 1, 1),
        bank_account_id=ids["security_deposits"],
    )
    assert deposit_held(eng, ids["lease1"]) == D("937.50")


def test_deposit_settlement_applies_unpaid_rent_recognises_damage_and_refunds(kb):
    eng, ids = kb
    receive_deposit(
        eng,
        ids["lease1"],
        amount=D("625.00"),
        received_on=date(2027, 1, 1),
        bank_account_id=ids["security_deposits"],
    )
    run_rent(eng, ids["property"], date(2027, 1, 1))
    record_payment(
        eng,
        ids["lease1"],
        amount=D("525.00"),
        method="ach",
        received_on=date(2027, 1, 2),
        bank_account_id=ids["operating"],
    )
    rent_charge = q(eng, "SELECT id FROM ledger.charge WHERE agreement_id = :a", a=ids["lease1"])[
        0
    ][0]
    photo = uuid.uuid4()
    with Session(eng) as s:
        record_move_out(s, ids["lease1"], on=date(2027, 2, 1), departure_type="voluntary")
        photo = file_document(
            s,
            ids["property"],
            title="Skirting photo",
            media_type="image/jpeg",
            content=b"jpg",
            retention_class="security_deposit",
        )
        s.commit()
    with pytest.raises(DBAPIError, match="deduction_damage_photographed"):
        settle_deposit(
            eng,
            q(eng, "SELECT id FROM ledger.deposit")[0][0],
            occupancy_ended_on=date(2027, 2, 1),
            settled_on=date(2027, 2, 10),
            deductions=[Deduction("damage", "Broken skirting panel, east side", D("80.00"))],
        )
    result = settle_deposit(
        eng,
        q(eng, "SELECT id FROM ledger.deposit")[0][0],
        occupancy_ended_on=date(2027, 2, 1),
        settled_on=date(2027, 2, 10),
        deductions=[
            Deduction(
                "unpaid_rent", "January lot rent left unpaid", D("100.00"), charge_id=rent_charge
            ),
            Deduction(
                "damage",
                "Broken skirting panel, east side",
                D("80.00"),
                evidence=(photo,),
                resident_told_on=date(2027, 2, 1),
            ),
        ],
    )
    assert result.refund == D("445.00")
    # Canon 21 days is earlier than Michigan's 30-day notice; Michigan's 45 days to return.
    assert result.statement_due == date(2027, 2, 22)
    assert result.return_due == date(2027, 3, 18)
    assert agreement_balance(eng, ids["lease1"]) == D("0.00")
    assert deposit_held(eng, ids["lease1"]) == D("0.00")
    with eng.connect() as c:
        assert verify_chain(c) == []
        totals = (
            c.execute(text("SELECT sum(signed_amount) FROM ledger.journal_line GROUP BY entity_id"))
            .scalars()
            .all()
        )
        assert totals == [0]


def test_the_michigan_rules_carry_their_sources(kb):
    eng, _ = kb
    rows = q(
        eng,
        "SELECT topic, source_citation, confidence, counsel_review "
        "FROM governance.jurisdiction_rule WHERE jurisdiction = 'US-MI' AND topic LIKE 'deposit.%' "
        "ORDER BY topic",
    )
    assert [r.topic for r in rows] == [
        "deposit.forwarding_address_days",
        "deposit.holding",
        "deposit.itemized_notice_days",
        "deposit.max_months_rent",
        "deposit.return_or_sue_days",
        "deposit.scope",
    ]
    assert all(r.source_citation.startswith(("MCL", "Security Deposit Act")) for r in rows)
    assert {r.counsel_review for r in rows} == {"pending"}
