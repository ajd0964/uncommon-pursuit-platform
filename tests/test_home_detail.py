"""Homes, sites, color labels and custom fields from a Rent Manager pull (decision 0075).

Synthetic records in the shapes the Rent Manager API returns. No real data."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.conversion import convert, load_pull, tie_out
from upp.conversion import rm_fields as F
from upp.conversion.home_detail import apply_pull
from upp.ledger import ledger_engine

from .test_conversion import AS_OF, pull_dir  # noqa: F401  (the pull fixture)


def _w(folder, name, data):
    (folder / name).write_text(json.dumps(data))


def _udv(fid, name, kind, value=None, number=None, day=None):
    row = {"UserDefinedFieldID": fid, "Name": name, "FieldType": kind}
    if value is not None:
        row["Value"] = value
    if number is not None:
        row["NumericValue"] = number
    if day is not None:
        row["DateValue"] = day
    return row


@pytest.fixture
def detail_dir(pull_dir):  # noqa: F811
    _w(
        pull_dir,
        "colors.json",
        [
            {"ColorID": 1, "Name": "Collections - Not Sent", "HexValue": "#c0504d"},
            {"ColorID": 2, "Name": "Make Ready", "HexValue": "F51515"},
        ],
    )
    _w(
        pull_dir,
        "unitstatustypes.json",
        [{"UnitStatusTypeID": 1, "Name": "01-READY"}, {"UnitStatusTypeID": 6, "Name": "06-ORDER"}],
    )
    _w(
        pull_dir,
        "assetstatus.json",
        [{"AssetStatusID": 1, "Name": "01-READY/IN-SERVICE"}, {"AssetStatusID": 13, "Name": "ROH"}],
    )
    _w(pull_dir, "assettitlestatuses.json", [{"AssetTitleStatusID": 3, "Name": "Clear Title"}])
    _w(
        pull_dir,
        "homeownerstatuses.json",
        [
            {
                "HomeOwnerStatusID": 1,
                "Name": "Community",
                "Description": "Community",
                "IsCommunityOwned": True,
            },
            {"HomeOwnerStatusID": 2, "Name": "Resident", "Description": "Resident"},
        ],
    )
    _w(
        pull_dir,
        "userdefinedfields.json",
        [
            {
                "UserDefinedFieldID": 40,
                "ParentType": "Asset",
                "Name": "Ext - Siding Color",
                "FieldType": "Dropdown",
                "ComboList": "White\r\nTan\r\nClay",
            },
            {
                "UserDefinedFieldID": 90,
                "ParentType": "Unit",
                "Name": "HUD 309 Inspection Status",
                "FieldType": "Dropdown",
                "ComboList": "Passed\r\nFailed",
            },
        ],
    )
    _w(
        pull_dir,
        "units_detail.json",
        {
            "1": {
                "UnitID": 1,
                "Name": "L001",
                "SquareFootage": 960,
                "Bedrooms": 3,
                "Bathrooms": 2.0,
                "ColorID": 2,
                "Amps": "200",
                "UserDefinedValues": [
                    _udv(80, "Lot Size (Length)", "Numeric", number=100),
                    _udv(81, "Lot Size (Width)", "Numeric", number=45),
                    _udv(82, "Shed", "YesNo", value="No"),
                    _udv(83, "HUD Seal Number", "Text", value="MIC123456"),
                    _udv(90, "HUD 309 Inspection Status", "Dropdown", value="Passed"),
                    _udv(84, "Sale $", "Numeric", number=0),
                ],
                "UnitStatuses": [
                    {
                        "UnitStatusID": 1,
                        "UnitStatusTypeID": 6,
                        "FromDate": "2024-01-01T00:00:00",
                        "ToDate": "2024-06-01T00:00:00",
                    },
                    {
                        "UnitStatusID": 2,
                        "UnitStatusTypeID": 1,
                        "FromDate": "2024-05-01T00:00:00",
                        "Comment": "Set and skirted",
                    },
                ],
                "SiteClassification": {
                    "Name": "CommunityOccupied",
                    "Description": "Community Occupied",
                },
            },
            "2": {
                "UnitID": 2,
                "Name": "L002",
                "UserDefinedValues": [],
                "SiteClassification": {"Name": "Resident", "Description": "Resident"},
            },
            "3": {"UnitID": 3, "Name": "L003", "Length": 90, "Width": 40},
        },
    )
    home_udf = [
        _udv(1, "Model Year", "Numeric", number=2021),
        _udv(2, "Width", "Numeric", number=16),
        _udv(3, "Length", "Numeric", number=60),
        _udv(4, "Living Room Length", "Numeric", number=15.5),
        _udv(5, "Living Room Width", "Numeric", number=13),
        _udv(6, "Bedroom 1 (Master) Length", "Numeric", number=12),
        _udv(40, "Ext - Siding Color", "Dropdown", value="Tan"),
        _udv(41, "Con - Siding Type", "Dropdown", value="Vinyl"),
        _udv(42, "Ext - Shutters #", "Dropdown", value="8"),
        _udv(43, "Int - Cabinet Color", "Dropdown", value="Rustic Chestnut"),
        _udv(50, "Refrigerator Color", "Dropdown", value="Black"),
        _udv(51, "Furnace Manufacturer", "Dropdown", value="Nortek"),
        _udv(52, "Dishwasher Model", "Text", value="x"),
        _udv(60, "Loan - APR", "Numeric", number=9.5),
        _udv(61, "Sold $", "Numeric", number=0),
        _udv(62, "Title Image 1", "File", value="title-front.pdf"),
        _udv(63, "Banners", "Checkedlist", value="For Sale, New"),
        _udv(64, "Title Number", "Text", value="T-0001"),
    ]
    _w(
        pull_dir,
        "assets_detail.json",
        [
            {
                "AssetID": 501,
                "SerialNumber": "SYN-0001AB",
                "ModelNumber": "DED 1660 902",
                "Dimensions": "16x60",
                "Bedrooms": 3,
                "Bathrooms": 2.0,
                "SquareFootage": 960,
                "AssetTag": "A-501",
                "ManufactureDate": "2021-03-01T00:00:00",
                "PurchasePrice": 61000,
                "IsAllowLeasing": True,
                "AssetType": {"Name": "Fig", "IsHome": True},
                "AssetManufacturer": {"Name": "Champion"},
                "AssetStatus": {"AssetStatusID": 1, "Name": "01-READY/IN-SERVICE"},
                "AssetStatusHistory": [
                    {"AssetStatusID": 1, "FromDate": "2023-02-01T00:00:00"},
                ],
                "CurrentAssetTitleStatus": {"AssetTitleStatusID": 3, "Name": "Clear Title"},
                "CurrentHomeOwnerStatus": {
                    "HomeOwnerStatusID": 1,
                    "Name": "Community",
                    "Description": "Community",
                    "IsCommunityOwned": True,
                },
                "HomeOwnerStatusHistory": [
                    {"HomeOwnerStatusID": 1, "StartDate": "2023-01-15T00:00:00"}
                ],
                "CurrentAssetLocationHistory": {"UnitID": 1, "FromDate": "2023-01-15T00:00:00"},
                "UserDefinedValues": home_udf,
            },
            {
                "AssetID": 502,
                "Dimensions": "14x56",
                "Bedrooms": 2,
                "Bathrooms": 1.0,
                "AssetType": {"Name": "Elm", "IsHome": True},
                "AssetManufacturer": {"Name": "Unknown"},
                "CurrentHomeOwnerStatus": {
                    "HomeOwnerStatusID": 2,
                    "Name": "Resident",
                    "Description": "Resident",
                },
                "CurrentAssetLocationHistory": {"UnitID": 2},
                "UserDefinedValues": [_udv(1, "Model Year", "Numeric", number=1989)],
            },
            {
                "AssetID": 601,
                "SerialNumber": "FURN-1",
                "ModelNumber": "E7EM-015H2",
                "ServiceStartDate": "2023-01-15T00:00:00",
                "AssetType": {"Name": "Furnace", "IsHome": False},
                "CurrentAssetLocationHistory": {"UnitID": 1},
            },
            {"AssetID": 701, "AssetType": {"Name": "Land Improvement", "IsHome": False}},
        ],
    )
    _w(
        pull_dir,
        "tenants_colors.json",
        [{"TenantID": 10, "ColorID": 1}, {"TenantID": 99, "ColorID": 1}],
    )
    return pull_dir


@pytest.fixture
def converted(detail_dir, ledger_url):
    url = ledger_url.render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    pull = load_pull(detail_dir, AS_OF)
    conv = convert(plain, ledger, pull)
    tie_out(ledger, pull, conv)
    yield plain
    plain.dispose()
    ledger.dispose()


def test_every_home_field_has_a_home_on_the_platform():
    names = [
        "Model Year",
        "Kitchen Width",
        "Ext - Siding Color",
        "Refrigerator Serial #",
        "Loan - APR",
        "Title Image 1",
        "Smoke Detectors",
        "Add 2 Length",
    ]
    kinds = [F.asset_target(n)[0] for n in names]
    assert kinds == [
        "home column",
        "home room",
        "home finish",
        "equipment",
        "custom field",
        "custom field",
        "equipment",
        "home room",
    ]
    assert F.field_label("Loan - Prepaid FInance Charge") == "Prepaid Finance Charge"
    assert F.field_label("Sold $") == "Sale Price"
    assert F.unit_section("Home Set Contactor") == "Site Contractors"


def test_homes_sites_colors_and_custom_fields_carry_over(converted, detail_dir):
    with Session(converted) as s, s.begin():
        report = apply_pull(s, "KEP", detail_dir, date(2026, 12, 8))
    assert (report.homes, report.homes_placed, report.rooms) == (2, 2, 1)
    assert report.zeros_left_out == 2  # Rent Manager's 0 for an empty number
    assert any("Land Improvement" in n for n in report.not_carried)
    assert any("only one dimension" in n for n in report.not_carried)
    assert any("former residents" in n for n in report.not_carried)
    with converted.connect() as c:
        h = (
            c.execute(
                text(
                    "SELECT h.*, s.code FROM inventory.home h JOIN inventory.home_placement hp "
                    "ON hp.home_id = h.id JOIN inventory.space s ON s.id = hp.lot_id "
                    "WHERE h.source_ref = 'rm:asset:501'"
                )
            )
            .mappings()
            .one()
        )
        assert (h["code"], h["model_name"], h["manufacturer"], h["model_year"]) == (
            "L001",
            "Fig",
            "Champion",
            2021,
        )
        assert (h["width_ft"], h["length_ft"], h["square_feet"], h["bedrooms"]) == (
            D("16.0"),
            D("60.0"),
            960,
            3,
        )
        assert h["hud_labels"] == ["MIC123456"] and h["title_number"] == "T-0001"
        assert h["owner_entity_id"] is not None and h["owner_party_id"] is None
        other = c.execute(
            text(
                "SELECT manufacturer, serial_number, owner_party_id, width_ft, model_year "
                "FROM inventory.home WHERE source_ref = 'rm:asset:502'"
            )
        ).one()
        assert other.manufacturer is None and other.serial_number is None
        assert other.owner_party_id is not None  # the lessee at L002
        assert (other.width_ft, other.model_year) == (D("14.0"), 1989)
        finishes = dict(
            c.execute(
                text(
                    "SELECT surface, concat_ws('/', color, material, quantity) "
                    "FROM inventory.home_finish WHERE home_id = :h"
                ),
                {"h": h["id"]},
            ).all()
        )
        assert finishes == {"siding": "Tan/Vinyl", "shutters": "8", "cabinets": "Rustic Chestnut"}
        room = c.execute(text("SELECT name, area_sqft FROM inventory.home_room")).one()
        assert (room.name, room.area_sqft) == ("Living Room", D("201.5"))
        statuses = c.execute(
            text(
                "SELECT track, status FROM inventory.home_status WHERE home_id = :h ORDER BY track"
            ),
            {"h": h["id"]},
        ).all()
        assert [tuple(r) for r in statuses] == [
            ("condition", "01-READY/IN-SERVICE"),
            ("ownership", "Community"),
            ("title", "Clear Title"),
        ]
        site = c.execute(
            text(
                "SELECT lot_length_ft, lot_width_ft, square_feet, bathrooms FROM inventory.space "
                "WHERE code = 'L001'"
            )
        ).one()
        assert tuple(site) == (D("100.0"), D("45.0"), 960, D("2.0"))
        assert c.execute(
            text("SELECT lot_length_ft FROM inventory.space WHERE code = 'L003'")
        ).scalar() == D("90.0")
        readiness = c.execute(
            text(
                "SELECT status, lower(during), upper(during) FROM inventory.space_status "
                "WHERE track = 'readiness' ORDER BY lower(during)"
            )
        ).all()
        assert [r[0] for r in readiness] == ["06-ORDER", "01-READY"]
        assert readiness[0][2] == date(2024, 5, 1)  # clipped where the next began
        furnace = c.execute(
            text(
                "SELECT make, model, serial_number FROM inventory.equipment WHERE kind = 'furnace'"
            )
        ).one()
        assert tuple(furnace) == ("Nortek", "E7EM-015H2", "FURN-1")
        fridge = c.execute(
            text("SELECT color, owned_by FROM inventory.equipment WHERE kind = 'refrigerator'")
        ).one()
        assert tuple(fridge) == ("Black", "community")
        assert (
            c.execute(
                text("SELECT count(*) FROM inventory.equipment WHERE kind = 'dishwasher'")
            ).scalar()
            == 0
        )
        labels = dict(c.execute(text("SELECT name, hex FROM governance.label")).all())
        assert labels == {"Collections - Not Sent": "#C0504D", "Make Ready": "#F51515"}
        assigned = sorted(
            c.execute(
                text(
                    "SELECT la.record_type, l.name FROM governance.label_assignment la "
                    "JOIN governance.label l ON l.id = la.label_id"
                )
            ).all()
        )
        assert [tuple(a) for a in assigned] == [
            ("agreement", "Collections - Not Sent"),
            ("space", "Make Ready"),
        ]
        custom = {
            r.label: r
            for r in c.execute(
                text(
                    "SELECT d.label, d.section, d.data_type, d.choices, v.value_text, "
                    "v.value_number, v.value_bool, v.value_choices, v.file_name "
                    "FROM governance.field_definition d "
                    "LEFT JOIN governance.field_value v ON v.definition_id = d.id"
                )
            )
        }
        assert custom["APR"].section == "Home Loan" and custom["APR"].value_number == D("9.5")
        assert custom["Sale Price"].value_number is None  # 0 left out
        assert custom["Title Image 1"].file_name == "title-front.pdf"
        assert custom["Banners"].value_choices == ["For Sale", "New"]
        assert custom["Shed"].value_bool is False
        assert custom["HUD 309 Inspection Status"].choices == ["Passed", "Failed"]
        assert custom["Purchase Price"].value_number == D("61000")
        assert custom["Electrical Service (Amps)"].value_text == "200"
        assert custom["HUD Seal Number"].value_text == "MIC123456"
    with Session(converted) as s, s.begin(), pytest.raises(RuntimeError):
        apply_pull(s, "KEP", detail_dir, date(2026, 12, 8))


def test_a_custom_field_value_is_superseded_never_changed(converted, detail_dir):
    with Session(converted) as s, s.begin():
        apply_pull(s, "KEP", detail_dir, date(2026, 12, 8))
    with converted.connect() as c, pytest.raises(Exception, match="superseded"):
        c.execute(
            text(
                "UPDATE governance.field_value SET value_text = 'Failed' "
                "WHERE value_text = 'Passed'"
            )
        )
