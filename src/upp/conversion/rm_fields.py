"""Where every Rent Manager field lands on the platform (decision 0073).

One catalogue, read by the importer and by the field map workbook, so the two cannot
disagree. Rent Manager is a data source, never a design reference: these tables say which
platform column, room, finish, piece of equipment or custom field receives each Rent Manager
field, and the platform's own screens decide how it is shown.

A user-defined field with no column of its own becomes a custom field on the same record,
in a section named for what it is about, so nothing in the source is left without a home.
"""

from __future__ import annotations

import re

# Asset (home) user-defined fields that are columns on inventory.home.
HOME_COLUMNS = {
    "Model Year": "model_year",
    "Width": "width_ft",
    "Length": "length_ft",
    "Title Number": "title_number",
}

# Standard Rent Manager asset fields that are columns on inventory.home.
HOME_STANDARD = {
    "AssetType.Name": "model_name",
    "AssetManufacturer.Name": "manufacturer",
    "ModelNumber": "model_number",
    "SerialNumber": "serial_number",
    "ManufactureDate": "manufactured_on",
    "Dimensions": "width_ft, length_ft (when the Width and Length fields are empty)",
    "Bedrooms": "bedrooms",
    "Bathrooms": "bathrooms",
    "SquareFootage": "square_feet",
    "AssetTag": "asset_tag",
    "AssetID": "source_ref",
    "AssetStatus / AssetStatusHistory": "inventory.home_status (condition)",
    "CurrentAssetTitleStatus / AssetTitleStatusHistory": "inventory.home_status (title)",
    "CurrentHomeOwnerStatus / HomeOwnerStatusHistory": "inventory.home_status (ownership), "
    "and owner_entity_id when the status is community-owned",
    "CurrentAssetLocationHistory": "inventory.home_placement (the site and since when)",
}

# Rooms measured on each home: Rent Manager name -> (kind, platform name, position).
ROOMS = {
    "Living Room": ("living", "Living Room", 1),
    "Kitchen": ("kitchen", "Kitchen", 2),
    "Dining Room": ("dining", "Dining Room", 3),
    "Family Room": ("family", "Family Room", 4),
    "Den": ("den", "Den", 5),
    "Media Room": ("media", "Media Room", 6),
    "Bedroom 1 (Master)": ("bedroom", "Primary Bedroom", 7),
    "Bedroom 2": ("bedroom", "Bedroom 2", 8),
    "Bedroom 3": ("bedroom", "Bedroom 3", 9),
    "Bedroom 4": ("bedroom", "Bedroom 4", 10),
    "Add 1": ("addition", "Addition 1", 11),
    "Add 2": ("addition", "Addition 2", 12),
}

# Colors and finishes: Rent Manager name -> (surface, attribute).
FINISHES = {
    "Ext - Siding Color": ("siding", "color"),
    "Con - Siding Type": ("siding", "material"),
    "Ext - Accent Color": ("exterior_accent", "color"),
    "Ext - Shutters Color": ("shutters", "color"),
    "Ext - Shutters #": ("shutters", "quantity"),
    "Con - Roof Type": ("roof", "material"),
    "Ext - Shingles": ("roof", "color"),
    "Con - Roof Load": ("roof", "rating"),
    "Int - Cabinet Color": ("cabinets", "color"),
    "Int - Countertop Color": ("countertops", "color"),
    "Int - Backsplash": ("backsplash", "material"),
    "Int - Wall Color": ("interior_walls", "color"),
    "Con - Walls": ("interior_walls", "material"),
    "Int - Trim Color": ("interior_trim", "color"),
    "Int - Doors": ("interior_doors", "material"),
    "Con - Ceilings": ("ceilings", "material"),
    "Int - Vinyl Flooring Color": ("vinyl_flooring", "color"),
    "Int - Carpet Color": ("carpet", "color"),
    "Int - Tile Color": ("tile", "color"),
    "Int - Window Fabrics": ("window_coverings", "material"),
}

SURFACE_WORDS = {
    "siding": "Siding",
    "exterior_accent": "Accent",
    "shutters": "Shutters",
    "roof": "Roof",
    "gutters": "Gutters",
    "skirting": "Skirting",
    "exterior_doors": "Exterior Doors",
    "windows": "Windows",
    "cabinets": "Cabinets",
    "countertops": "Countertops",
    "backsplash": "Backsplash",
    "interior_walls": "Walls",
    "interior_trim": "Trim",
    "interior_doors": "Doors",
    "ceilings": "Ceilings",
    "vinyl_flooring": "Vinyl Flooring",
    "carpet": "Carpet",
    "tile": "Tile",
    "window_coverings": "Window Coverings",
}
EXTERIOR = (
    "siding",
    "exterior_accent",
    "shutters",
    "roof",
    "gutters",
    "skirting",
    "exterior_doors",
    "windows",
)

# Appliances recorded on the home: Rent Manager prefix -> equipment kind.
APPLIANCES = {
    "Refrigerator": "refrigerator",
    "Range/Stove": "range",
    "Stove": "range",
    "Dishwasher": "dishwasher",
    "Microwave": "microwave",
    "Washer": "washer",
    "Dryer": "dryer",
    "Furnace": "furnace",
    "Water Heater": "water_heater",
    "Air Conditioning": "air_conditioner",
    "Garbage Disposal": "garbage_disposal",
    "Smoke Detector": "smoke_detector",
    "Smoke Detectors": "smoke_detector",
    "Carbon Monoxide": "carbon_monoxide_detector",
    "Carbon Monoxide Detectors": "carbon_monoxide_detector",
}
APPLIANCE_PARTS = (
    (" Serial #", "serial_number"),
    (" Manufacturer", "make"),
    (" Model", "model"),
    (" Color", "color"),
)

# Rent Manager asset types that are equipment, by name -> equipment kind.
ASSET_TYPE_EQUIPMENT = {
    "Furnace": "furnace",
    "Refrigerator": "refrigerator",
    "Range/Stove": "range",
    "Stove": "range",
    "Water Heater": "water_heater",
    "Dishwasher": "dishwasher",
    "Dryer": "dryer",
    "Washer": "washer",
    "Microwave": "microwave",
    "Air Conditioner": "air_conditioner",
    "Disposal": "garbage_disposal",
}

# Unit user-defined fields that are columns or records of their own.
SITE_COLUMNS = {
    "Lot Size (Length)": "inventory.space.lot_length_ft",
    "Lot Size (Width)": "inventory.space.lot_width_ft",
    "HUD Seal Number": "inventory.home.hud_labels (the home on the site), and a site custom field",
    "Date Parked": "inventory.home_placement start (when the home's location has no date), "
    "and a site custom field",
}

SITE_STANDARD = {
    "Name": "inventory.space.code",
    "UnitType": "inventory.space.category_id (unit type)",
    "SquareFootage": "inventory.space.square_feet",
    "Bedrooms": "inventory.space.bedrooms",
    "Bathrooms": "inventory.space.bathrooms",
    "ColorID / Color": "governance.label_assignment (color label on the site)",
    "UnitStatuses / CurrentUnitStatus": "inventory.space_status (readiness)",
    "SiteClassification": "inventory.space_status (classification)",
}

# Sections for custom fields, by the start of the Rent Manager field name.
ASSET_SECTIONS = (
    ("Loan - ", "Home Loan"),
    ("Amort Months", "Home Loan"),
    ("Lender", "Home Loan"),
    ("Sold ", "Home Sale"),
    ("Date Sold", "Home Sale"),
    ("Order - ", "Home Order"),
    ("Ord - ", "Home Order"),
    ("Inv - ", "Manufacturer Invoice"),
    ("Certificate of Title Fees", "Manufacturer Invoice"),
    ("Selling ", "Listing Terms"),
    ("PEP ", "Listing Partner"),
    ("Marketing", "Marketing"),
    ("Headline", "Marketing"),
    ("Home Is", "Marketing"),
    ("Handyman Marketing", "Marketing"),
    ("Banners", "Marketing"),
    ("Flood - ", "Flood"),
    ("Set ", "Delivery and Set"),
    ("Delivery ", "Delivery and Set"),
    ("Bill of Lading", "Delivery and Set"),
    ("Pier Print", "Delivery and Set"),
    ("Sales Move-in", "Delivery and Set"),
    ("Exterior Warranty", "Delivery and Set"),
    ("Interior Warranty", "Delivery and Set"),
    ("Title ", "Title"),
    ("Certificate of Origin", "Title"),
    ("Proof of Ownership", "Title"),
    ("NADA", "Valuation"),
    ("Home Total", "Valuation"),
    ("Quote", "Valuation"),
    ("Appliance Data Form", "Documents"),
    ("Floorplan", "Documents"),
    ("Furnance Filter", "Appliances"),
    ("Lot Inspection", "Inspections"),
)
ASSET_DEFAULT_SECTION = "Construction and Features"

UNIT_SECTIONS = (
    ("Building ", "Building Permit and Inspection"),
    ("Certificate of Occupancy", "Certificate of Occupancy"),
    ("Electrical ", "Electrical Permit and Inspection"),
    ("Foundation ", "Foundation Permit and Inspection"),
    ("Lot ", "Lot Preparation"),
    ("Mechanical ", "Mechanical Permit and Inspection"),
    ("Plumbing ", "Plumbing Permit and Inspection"),
    ("HUD 309", "HUD Installation"),
    ("HUD Inspector", "HUD Installation"),
    ("HUD Seal", "HUD Labels"),
    ("Data Plate", "HUD Labels"),
    ("No HUD", "HUD Labels"),
    ("Non-HUD", "HUD Labels"),
    ("Images", "Marketing"),
    ("Listed", "Marketing"),
    ("Intellirent", "Marketing"),
    ("Unit Description", "Marketing"),
    ("Sale $", "Marketing"),
)
UNIT_CONTRACTOR = re.compile(r"(Contractor|Contactor|Vendor|Company)$")
UNIT_DEFAULT_SECTION = "Site Features"

UDF_TYPES = {
    "Text": "text",
    "Numeric": "number",
    "Date": "date",
    "YesNo": "yes_no",
    "Dropdown": "choice",
    "Checkedlist": "choices",
    "File": "file",
}


# Prefixes Rent Manager uses to group fields; the section carries that meaning instead.
LABEL_PREFIXES = (
    "Loan - ",
    "Inv - ",
    "Order - ",
    "Ord - ",
    "Flood - ",
    "Con - ",
    "Ext - ",
    "Int - ",
)
LABEL_FIXES = {
    "Furnance": "Furnace",
    "FInance": "Finance",
    "Discloure": "Disclosure",
    "Concent": "Consent",
    "Contactor": "Contractor",
}
LABEL_OVERRIDES = {
    "Sold $": "Sale Price",
    "Sale $": "Sale Price",
    "Inv - #": "Invoice Number",
    "Order - #": "Order Number",
    "Inv - Title $": "Title Fee",
    "Flood - Flood Zone Y/N": "In a Flood Zone",
    "Flood - Insurance $ (M)": "Flood Insurance, Monthly",
    "Home Is: (for sale, rent, both)": "Offered For",
    "Home Total: ": "Home Total",
    "Sold Loan #": "Loan Number",
    "HUD 309 #": "HUD 309 Number",
    "A/C": "Air Conditioning",
    "ADR": "ADR",
    "200 Amp": "200 Amp Service",
}
SMALL_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "but",
    "by",
    "for",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
}


def field_label(name: str) -> str:
    """A Title Case label for a custom field, from its Rent Manager name."""
    if name in LABEL_OVERRIDES:
        return LABEL_OVERRIDES[name]
    label = name.strip()
    for prefix in LABEL_PREFIXES:
        if label.startswith(prefix):
            label = label[len(prefix) :]
            break
    else:
        if label.startswith("Sold ") and len(label) > 5:
            label = label[5:]
    for wrong, right in LABEL_FIXES.items():
        label = label.replace(wrong, right)
    label = label.replace(" #", " Number").replace("$", "Amount").strip(" :")
    words = label.split()
    out = []
    for i, w in enumerate(words):
        if w.isupper() or any(c.isdigit() for c in w) or not w[:1].isalpha():
            out.append(w)
        elif i and w.lower() in SMALL_WORDS:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out) or name


def appliance_part(name: str) -> tuple[str, str] | None:
    """('refrigerator', 'color') for "Refrigerator Color"; None if not an appliance field."""
    for suffix, attr in APPLIANCE_PARTS:
        if name.endswith(suffix):
            prefix = name[: -len(suffix)]
            kind = APPLIANCES.get(prefix)
            if kind:
                return kind, attr
    if name in ("Smoke Detectors", "Carbon Monoxide Detectors"):
        return APPLIANCES[name], "present"
    return None


def room_part(name: str) -> tuple[str, str] | None:
    """('Kitchen', 'length_ft') for "Kitchen Length"."""
    for suffix, attr in ((" Length", "length_ft"), (" Width", "width_ft")):
        if name.endswith(suffix) and name[: -len(suffix)] in ROOMS:
            return name[: -len(suffix)], attr
    return None


def asset_section(name: str) -> str:
    for start, section in ASSET_SECTIONS:
        if name.startswith(start):
            return section
    return ASSET_DEFAULT_SECTION


def unit_section(name: str) -> str:
    if UNIT_CONTRACTOR.search(name.strip()) and "Permit" not in name:
        return "Site Contractors"
    for start, section in UNIT_SECTIONS:
        if name.startswith(start):
            return section
    return UNIT_DEFAULT_SECTION


def field_key(name: str) -> str:
    """A stable key for a custom field from its Rent Manager name."""
    key = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("#", " number ").replace("$", " amount "))
    key = key.strip("_") or "field"
    return key if key[0].isalpha() else f"f_{key}"


def asset_target(name: str) -> tuple[str, str]:
    """Where an asset user-defined field lands: (kind, detail)."""
    if name in HOME_COLUMNS:
        return "home column", f"inventory.home.{HOME_COLUMNS[name]}"
    room = room_part(name)
    if room:
        kind, words, _ = ROOMS[room[0]]
        return "home room", f"inventory.home_room '{words}' {room[1]}"
    if name in FINISHES:
        surface, attr = FINISHES[name]
        return "home finish", f"inventory.home_finish {surface}.{attr}"
    part = appliance_part(name)
    if part:
        return "equipment", f"inventory.equipment {part[0]}.{part[1]}"
    return "custom field", f"home custom field '{name}' in section {asset_section(name)}"


def unit_target(name: str) -> tuple[str, str]:
    if name in SITE_COLUMNS:
        return "site column", SITE_COLUMNS[name]
    return "custom field", f"site custom field '{name}' in section {unit_section(name)}"
