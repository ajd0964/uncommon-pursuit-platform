"""Bank reconciliation (migration 0013) and the Rent Manager parallel run (migration 0014),
on the Kingsbrook books from the receivables tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.test_receivables import kb as kb  # noqa: F401  (the Kingsbrook books fixture)
from upp.banking import (
    StatementRefused,
    auto_match,
    complete_reconciliation,
    import_statement,
    parse_csv,
    parse_ofx,
    reconcile,
    record_bank_charge,
)
from upp.ledger import verify_chain
from upp.parallel import (
    compare,
    cutover_ready,
    file_run,
    map_gl_account,
    map_tenant,
    read_csv_figures,
)
from upp.receivables.service import record_payment, run_rent

D = Decimal

OFX = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102

<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>072000000<ACCTID>000099991234<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20270101<DTEND>20270201000000
<STMTTRN><TRNTYPE>DEP<DTPOSTED>20270104<TRNAMT>625.00<FITID>B-0001<NAME>DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20270121<TRNAMT>322.58<FITID>B-0002<NAME>ACH CREDIT
<MEMO>SAM LEE</STMTTRN>
<STMTTRN><TRNTYPE>FEE<DTPOSTED>20270131<TRNAMT>-15.00<FITID>B-0003<NAME>SERVICE FEE
</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>932.58<DTASOF>20270131</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


def _january(eng, ids):
    run_rent(eng, ids["property"], date(2027, 1, 1))
    pay = {"method": "ach", "bank_account_id": ids["operating"]}
    record_payment(eng, ids["lease1"], amount=D("400.00"), received_on=date(2027, 1, 3), **pay)
    record_payment(eng, ids["lease1"], amount=D("225.00"), received_on=date(2027, 1, 3), **pay)
    record_payment(eng, ids["lease2"], amount=D("322.58"), received_on=date(2027, 1, 20), **pay)


def _import(eng, ids, content=OFX):
    with Session(eng) as s:
        st = import_statement(
            s, ids["operating"], parse_ofx(content), file_content=content, file_name="jan.ofx"
        )
        s.commit()
    return st


def test_ofx_parses_period_balances_and_lines():
    st = parse_ofx(OFX)
    assert (st.period_start, st.period_end) == (date(2027, 1, 1), date(2027, 1, 31))
    assert (st.opening_balance, st.closing_balance) == (D("0.00"), D("932.58"))
    assert [ln.amount for ln in st.lines] == [D("625.00"), D("322.58"), D("-15.00")]
    assert st.lines[1].description == "ACH CREDIT SAM LEE"
    assert st.account_id.endswith("1234")


def test_a_statement_reconciles_to_the_cent_only_when_everything_is_matched(kb):  # noqa: F811
    eng, ids = kb
    _january(eng, ids)
    st = _import(eng, ids)
    # One batch deposit (400 + 225 on the 3rd) and one exact ACH; the fee is not in the books.
    assert auto_match(eng, st) == 2
    rec = reconcile(eng, st)
    assert (rec.book_balance, rec.statement_balance) == (D("947.58"), D("932.58"))
    assert (rec.unmatched_bank_lines, rec.difference) == (1, D("15.00"))
    with pytest.raises(IntegrityError, match="reconciliation_complete_only_when_tied"):
        complete_reconciliation(eng, st, by="gm@kingsbrook")
    fee = _line(eng, "B-0003")
    record_bank_charge(eng, fee)
    done = complete_reconciliation(eng, st, by="gm@kingsbrook")
    assert done.tied and done.book_balance == D("932.58")
    rules = dict(
        _q(
            eng,
            "SELECT l.bank_reference, min(m.rule) FROM ledger.bank_match m "
            "JOIN ledger.bank_line l ON l.id = m.bank_line_id GROUP BY 1",
        )
    )
    assert rules == {"B-0001": "same_day_batch", "B-0002": "exact", "B-0003": "manual"}
    with pytest.raises(DBAPIError, match="completed reconciliation is the record"):
        reconcile(eng, st)
    with pytest.raises(DBAPIError, match="lines and matches are fixed"), eng.begin() as c:
        c.execute(text("DELETE FROM ledger.bank_match WHERE bank_line_id = :l"), {"l": fee})
    with eng.connect() as c:
        assert verify_chain(c) == []


def test_a_receipt_not_yet_at_the_bank_is_a_deposit_in_transit(kb):  # noqa: F811
    eng, ids = kb
    _january(eng, ids)
    record_payment(
        eng,
        ids["lease2"],
        amount=D("50.00"),
        method="cashiers_check",
        received_on=date(2027, 1, 31),
        bank_account_id=ids["operating"],
    )
    st = _import(eng, ids)
    auto_match(eng, st)
    record_bank_charge(eng, _line(eng, "B-0003"))
    rec = complete_reconciliation(eng, st, by="gm@kingsbrook")
    assert (rec.deposits_in_transit, rec.difference) == (D("50.00"), D("0.00"))


def test_a_file_for_another_account_or_out_of_balance_is_refused_and_lines_import_once(kb):  # noqa: F811
    eng, ids = kb
    with pytest.raises(StatementRefused, match="ending 5555"):
        _import(eng, ids, OFX.replace(b"000099991234", b"000099995555"))
    csv_file = b"Date,Description,Amount\n01/04/2027,DEPOSIT,625.00\n01/04/2027,DEPOSIT,625.00\n"
    common = {
        "period_start": date(2027, 1, 1),
        "period_end": date(2027, 1, 31),
        "opening_balance": D("0"),
        "date_column": "Date",
        "description_column": "Description",
        "amount_column": "Amount",
    }
    two_same = parse_csv(csv_file, closing_balance=D("1250.00"), **common)
    # Identical lines on one day stay two lines with different references.
    assert len({ln.bank_reference for ln in two_same.lines}) == 2
    with pytest.raises(StatementRefused, match="is not closing"), Session(eng) as s:
        import_statement(
            s,
            ids["operating"],
            parse_csv(csv_file, closing_balance=D("1000.00"), **common),
            file_content=csv_file,
            file_name="jan.csv",
        )
    _import(eng, ids)
    with pytest.raises(IntegrityError, match="bank_statement_no_overlap"):
        _import(eng, ids)


def _q(eng, sql, **p):
    with eng.connect() as c:
        return c.execute(text(sql), p).all()


def _line(eng, ref):
    return _q(eng, "SELECT id FROM ledger.bank_line WHERE bank_reference = :r", r=ref)[0][0]


# The parallel run ---------------------------------------------------------------------------

TENANTS = b"""Tenant ID,Name,Balance
T-1,Avery Stone,0.00
T-2,Sam Lee,0.00
"""
TRIAL = b"""Account,Description,Debit,Credit
1000,Operating Bank,947.58,
4000,Lot Rent,,947.58
"""


FEB_TRIAL_SHORT = b"""Account,Description,Debit,Credit
1000,Operating Bank,947.58,
4000,Lot Rent,,2197.58
"""
FEB_TRIAL = FEB_TRIAL_SHORT + b"1100,Resident Receivables,1250.00,\n"


def _map(eng, ids):
    with Session(eng) as s:
        map_tenant(s, ids["property"], "T-1", ids["lease1"])
        map_tenant(s, ids["property"], "T-2", ids["lease2"])
        map_gl_account(s, ids["property"], "1000", "Operating bank")
        map_gl_account(s, ids["property"], "4000", "Lot rent")
        s.commit()


def _run(eng, ids, as_of, tenants=TENANTS, trial=TRIAL):
    figures = read_csv_figures(
        tenants,
        kind="tenant_balance",
        key_column="Tenant ID",
        amount_column="Balance",
        label_column="Name",
    ) + read_csv_figures(
        trial,
        kind="gl_balance",
        key_column="Account",
        debit_column="Debit",
        credit_column="Credit",
        label_column="Description",
    )
    with Session(eng) as s:
        run = file_run(
            s,
            ids["property"],
            as_of,
            export_content=tenants + trial,
            export_name=f"rm-{as_of}.csv",
            figures=figures,
        )
        s.commit()
    return compare(eng, run)


def test_two_consecutive_month_ends_that_tie_make_cutover_ready(kb):  # noqa: F811
    eng, ids = kb
    _map(eng, ids)
    _january(eng, ids)
    jan = _run(eng, ids, date(2027, 1, 31))
    assert (jan.tied, jan.lines, jan.net_difference) == (True, 4, D("0.00"))
    assert cutover_ready(eng, ids["property"]) is False  # one month is not two
    run_rent(eng, ids["property"], date(2027, 2, 1))
    feb_tenants = b"Tenant ID,Name,Balance\nT-1,Avery Stone,625.00\nT-2,Sam Lee,625.00\n"
    # A trial balance that leaves out the receivable the platform carries does not tie.
    short = _run(eng, ids, date(2027, 2, 28), feb_tenants, FEB_TRIAL_SHORT)
    assert [(e["external_key"], e["difference"]) for e in short.exceptions] == [
        ("platform:Resident Receivables", D("1250.00"))
    ]
    assert cutover_ready(eng, ids["property"]) is False
    with Session(eng) as s:
        map_gl_account(s, ids["property"], "1100", "Resident receivables")
        s.commit()
    feb = _run(eng, ids, date(2027, 2, 28), feb_tenants, FEB_TRIAL)
    assert (feb.tied, feb.lines) == (True, 5)
    assert cutover_ready(eng, ids["property"]) is True


def test_a_difference_or_an_unmapped_tenant_stops_cutover(kb):  # noqa: F811
    eng, ids = kb
    _map(eng, ids)
    _january(eng, ids)
    _run(eng, ids, date(2027, 1, 31))
    run_rent(eng, ids["property"], date(2027, 2, 1))
    tenants = b"Tenant ID,Name,Balance\nT-1,Avery Stone,600.00\nT-9,Unknown,10.00\n"
    with Session(eng) as s:
        map_gl_account(s, ids["property"], "1100", "Resident receivables")
        s.commit()
    trial = FEB_TRIAL
    feb = _run(eng, ids, date(2027, 2, 28), tenants, trial)
    assert feb.tied is False
    found = {(e["external_key"], e["finding"], e["difference"]) for e in feb.exceptions}
    assert found == {
        ("T-1", "differs", D("25.00")),
        ("T-9", "unmapped", D("-10.00")),
        ("platform:KE-A-002", "only_in_platform", D("625.00")),
    }
    assert cutover_ready(eng, ids["property"]) is False
    # The month is run again after the correction; every run is kept and the latest counts.
    again = _run(
        eng, ids, date(2027, 2, 28), b"Tenant ID,Name,Balance\nT-1,A,625.00\nT-2,S,625.00\n", trial
    )
    assert again.tied is True
    assert cutover_ready(eng, ids["property"]) is True
    assert _q(eng, "SELECT count(*) FROM parallel.run WHERE as_of = '2027-02-28'")[0][0] == 2
    with pytest.raises(DBAPIError, match="compared parallel run is the record"), eng.begin() as c:
        c.execute(
            text("UPDATE parallel.result SET difference = 0 WHERE run_id = :r"), {"r": feb.run_id}
        )
