"""Homes, sites, colors and custom fields from a Rent Manager pull (decision 0073).

Run after the property is converted (decision 0010). It reads, from the pull folder:

    assets_detail.json        every asset of the property, with its embeds
    units_detail.json         every unit, with its user-defined values and statuses
    colors.json               the company's color list
    unitstatustypes.json      names behind unit status ids
    assetstatus.json          names behind asset status ids
    assettitlestatuses.json   names behind title status ids
    homeownerstatuses.json    names behind home owner status ids
    userdefinedfields.json    every user-defined field definition, with dropdown choices
    tenants_colors.json       tenant id and color id, nothing else

and writes each home with its rooms, colors and finishes, status history, placement and
appliances; each site's particulars and status history; color labels on sites and
households; and every remaining field as a custom field on the same record. Nothing in
these files is personal: names, contact details and notes about residents are not in them.

Rent Manager returns 0 for every empty number field, so a 0 is read as "not recorded" and
left out; a Yes or No is kept. A file field records the file's name; the file itself stays
in Rent Manager until documents are carried over.

    python -m upp.conversion.home_detail --shortcode KEP --pull ~/.upp/rm-pull/2026-12-08
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from upp.conversion import rm_fields as F
from upp.db import database_url, set_context

ACTOR = "conversion:rentmanager"
REASON = "Home, site and custom field details carried over from Rent Manager"

# Standard fields that are ids, audit stamps or system flags: nothing a person reads.
SYSTEM_FIELD = re.compile(
    r"(ID|IDs|Date)$|^(Create|Update)|^MetaTag$|^ConcurrencyID$|^IsCannotBeAdded|^SortOrder$"
)
# Standard fields kept as dates although they end in "Date".
KEEP_DATES = {
    "PurchaseDate",
    "ServiceStartDate",
    "ServiceEndDate",
    "WarrantyExpirationDate",
    "ServiceAgreementExpiration",
    "LastMaintenanceDate",
    "NextMaintenanceDate",
    "LastSuccessfulOnlineListingsPosting",
}
ASSET_HANDLED = {
    "AssetTag",
    "ModelNumber",
    "SerialNumber",
    "Dimensions",
    "Bedrooms",
    "Bathrooms",
    "SquareFootage",
    "ManufactureDate",
}
UNIT_HANDLED = {"Name", "SquareFootage", "Bedrooms", "Bathrooms", "Length", "Width"}
# Standard fields that become custom fields, with a Title Case label and section.
ASSET_EXTRA = {
    "PurchaseDate": ("Purchase Date", "Acquisition"),
    "PurchasePrice": ("Purchase Price", "Acquisition"),
    "SalePrice": ("Sale Price", "Home Sale"),
    "DefaultRent": ("Default Rent", "Leasing"),
    "IsAllowLeasing": ("Available to Lease", "Leasing"),
    "IsTrackingFinancials": ("Tracked in the Books", "Acquisition"),
    "ServiceStartDate": ("In Service Since", "Acquisition"),
    "ServiceEndDate": ("Out of Service Since", "Acquisition"),
    "WarrantyInfo": ("Warranty", "Warranty"),
    "WarrantyExpirationDate": ("Warranty Ends", "Warranty"),
    "HasServiceAgreement": ("Service Agreement", "Warranty"),
    "ServiceAgreementExpiration": ("Service Agreement Ends", "Warranty"),
    "LienHolder": ("Lien Holder", "Home Loan"),
    "LoanNumber": ("Loan Number on Record", "Home Loan"),
    "Comment": ("Comment", "Notes"),
    "IsActive": ("Active in Rent Manager", "Notes"),
    "MaintenancePeriod": ("Maintenance Period", "Maintenance"),
    "LastMaintenanceDate": ("Last Maintenance", "Maintenance"),
    "NextMaintenanceDate": ("Next Maintenance", "Maintenance"),
}
UNIT_EXTRA = {
    "Comment": ("Comment", "Notes"),
    "MaxOccupancy": ("Maximum Occupancy", "Site Features"),
    "Amps": ("Electrical Service (Amps)", "Site Features"),
    "IsPullThrough": ("Pull-Through Site", "Site Features"),
    "SupportedRVSlideOut": ("RV Slide-Outs Supported", "Site Features"),
    "IsLicensed": ("Licensed Site", "Site Features"),
    "IsAsset": ("Tracked as an Asset", "Site Features"),
    "OnlineListingsUsage": ("Online Listings", "Marketing"),
    "STRMarketingDescription": ("Short-Stay Marketing Description", "Marketing"),
    "LastSuccessfulOnlineListingsPosting": ("Last Posted Online", "Marketing"),
}
NOT_A_MODEL = {"yes", "no", "x", "n/a", "na", "none", "-"}


@dataclass
class Report:
    homes: int = 0
    homes_placed: int = 0
    rooms: int = 0
    finishes: int = 0
    home_statuses: int = 0
    site_statuses: int = 0
    sites_updated: int = 0
    equipment: int = 0
    labels: int = 0
    label_assignments: int = 0
    field_definitions: int = 0
    field_values: int = 0
    zeros_left_out: int = 0
    not_carried: list[str] = field(default_factory=list)

    def note(self, what: str) -> None:
        self.not_carried.append(what)


def _read(folder: Path, name: str, default=None):
    path = folder / name
    if not path.exists():
        return default
    data = json.loads(path.read_text())
    if isinstance(data, dict) and all(k.lstrip("-").isdigit() for k in data):
        return list(data.values())  # keyed by id
    return data


def _day(value) -> date | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value)[:10]).date()
    except ValueError:
        return None
    return d if d.year > 1900 else None


def _num(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        n = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return n


def _text(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _dimensions(value: str | None) -> tuple[Decimal, Decimal] | None:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)\s*", value or "")
    return (Decimal(m.group(1)), Decimal(m.group(2))) if m else None


def _hex(value: str | None) -> str | None:
    v = (value or "").strip().lstrip("#")
    return f"#{v.upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6}", v) else None


def _udf_value(row: dict, data_type: str):
    """The platform value of one Rent Manager user-defined value, or None when empty."""
    if data_type == "number":
        raw = row.get("NumericValue")
        return _num(raw if raw is not None else row.get("Value"))
    if data_type == "date":
        return _day(row.get("DateValue") or row.get("Value"))
    if data_type == "yes_no":
        v = str(row.get("Value") or "").strip().lower()
        return {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}.get(
            v
        )
    if data_type == "choices":
        items = [s.strip() for s in re.split(r"[,;|]", str(row.get("Value") or "")) if s.strip()]
        return items or None
    return _text(row.get("Value"))


class _Fields:
    """Custom field definitions on the property, made as they are first needed."""

    def __init__(self, s: Session, prop: uuid.UUID, udfs: dict[int, dict], report: Report):
        self.s, self.prop, self.udfs, self.report = s, prop, udfs, report
        self.ids: dict[tuple[str, str], tuple[uuid.UUID, str]] = {}
        self.positions: Counter = Counter()

    def definition(
        self,
        record_type: str,
        label: str,
        data_type: str,
        section: str,
        source: str,
        choices: list[str] | None = None,
    ) -> tuple[uuid.UUID, str]:
        key = F.field_key(source.split(":", 2)[-1])
        if (record_type, key) in self.ids:
            return self.ids[(record_type, key)]
        self.positions[(record_type, section)] += 1
        fid = self.s.execute(
            text(
                "INSERT INTO governance.field_definition (entity_id, record_type, key, label, "
                "data_type, choices, section, position, source_ref) VALUES (:e, :r, :k, :l, :t, "
                ":c, :sec, :pos, :src) RETURNING id"
            ),
            {
                "e": self.prop,
                "r": record_type,
                "k": key,
                "l": label[:120],
                "t": data_type,
                "c": choices,
                "sec": section,
                "pos": self.positions[(record_type, section)],
                "src": source,
            },
        ).scalar_one()
        self.report.field_definitions += 1
        self.ids[(record_type, key)] = (fid, data_type)
        return fid, data_type

    def put(self, definition: tuple[uuid.UUID, str], record_id: uuid.UUID, value) -> None:
        fid, data_type = definition
        if value is None:
            return
        if data_type == "number" and value == 0:
            self.report.zeros_left_out += 1
            return
        column = {
            "text": "value_text",
            "choice": "value_text",
            "number": "value_number",
            "date": "value_date",
            "yes_no": "value_bool",
            "choices": "value_choices",
            "file": "file_name",
        }[data_type]
        self.s.execute(
            text(
                f"INSERT INTO governance.field_value (definition_id, record_id, property_id, "
                f"{column}) VALUES (:d, :r, :p, :v)"
            ),
            {"d": fid, "r": record_id, "p": self.prop, "v": value},
        )
        self.report.field_values += 1

    def udf(self, record_type: str, record_id: uuid.UUID, row: dict) -> None:
        """A user-defined value with no column of its own, as a custom field."""
        spec = self.udfs.get(row.get("UserDefinedFieldID")) or {}
        name = (row.get("Name") or spec.get("Name") or "").strip()
        if not name:
            return
        data_type = F.UDF_TYPES.get(row.get("FieldType") or spec.get("FieldType"), "text")
        choices = [
            c.strip() for c in re.split(r"[\r\n|;,]+", spec.get("ComboList") or "") if c.strip()
        ] or None
        section = F.asset_section(name) if record_type == "home" else F.unit_section(name)
        d = self.definition(
            record_type,
            F.field_label(name),
            data_type,
            section,
            f"rm:udf:{name}",
            choices if data_type in ("choice", "choices") else None,
        )
        self.put(d, record_id, _udf_value(row, data_type))

    def standard(
        self, record_type: str, record_id: uuid.UUID, rm_field: str, value, label: str, section: str
    ) -> None:
        if isinstance(value, bool):
            data_type, v = "yes_no", value
        elif isinstance(value, (int, float)):
            data_type, v = "number", _num(value)
        elif rm_field.endswith(("Date", "Expiration", "Posting")):
            data_type, v = "date", _day(value)
        else:
            data_type, v = "text", _text(value)
        if v is None:
            return
        d = self.definition(record_type, label, data_type, section, f"rm:field:{rm_field}")
        self.put(d, record_id, v)


def _history(rows, id_key: str, names: dict[int, str], start_key: str, end_key: str):
    """Dated statuses, oldest first, clipped so that no two overlap."""
    out = []
    for r in rows or []:
        name = names.get(r.get(id_key))
        start = _day(r.get(start_key))
        if not name or not start:
            continue
        out.append([name, start, _day(r.get(end_key)), _text(r.get("Comment"))])
    out.sort(key=lambda x: x[1])
    clipped = []
    for i, (name, start, end, note) in enumerate(out):
        nxt = out[i + 1][1] if i + 1 < len(out) else None
        if nxt and (end is None or end > nxt):
            end = nxt
        if end is not None and end <= start:
            continue
        clipped.append((name, start, end, note))
    return clipped


def apply_pull(s: Session, shortcode: str, folder: Path, since: date) -> Report:
    """Carry the pull's homes, sites, colors and custom fields onto a converted property."""
    report = Report()
    set_context(s, actor=ACTOR, reason=REASON)
    prop = s.execute(
        text("SELECT id FROM entity.entity WHERE shortcode = :c AND kind = 'property'"),
        {"c": shortcode},
    ).scalar_one()
    if s.execute(
        text(
            "SELECT 1 FROM inventory.home WHERE registered_entity_id = :p "
            "AND source_ref LIKE 'rm:asset:%' LIMIT 1"
        ),
        {"p": prop},
    ).first():
        raise RuntimeError("homes from Rent Manager are already on this property")

    assets = _read(folder, "assets_detail.json", [])
    units = _read(folder, "units_detail.json", [])
    udfs = {u["UserDefinedFieldID"]: u for u in _read(folder, "userdefinedfields.json", [])}
    lookups = {
        "unit": {
            r["UnitStatusTypeID"]: r["Name"] for r in _read(folder, "unitstatustypes.json", [])
        },
        "asset": {r["AssetStatusID"]: r["Name"] for r in _read(folder, "assetstatus.json", [])},
        "title": {
            r["AssetTitleStatusID"]: r["Name"] for r in _read(folder, "assettitlestatuses.json", [])
        },
        "owner": {r["HomeOwnerStatusID"]: r for r in _read(folder, "homeownerstatuses.json", [])},
    }
    fields = _Fields(s, prop, udfs, report)

    spaces = {
        r.code: r.id
        for r in s.execute(
            text("SELECT id, code FROM inventory.space WHERE property_id = :p"), {"p": prop}
        )
    }
    unit_space: dict[int, uuid.UUID] = {}
    unit_udf: dict[int, dict[str, dict]] = {}

    # Color labels ----------------------------------------------------------------------------
    labels: dict[int, uuid.UUID] = {}
    for c in _read(folder, "colors.json", []):
        hexv, name = _hex(c.get("HexValue")), _text(c.get("Name"))
        if not hexv or not name:
            report.note(f"color {c.get('ColorID')} has no name or hex")
            continue
        existing = s.execute(
            text(
                "SELECT id FROM governance.label WHERE entity_id = :e AND lower(name) = "
                "lower(:n) AND hex = :h AND retired_at IS NULL"
            ),
            {"e": prop, "n": name, "h": hexv},
        ).scalar()
        labels[c["ColorID"]] = (
            existing
            or s.execute(
                text(
                    "INSERT INTO governance.label (entity_id, name, hex, source_ref) "
                    "VALUES (:e, :n, :h, :src) RETURNING id"
                ),
                {"e": prop, "n": name, "h": hexv, "src": f"rm:color:{c['ColorID']}"},
            ).scalar_one()
        )
        report.labels += 0 if existing else 1

    def assign(color_id, record_type: str, record_id: uuid.UUID) -> None:
        label = labels.get(color_id)
        if not label:
            return
        s.execute(
            text(
                "INSERT INTO governance.label_assignment (label_id, record_type, record_id, "
                "property_id) VALUES (:l, :t, :r, :p) ON CONFLICT DO NOTHING"
            ),
            {"l": label, "t": record_type, "r": record_id, "p": prop},
        )
        report.label_assignments += 1

    # Sites -----------------------------------------------------------------------------------
    for u in units:
        space = spaces.get(_text(u.get("Name")))
        if not space:
            report.note(f"unit {u.get('UnitID')} is not a site on the platform")
            continue
        unit_space[u["UnitID"]] = space
        by_name = {(v.get("Name") or "").strip(): v for v in u.get("UserDefinedValues") or []}
        unit_udf[u["UnitID"]] = by_name
        lot_l = _num((by_name.get("Lot Size (Length)") or {}).get("NumericValue")) or _num(
            u.get("Length")
        )
        lot_w = _num((by_name.get("Lot Size (Width)") or {}).get("NumericValue")) or _num(
            u.get("Width")
        )
        values = {
            "square_feet": int(u["SquareFootage"]) if u.get("SquareFootage") else None,
            "bedrooms": u.get("Bedrooms") or None,
            "bathrooms": _num(u.get("Bathrooms")) or None,
            "lot_length_ft": lot_l or None,
            "lot_width_ft": lot_w or None,
        }
        if any(v is not None for v in values.values()):
            s.execute(
                text(
                    "UPDATE inventory.space SET square_feet = :square_feet, bedrooms = :bedrooms, "
                    "bathrooms = :bathrooms, lot_length_ft = :lot_length_ft, "
                    "lot_width_ft = :lot_width_ft WHERE id = :id"
                ),
                {**values, "id": space},
            )
            report.sites_updated += 1
        assign(u.get("ColorID") or (u.get("Color") or {}).get("ColorID"), "space", space)
        statuses = list(u.get("UnitStatuses") or [])
        current = u.get("CurrentUnitStatus") or {}
        if current.get("UnitStatusID") and all(
            r.get("UnitStatusID") != current["UnitStatusID"] for r in statuses
        ):
            statuses.append(current)
        for name, start, end, note in _history(
            statuses, "UnitStatusTypeID", lookups["unit"], "FromDate", "ToDate"
        ):
            s.execute(
                text(
                    "INSERT INTO inventory.space_status (space_id, property_id, track, status, "
                    "during, note) VALUES (:s, :p, 'readiness', :st, daterange(:a, :b), :n)"
                ),
                {"s": space, "p": prop, "st": name, "a": start, "b": end, "n": note},
            )
            report.site_statuses += 1
        sc = u.get("SiteClassification") or {}
        sc_name = _text(sc.get("Description")) or _text(sc.get("Name"))
        if sc_name:
            s.execute(
                text(
                    "INSERT INTO inventory.space_status (space_id, property_id, track, status, "
                    "during, note) VALUES (:s, :p, 'classification', :st, daterange(:a, NULL), "
                    "'As Rent Manager classified the site on the day of the pull')"
                ),
                {"s": space, "p": prop, "st": sc_name, "a": since},
            )
            report.site_statuses += 1
        for name, row in by_name.items():
            if name.startswith("Lot Size ("):
                continue  # columns of the site
            fields.udf("space", space, row)
        for rm_field, (label, section) in UNIT_EXTRA.items():
            if u.get(rm_field) not in (None, ""):
                fields.standard("space", space, rm_field, u[rm_field], label, section)
        for rm_field, value in u.items():
            if (
                rm_field in UNIT_HANDLED
                or rm_field in UNIT_EXTRA
                or isinstance(value, (dict, list))
                or (SYSTEM_FIELD.search(rm_field) and rm_field not in KEEP_DATES)
            ):
                continue
            fields.standard(
                "space", space, rm_field, value, F.field_label(_words(rm_field)), "More Details"
            )

    # Who holds each site now, for resident-owned homes.
    lessee = {
        r.space_id: r.party_id
        for r in s.execute(
            text(
                "SELECT DISTINCT ON (oc.space_id) oc.space_id, ap.party_id "
                "FROM inventory.occupancy_claim oc JOIN agreement.agreement_party ap "
                "ON ap.agreement_id = oc.agreement_id AND ap.role = 'lessee' "
                "WHERE oc.released_at IS NULL AND upper_inf(oc.during) "
                "AND oc.space_id = ANY(:ids) ORDER BY oc.space_id, lower(oc.during) DESC"
            ),
            {"ids": list(unit_space.values())},
        )
    }

    # Homes and equipment -------------------------------------------------------------------
    serials_seen: set[str] = set()
    equipment_at: dict[tuple[uuid.UUID, str], uuid.UUID] = {}
    appliance_info: dict[tuple[uuid.UUID, str], dict] = defaultdict(dict)
    placed: set[uuid.UUID] = set()
    for a in sorted(assets, key=lambda r: r.get("AssetID", 0)):
        atype = a.get("AssetType") or {}
        loc = a.get("CurrentAssetLocationHistory") or {}
        if isinstance(loc, list):
            loc = loc[0] if loc else {}
        space = unit_space.get(loc.get("UnitID"))
        if not atype.get("IsHome"):
            kind = F.ASSET_TYPE_EQUIPMENT.get(_text(atype.get("Name")) or "")
            if not kind:
                report.note(
                    f"asset {a.get('AssetID')} ({atype.get('Name')}) is not a home or "
                    "equipment; it waits for the fixed asset register"
                )
                continue
            serial = _text(a.get("SerialNumber"))
            model = _text(a.get("ModelNumber"))
            eq = s.execute(
                text(
                    "INSERT INTO inventory.equipment (property_id, space_id, place, kind, "
                    "owned_by, make, model, serial_number, installed_on, warranty_until, "
                    "source_ref) VALUES (:p, :s, :pl, :k, 'community', :mk, :md, :sn, :i, :w, "
                    ":src) ON CONFLICT DO NOTHING RETURNING id"
                ),
                {
                    "p": prop,
                    "s": space,
                    "pl": None if space else "Not placed in Rent Manager",
                    "k": kind,
                    "mk": _text((a.get("AssetManufacturer") or {}).get("Name")),
                    "md": model if model and model.lower() not in NOT_A_MODEL else None,
                    "sn": serial,
                    "i": _day(a.get("ServiceStartDate")) or _day(a.get("PurchaseDate")),
                    "w": None,
                    "src": f"rm:asset:{a['AssetID']}",
                },
            ).scalar()
            if eq is None:
                report.note(f"asset {a.get('AssetID')} repeats the serial of another {kind}")
                continue
            report.equipment += 1
            if space:
                equipment_at.setdefault((space, kind), eq)
            continue

        serial = _text(a.get("SerialNumber"))
        if serial and serial.lower() in serials_seen:
            report.note(f"home asset {a['AssetID']} repeats a serial number; left unrecorded")
            serial = None
        if (
            serial
            and s.execute(
                text("SELECT 1 FROM inventory.home WHERE serial_number = :s"), {"s": serial}
            ).first()
        ):
            report.note(f"home asset {a['AssetID']} has a serial already on the platform")
            serial = None
        if serial:
            serials_seen.add(serial.lower())
        udf = {(v.get("Name") or "").strip(): v for v in a.get("UserDefinedValues") or []}

        def unum(name, udf=udf):
            n = _num((udf.get(name) or {}).get("NumericValue"))
            return n if n else None

        dims = _dimensions(a.get("Dimensions"))
        width = unum("Width") or (dims[0] if dims else None)
        length = unum("Length") or (dims[1] if dims else None)
        year = unum("Model Year")
        made = _day(a.get("ManufactureDate"))
        owner_status = a.get("CurrentHomeOwnerStatus") or {}
        community = bool(owner_status.get("IsCommunityOwned"))
        hud = _text((unit_udf.get(loc.get("UnitID"), {}).get("HUD Seal Number") or {}).get("Value"))
        model = _text(a.get("ModelNumber"))
        manufacturer = _text((a.get("AssetManufacturer") or {}).get("Name"))
        home = s.execute(
            text(
                "INSERT INTO inventory.home (serial_number, hud_labels, manufacturer, model_year, "
                "title_number, owner_party_id, owner_entity_id, registered_entity_id, model_name, "
                "model_number, manufactured_on, width_ft, length_ft, square_feet, bedrooms, "
                "bathrooms, asset_tag, source_ref) VALUES (:sn, :hud, :mf, :y, :t, :op, :oe, :p, "
                ":mn, :mno, :mo, :w, :l, :sq, :b, :ba, :tag, :src) RETURNING id"
            ),
            {
                "sn": serial,
                "hud": [h.strip() for h in re.split(r"[,;/]", hud) if h.strip()] if hud else [],
                "mf": None if (manufacturer or "").lower() == "unknown" else manufacturer,
                "y": int(year) if year and 1900 <= year <= 2200 else (made.year if made else None),
                "t": _text((udf.get("Title Number") or {}).get("Value")),
                "op": None if community else lessee.get(space),
                "oe": prop if community else None,
                "p": prop,
                "mn": _text(atype.get("Name")),
                "mno": model if model and model.lower() not in NOT_A_MODEL else None,
                "mo": made,
                "w": width if width and 6 <= width <= 60 else None,
                "l": length if length and 10 <= length <= 120 else None,
                "sq": int(a["SquareFootage"])
                if 100 <= (a.get("SquareFootage") or 0) <= 10000
                else None,
                "b": a.get("Bedrooms") if a.get("Bedrooms") is not None else None,
                "ba": _num(a.get("Bathrooms")),
                "tag": _text(a.get("AssetTag")),
                "src": f"rm:asset:{a['AssetID']}",
            },
        ).scalar_one()
        report.homes += 1

        if space and space not in placed:
            start = (
                _day(loc.get("FromDate"))
                or _day(
                    (unit_udf.get(loc.get("UnitID"), {}).get("Date Parked") or {}).get("DateValue")
                )
                or since
            )
            s.execute(
                text(
                    "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
                    "VALUES (:h, :l, daterange(:d, NULL))"
                ),
                {"h": home, "l": space, "d": start},
            )
            placed.add(space)
            report.homes_placed += 1
        elif space:
            report.note(f"home asset {a['AssetID']} shares a site with another home; not placed")

        # Rooms.
        rooms: dict[str, dict] = defaultdict(dict)
        for name, row in udf.items():
            part = F.room_part(name)
            if part:
                n = _num(row.get("NumericValue"))
                if n and n > 0:
                    rooms[part[0]][part[1]] = n
        for rm_room, dims_ in sorted(rooms.items(), key=lambda kv: F.ROOMS[kv[0]][2]):
            if "length_ft" in dims_ and "width_ft" in dims_:
                kind, words, pos = F.ROOMS[rm_room]
                s.execute(
                    text(
                        "INSERT INTO inventory.home_room (home_id, name, kind, length_ft, "
                        "width_ft, position) VALUES (:h, :n, :k, :l, :w, :p)"
                    ),
                    {
                        "h": home,
                        "n": words,
                        "k": kind,
                        "l": dims_["length_ft"],
                        "w": dims_["width_ft"],
                        "p": pos,
                    },
                )
                report.rooms += 1
            else:
                report.note(f"home asset {a['AssetID']} {rm_room} has only one dimension")

        # Colors and finishes.
        finishes: dict[str, dict] = defaultdict(dict)
        for name, (surface, attr) in F.FINISHES.items():
            row = udf.get(name)
            if not row:
                continue
            if attr == "quantity":
                n = _num(row.get("Value") or row.get("NumericValue"))
                if n:
                    finishes[surface][attr] = int(n)
            else:
                v = _text(row.get("Value"))
                if v:
                    finishes[surface][attr] = v
        for surface, values in finishes.items():
            s.execute(
                text(
                    "INSERT INTO inventory.home_finish (home_id, surface, color, material, "
                    "rating, quantity) VALUES (:h, :s, :c, :m, :r, :q)"
                ),
                {
                    "h": home,
                    "s": surface,
                    "c": values.get("color"),
                    "m": values.get("material"),
                    "r": values.get("rating"),
                    "q": values.get("quantity"),
                },
            )
            report.finishes += 1

        # Status history: condition, title, ownership.
        tracks = (
            (
                "condition",
                a.get("AssetStatusHistory"),
                "AssetStatusID",
                lookups["asset"],
                "FromDate",
                "ToDate",
                a.get("AssetStatus"),
            ),
            (
                "title",
                a.get("AssetTitleStatusHistory"),
                "AssetTitleStatusID",
                lookups["title"],
                "FromDate",
                "ToDate",
                a.get("CurrentAssetTitleStatus"),
            ),
            (
                "ownership",
                a.get("HomeOwnerStatusHistory"),
                "HomeOwnerStatusID",
                {k: (v.get("Description") or v.get("Name")) for k, v in lookups["owner"].items()},
                "StartDate",
                "EndDate",
                owner_status,
            ),
        )
        for track, rows, key, names, start_key, end_key, current in tracks:
            hist = _history(rows, key, names, start_key, end_key)
            if not hist and current and current.get("Name"):
                hist = [
                    (
                        current.get("Description")
                        if track == "ownership" and current.get("Description")
                        else current["Name"],
                        since,
                        None,
                        None,
                    )
                ]
            for name, start, end, note in hist:
                s.execute(
                    text(
                        "INSERT INTO inventory.home_status (home_id, track, status, during, "
                        "note) VALUES (:h, :t, :s, daterange(:a, :b), :n)"
                    ),
                    {"h": home, "t": track, "s": name, "a": start, "b": end, "n": note},
                )
                report.home_statuses += 1

        # Appliances recorded on the home, and every other field as a custom field.
        for name, row in udf.items():
            if name in F.HOME_COLUMNS or F.room_part(name) or name in F.FINISHES:
                continue
            part = F.appliance_part(name)
            if part:
                kind, attr = part
                if attr == "present":
                    if _udf_value(row, "yes_no"):
                        appliance_info[(space, kind)].setdefault("present", True)
                    continue
                v = _text(row.get("Value"))
                if v and not (attr == "model" and v.lower() in NOT_A_MODEL):
                    appliance_info[(space, kind)][attr] = v
                continue
            fields.udf("home", home, row)
        for rm_field, (label, section) in ASSET_EXTRA.items():
            if a.get(rm_field) not in (None, ""):
                fields.standard("home", home, rm_field, a[rm_field], label, section)
        for rm_field, value in a.items():
            if (
                rm_field in ASSET_HANDLED
                or rm_field in ASSET_EXTRA
                or isinstance(value, (dict, list))
                or rm_field in ("Age", "ServiceLength")
                or (SYSTEM_FIELD.search(rm_field) and rm_field not in KEEP_DATES)
            ):
                continue
            fields.standard(
                "home", home, rm_field, value, F.field_label(_words(rm_field)), "More Details"
            )

    # Appliances from the homes' records, joined to equipment at the same site.
    for (space, kind), info in appliance_info.items():
        if space is None:
            report.note(f"{kind} details on an unplaced home were not carried")
            continue
        existing = equipment_at.get((space, kind))
        if existing:
            s.execute(
                text(
                    "UPDATE inventory.equipment SET color = coalesce(color, :c), "
                    "make = coalesce(make, :mk), model = coalesce(model, :md) WHERE id = :id"
                ),
                {
                    "c": info.get("color"),
                    "mk": info.get("make"),
                    "md": info.get("model"),
                    "id": existing,
                },
            )
            continue
        community = s.execute(
            text(
                "SELECT h.owner_entity_id IS NOT NULL FROM inventory.home_placement hp "
                "JOIN inventory.home h ON h.id = hp.home_id WHERE hp.lot_id = :s "
                "AND upper_inf(hp.valid)"
            ),
            {"s": space},
        ).scalar()
        eq = s.execute(
            text(
                "INSERT INTO inventory.equipment (property_id, space_id, kind, owned_by, make, "
                "model, serial_number, color, source_ref) VALUES (:p, :s, :k, :o, :mk, :md, :sn, "
                ":c, 'rm:home-udf') ON CONFLICT DO NOTHING RETURNING id"
            ),
            {
                "p": prop,
                "s": space,
                "k": kind,
                "o": "community" if community else "resident",
                "mk": info.get("make"),
                "md": info.get("model"),
                "sn": info.get("serial_number"),
                "c": info.get("color"),
            },
        ).scalar()
        if eq:
            report.equipment += 1
        else:
            report.note(f"{kind} at a site repeats the serial of another {kind}")

    # Household color labels ---------------------------------------------------------------
    keys = {
        r.external_key: r.agreement_id
        for r in s.execute(
            text(
                "SELECT external_key, agreement_id FROM parallel.key_map WHERE property_id = :p "
                "AND kind = 'tenant' AND agreement_id IS NOT NULL"
            ),
            {"p": prop},
        )
    }
    unmatched = 0
    for t in _read(folder, "tenants_colors.json", []):
        if not t.get("ColorID"):
            continue
        agreement = keys.get(str(t.get("TenantID")))
        if agreement:
            assign(t["ColorID"], "agreement", agreement)
        else:
            unmatched += 1
    if unmatched:
        report.note(f"{unmatched} color labels belong to former residents with no record here")
    return report


def _words(rm_field: str) -> str:
    """ "STRMarketingDescription" -> "STR Marketing Description"."""
    name = re.sub(r"^Is(?=[A-Z])", "", rm_field)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shortcode", required=True)
    ap.add_argument("--pull", required=True, type=Path)
    ap.add_argument("--since", type=date.fromisoformat, default=date.today())
    args = ap.parse_args()
    with Session(create_engine(database_url())) as s, s.begin():
        report = apply_pull(s, args.shortcode, args.pull.expanduser(), args.since)
    print(json.dumps(report.__dict__, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
