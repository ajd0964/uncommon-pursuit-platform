"""A property's particulars from Rent Manager onto its community profile (decision 0010 addendum).

The detail file here is synthetic, in the shape the Rent Manager API returns. No real data."""

from __future__ import annotations

import json
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from upp.conversion.property_detail import (
    apply,
    apply_file,
    profile_from_detail,
    read_detail,
)
from upp.entity import EntityKind, create_entity

DESCRIPTION = "A demonstration community for tests. " * 3


def _udv(name, value, kind="Text"):
    return {"Name": name, "Value": value, "FieldType": kind, "UserDefinedFieldID": hash(name)}


def saved_detail() -> dict:
    """What the pull writes: one entry per request, keyed by the embed or the path."""
    base = {"PropertyID": 1, "Name": "Demonstration Estates", "ShortName": "DE"}
    return {
        "Addresses.AddressType": {
            **base,
            "Addresses": [
                {
                    "AddressID": 9,
                    "Street": "2 Billing Lane",
                    "City": "Demonstration",
                    "State": "MI",
                    "PostalCode": "00000",
                    "IsBilling": True,
                    "AddressType": {"Name": "Billing"},
                },
                {
                    "AddressID": 1,
                    "Street": "1 Demonstration Way",
                    "City": "Demonstration",
                    "State": "MI",
                    "PostalCode": "00000",
                    "IsPrimary": True,
                    "AddressType": {"Name": "Primary"},
                },
            ],
        },
        "PhoneNumbers.PhoneNumberType": {
            **base,
            "PhoneNumbers": [
                {"PhoneNumber": "(555) 010-0199", "PhoneNumberType": {"Name": "Cell"}},
                {
                    "PhoneNumber": "(555) 010-0100",
                    "IsPrimary": True,
                    "PhoneNumberType": {"Name": "Office"},
                },
            ],
        },
        "UserDefinedValues": {
            **base,
            "UserDefinedValues": [
                _udv("Acres", "12.50", "Numeric"),
                _udv("Year Constructed", "1975", "Numeric"),
                _udv("Website", "https://demonstration.example"),
                _udv("Water", "Municipal", "Dropdown"),
                _udv("Sewer", "Municipal", "Dropdown"),
                _udv("County", "Example"),
                _udv("Marketing Community Description", DESCRIPTION),
                _udv("Community Name", None),
            ],
        },
        "PropertyAmenities": {
            **base,
            "PropertyAmenities": [
                {"PropertyAmenityID": 1, "PropertyID": 1, "AmenityID": 3},
                {"PropertyAmenityID": 2, "PropertyID": 1, "AmenityID": 7},
                {"PropertyAmenityID": 3, "PropertyID": 1, "AmenityID": 1},
                {"PropertyAmenityID": 4, "PropertyID": 1, "AmenityID": 5},
            ],
        },
        "/UserDefinedFields?filters=ParentType,eq,Property": [{"Name": "Acres"}],
        "/Amenities": [
            {"AmenityID": 1, "Name": "Playground", "AmenityType": "Property"},
            {"AmenityID": 3, "Name": "Clubhouse", "AmenityType": "Property"},
            {"AmenityID": 5, "Name": "Schools", "AmenityType": "Property"},
            {"AmenityID": 7, "Name": "Location", "AmenityType": "Property"},
        ],
    }


@pytest.fixture
def detail_file(tmp_path):
    path = tmp_path / "property1_detail.json"
    path.write_text(json.dumps(saved_detail()))
    return path


def test_the_saved_requests_merge_into_one_property(detail_file):
    prop, names = read_detail(detail_file)
    assert prop["Name"] == "Demonstration Estates"
    assert {"Addresses", "PhoneNumbers", "UserDefinedValues", "PropertyAmenities"} <= set(prop)
    assert names[3] == "Clubhouse"


def test_the_profile_takes_the_primary_address_and_never_guesses(detail_file):
    values = profile_from_detail(*read_detail(detail_file))
    assert values == {
        "address_line1": "1 Demonstration Way",
        "locality": "Demonstration",
        "region": "MI",
        "postal_code": "00000",
        "office_phone": "(555) 010-0100",
        "website": "https://demonstration.example",
        "opened_year": 1975,
        "acreage": D("12.50"),
        "description": DESCRIPTION.strip(),
        "amenities": ["Clubhouse", "Playground"],
    }
    for unset in ("water", "sewer", "electric", "gas", "trash", "age_qualified"):
        assert unset not in values


def test_unusable_values_are_left_out():
    detail = {
        "UserDefinedValues": [
            _udv("Website", "http://insecure.example"),
            _udv("Year Constructed", "not a year"),
            _udv("Acres", "0"),
            _udv("Marketing Community Description", "x" * 2500),
        ],
        "Addresses": [{"Street": "1 Demonstration Way", "City": "", "State": "MI"}],
    }
    values = profile_from_detail(detail, {})
    assert values == {"description": "x" * 2000}


def test_apply_writes_only_what_was_mapped(session, detail_file):
    prop = create_entity(
        session, shortcode="DEMO", legal_name="Demonstration Estates", kind=EntityKind.PROPERTY
    ).id
    session.execute(
        text(
            "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
            "address_line1, locality, region, postal_code, jurisdiction, time_zone, water) "
            "VALUES (:e, 'manufactured_housing', 'On file', 'On file', 'MI', 'On file', "
            "'US-MI', 'America/Detroit', 'submetered')"
        ),
        {"e": prop},
    )
    landed = apply_file(session, "DEMO", detail_file)
    row = (
        session.execute(
            text("SELECT * FROM inventory.property_profile WHERE entity_id = :e"), {"e": prop}
        )
        .mappings()
        .one()
    )
    assert sorted(landed) == sorted(
        [
            "address_line1",
            "locality",
            "region",
            "postal_code",
            "office_phone",
            "website",
            "opened_year",
            "acreage",
            "description",
            "amenities",
        ]
    )
    assert row["address_line1"] == "1 Demonstration Way"
    assert row["amenities"] == ["Clubhouse", "Playground"]
    assert row["acreage"] == D("12.50")
    assert row["water"] == "submetered"  # untouched
    assert row["profile_updated_at"] is not None


def test_nothing_mapped_changes_nothing(session):
    apply(session, None, {})
