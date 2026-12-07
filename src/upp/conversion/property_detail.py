"""A property's own particulars from Rent Manager, for its community profile (decisions 0010, 0014).

Rent Manager keeps a property's street address, phone numbers, amenities and its
user-defined fields (year built, acreage, website, marketing description) apart from the
property record, behind embeds. The pull saves them in `property1_detail.json`, one entry per
request made:

    "Addresses.AddressType"          GET /Properties/1?embeds=Addresses.AddressType
    "PhoneNumbers.PhoneNumberType"   GET /Properties/1?embeds=PhoneNumbers.PhoneNumberType
    "UserDefinedValues"              GET /Properties/1?embeds=UserDefinedValues
    "PropertyAmenities"              GET /Properties/1?embeds=PropertyAmenities
    "/Amenities"                     GET /Amenities (the names behind the amenity ids)

`profile_from_detail` maps them onto `inventory.property_profile`; `apply` writes only the
columns it maps. How each utility is billed and whether the community is age-qualified are
left alone: Rent Manager's "Municipal" names the provider, not who bills the resident, and
the platform never guesses.

    python -m upp.conversion.property_detail --shortcode KEP --file <pull>/property1_detail.json
"""

from __future__ import annotations

import argparse
import json
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.db import database_url, set_context

DETAIL_FILE = "property1_detail.json"
ACTOR = "conversion:rentmanager"
REASON = "Property particulars carried over from Rent Manager"

# Tags in Rent Manager's amenity list that say nothing a resident could use.
VAGUE_AMENITIES = frozenset({"environment", "schools", "location"})
DESCRIPTION_LIMIT = 2000


def read_detail(path: Path) -> tuple[dict, dict[int, str]]:
    """The property object with every embed merged in, and amenity names by id."""
    saved = json.loads(path.read_text())
    prop: dict = {}
    names: dict[int, str] = {}
    for key, response in saved.items():
        if key.startswith("/Amenities"):
            names = {a["AmenityID"]: a["Name"] for a in response}
            continue
        if key.startswith("/"):
            continue
        record = response[0] if isinstance(response, list) else response
        for field, value in record.items():
            if value not in (None, "", [], {}) or field not in prop:
                prop[field] = value
    return prop, names


def _first(rows: list[dict], kind: str, flag: str) -> dict | None:
    for row in rows:
        if (row.get(f"{kind}Type") or {}).get("Name", "").lower() in ("primary", "office"):
            return row
    return next((r for r in rows if r.get(flag)), rows[0] if rows else None)


def _clean(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def profile_from_detail(detail: dict, amenity_names: dict[int, str] | None = None) -> dict:
    """Map the merged property object onto profile columns. Unknown facts are left out."""
    values: dict = {}
    address = _first(detail.get("Addresses") or [], "Address", "IsPrimary")
    if address:
        parts = {
            "address_line1": _clean(address.get("Street")),
            "locality": _clean(address.get("City")),
            "region": _clean(address.get("State")),
            "postal_code": _clean(address.get("PostalCode")),
        }
        if all(parts.values()):
            values.update(parts)
    phones = detail.get("PhoneNumbers") or []
    office = next(
        (p for p in phones if (p.get("PhoneNumberType") or {}).get("Name") == "Office"),
        next((p for p in phones if p.get("IsPrimary")), None),
    )
    if office and _clean(office.get("PhoneNumber")):
        values["office_phone"] = _clean(office["PhoneNumber"])
    udf = {
        u.get("Name"): _clean(u.get("Value"))
        for u in detail.get("UserDefinedValues") or []
        if u.get("Name")
    }
    site = udf.get("Website")
    if site and site.startswith("https://"):
        values["website"] = site
    try:
        year = int(Decimal(udf["Year Constructed"])) if udf.get("Year Constructed") else None
        if year and 1800 <= year <= 2200:
            values["opened_year"] = year
    except InvalidOperation:
        pass
    try:
        acres = Decimal(udf["Acres"]) if udf.get("Acres") else None
        if acres and acres > 0:
            values["acreage"] = acres
    except InvalidOperation:
        pass
    if udf.get("Marketing Community Description"):
        values["description"] = udf["Marketing Community Description"][:DESCRIPTION_LIMIT]
    if amenity_names:
        amenities = []
        for row in detail.get("PropertyAmenities") or []:
            name = _clean(amenity_names.get(row.get("AmenityID")))
            if name and name.lower() not in VAGUE_AMENITIES and name not in amenities:
                amenities.append(name)
        if amenities:
            values["amenities"] = amenities
    return values


def apply(session: Session, entity_id: uuid.UUID, values: dict) -> None:
    """Write the mapped columns, and only those, to the property's profile."""
    if not values:
        return
    set_context(session, actor=ACTOR, reason=REASON)
    sets = ", ".join(f"{k} = :{k}" for k in values)
    done = session.execute(
        text(
            f"UPDATE inventory.property_profile SET {sets}, profile_updated_at = now() "
            "WHERE entity_id = :e"
        ),
        {**values, "e": entity_id},
    )
    if done.rowcount != 1:
        raise LookupError(f"no property profile for entity {entity_id}")


def apply_file(session: Session, shortcode: str, path: Path) -> dict:
    entity_id = session.execute(
        text("SELECT id FROM entity.entity WHERE shortcode = :c AND kind = 'property'"),
        {"c": shortcode},
    ).scalar_one()
    detail, names = read_detail(path)
    values = profile_from_detail(detail, names)
    apply(session, entity_id, values)
    return values


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shortcode", required=True)
    ap.add_argument("--file", required=True, type=Path)
    args = ap.parse_args()
    with Session(create_engine(database_url())) as s, s.begin():
        values = apply_file(s, args.shortcode, args.file.expanduser())
    print(json.dumps(sorted(values)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
