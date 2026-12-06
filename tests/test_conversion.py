"""Converting a property from a Rent Manager pull, and tying out the month end (decision 0010).

The pull here is synthetic, in the shapes the Rent Manager API returns. No real data."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import create_engine, text

from upp.conversion import convert, load_pull, tie_out
from upp.ledger import ledger_engine, verify_chain

AS_OF = date(2026, 11, 30)


def _write(folder, name, data):
    (folder / name).write_text(json.dumps(data))


@pytest.fixture
def pull_dir(tmp_path):
    t = "2026-11-30"
    _write(tmp_path, "properties.json", [{"Name": "Sample Estates"}])
    _write(tmp_path, "unittypes.json", [{"UnitTypeID": 7, "Name": "Double Wide"}])
    _write(
        tmp_path,
        "units_all.json",
        [{"UnitID": u, "Name": f"L{u:03d}", "UnitTypeID": 7} for u in (1, 2, 3)],
    )
    _write(
        tmp_path,
        "tenants_kb_current_leases.json",
        [
            {"TenantID": 10, "Leases": [{"UnitID": 1, "MoveInDate": "2020-05-01T00:00:00"}]},
            {"TenantID": 11, "Leases": [{"UnitID": 2, "MoveInDate": "2024-02-15T00:00:00"}]},
        ],
    )
    _write(
        tmp_path,
        "chargetypes.json",
        [
            {"ChargeTypeID": 2, "Name": "RC-L", "GLAccountID": 400},
            {"ChargeTypeID": 73, "Name": "TRASH", "GLAccountID": 430},
            {"ChargeTypeID": 188, "Name": "LR-CON", "GLAccountID": 1810},
        ],
    )
    _write(
        tmp_path,
        "glaccounts_all.json",
        [
            {"GLAccountID": 400, "Reference": "400.01", "Name": "Rental Income"},
            {"GLAccountID": 430, "Reference": "450.50", "Name": "Waste/Trash Removal"},
            {"GLAccountID": 1810, "Reference": "410.08", "Name": "Lot Rent Concession"},
        ],
    )
    rent_roll = [
        {"CustomerID": 10, "CustomerDisplayID": 501, "ct2": 600.0, "ct73": 11.0, "ct188": -10.0},
        {"CustomerID": 11, "CustomerDisplayID": 502, "ct2": 625.0, "ct73": 11.0, "ct188": 0},
    ]
    _write(tmp_path, f"report67_RentRoll_{t}.json", {"Grid1": rent_roll})
    aged = [
        {"AccountsAccountID": 10, "CustomersCustomerDisplayID": 501, "TotalLeft": 600.0},
        {"AccountsAccountID": 10, "CustomersCustomerDisplayID": 501, "TotalLeft": 50.0},
        {"AccountsAccountID": 11, "CustomersCustomerDisplayID": 502, "TotalLeft": -25.0},
        {"AccountsAccountID": 9, "CustomersCustomerDisplayID": 400, "TotalLeft": 300.0},
    ]
    _write(tmp_path, f"report78_AgedReceivables_{t}.json", {"Grid1": aged})
    deposits = [
        {"AccountsAccountID": 10, "CustomersCustomerDisplayID": 501, "Held": 600.0},
        {"AccountsAccountID": 11, "CustomersCustomerDisplayID": 502, "Held": 500.0},
        {"AccountsAccountID": 11, "CustomersCustomerDisplayID": 502, "Held": 100.0},
    ]
    _write(tmp_path, f"report83_securitydeposit_{t}.json", {"Grid1": deposits})

    def tb(name, kind, dr=0.0, cr=0.0):
        return {"GLAccountName": name, "GLAccountTypeName": kind, "Debit": dr, "Credit": cr}

    # Receivable 940.00 against residents' 925.00, deposits 1,210.00 against 1,200.00.
    trial = [
        tb("100.03 Operating Bank", "Bank", dr=5000.0),
        tb("110 Accounts Receivable", "Accounts Receivable", dr=940.0),
        tb("240 Tenant Deposits", "Other Current Liability", cr=1210.0),
        tb("301 Retained Earnings", "Equity", cr=3480.0),
        tb("400.01 Rental Income", "Income", cr=1225.0),
        tb("450.50 Waste/Trash Removal", "Income", cr=25.0),
    ]
    _write(tmp_path, f"trialbalance_163_{t}.json", {"Grid1": trial})
    return tmp_path


def test_the_pull_is_read_without_names_and_concessions_are_set_aside(pull_dir):
    pull = load_pull(pull_dir, AS_OF)
    assert pull.balances == {10: D("650.00"), 11: D("-25.00"), 9: D("300.00")}
    assert pull.deposits == {10: D("600.00"), 11: D("600.00")}
    assert [c[:3] for c in pull.leases[0].charges] == [
        ("RC-L", "Rental Income", D("600.00")),
        ("TRASH", "Waste/Trash Removal", D("11.00")),
    ]
    assert pull.skipped_charges == [(10, "LR-CON", D("-10.00"))]
    assert sum(g["amount"] for g in pull.gl) == 0


def test_conversion_ties_out_and_names_what_the_source_leaves_unexplained(pull_dir, ledger_url):
    url = ledger_url.render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    pull = load_pull(pull_dir, AS_OF)
    conv = convert(plain, ledger, pull)
    assert (conv.spaces, conv.current_leases, conv.former_residents) == (3, 2, 1)
    assert [(k["item"].split()[0], k["amount"]) for k in conv.known_differences] == [
        ("Receivables", D("15.00")),
        ("Deposits", D("10.00")),
    ]
    with ledger.connect() as c:
        rent = c.execute(
            text(
                "SELECT sum(amount) FROM agreement.charge_schedule WHERE code = 'lot_rent' "
                "AND ledger_account = 'Lot rent'"
            )
        ).scalar_one()
        assert rent == D("1225.00")
        held = c.execute(
            text("SELECT count(*) FROM inventory.occupancy_claim WHERE agreement_id IS NOT NULL")
        ).scalar_one()
        assert held == 2  # the former resident holds no lot
        assert c.execute(text("SELECT sum(signed_amount) FROM ledger.journal_line")).scalar() == 0
        assert verify_chain(c) == []
    result = tie_out(ledger, pull, conv)
    assert (result.tied, result.lines, result.net_difference) == (True, 11, D("0"))
    plain.dispose()
    ledger.dispose()
