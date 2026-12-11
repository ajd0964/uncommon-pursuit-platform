"""The words each asset class uses for its own records (decision 0076).

One platform serves manufactured housing, multifamily, mixed use and hospitality, so a
screen names a record the way that kind of property does: a home site and a resident at a
manufactured housing community, an apartment and a resident at a multifamily community, a
suite and a tenant in a mixed-use building's commercial space, a room and a guest at a
hotel. The record underneath is the same (a space, an agreement, a party); only the words
change."""

from __future__ import annotations

ASSET_CLASSES = (
    ("manufactured_housing", "Manufactured Housing"),
    ("multifamily", "Multifamily"),
    ("mixed_use", "Mixed Use"),
    ("hospitality", "Hospitality"),
)
ASSET_CLASS_WORDS = dict(ASSET_CLASSES)

# Every space type: (key, singular, plural, rentable).
SPACE_TYPES = (
    ("lot", "Home Site", "Home Sites", True),
    ("apartment", "Apartment", "Apartments", True),
    ("home", "Rental Home", "Rental Homes", True),
    ("cottage", "Cottage", "Cottages", True),
    ("rv_site", "RV Site", "RV Sites", True),
    ("hotel_room", "Room", "Rooms", True),
    ("retail_suite", "Retail Suite", "Retail Suites", True),
    ("office_suite", "Office Suite", "Office Suites", True),
    ("building", "Building", "Buildings", False),
    ("phase", "Phase", "Phases", False),
    ("section", "Section", "Sections", False),
    ("floor", "Floor", "Floors", False),
)
SPACE_WORDS = {k: s for k, s, _p, _r in SPACE_TYPES}
SPACE_PLURAL = {k: p for k, _s, p, _r in SPACE_TYPES}
# Event spaces and amenity spaces are kept on the Amenities screen, not with the units.
RENTABLE = tuple(k for k, _s, _p, r in SPACE_TYPES if r)
STRUCTURE = tuple(k for k, _s, _p, r in SPACE_TYPES if not r)

# The space types each class usually holds, first the one a new unit defaults to. Any type
# can still be chosen: a hotel may have cottages, a community an apartment building.
CLASS_SPACES = {
    "manufactured_housing": ("lot", "rv_site", "home", "cottage"),
    "multifamily": ("apartment", "home", "retail_suite"),
    "mixed_use": ("apartment", "retail_suite", "office_suite"),
    "hospitality": ("hotel_room", "cottage", "rv_site"),
}

# What the units of a class are called together, on the rail and the units screen.
CLASS_UNITS = {
    "manufactured_housing": "Home Sites",
    "multifamily": "Apartments",
    "mixed_use": "Units And Suites",
    "hospitality": "Rooms",
}

OCCUPANCY_MODES = (
    ("long_term_lease", "Residential Lease"),
    ("lot_lease", "Lot Lease"),
    ("commercial", "Commercial Lease"),
    ("seasonal", "Seasonal Stay"),
    ("nightly", "Nightly Stay"),
    ("event", "Event Booking"),
)
MODE_WORDS = dict(OCCUPANCY_MODES)

# How each space type is usually occupied, when a new unit is added.
DEFAULT_MODES = {
    "lot": ("lot_lease",),
    "apartment": ("long_term_lease",),
    "home": ("long_term_lease",),
    "cottage": ("long_term_lease", "nightly"),
    "rv_site": ("seasonal", "nightly"),
    "hotel_room": ("nightly",),
    "retail_suite": ("commercial",),
    "office_suite": ("commercial",),
}

# Occupancy agreements made from the household and lease screens, the mode each needs, and
# the claim reason the calendar records.
LEASE_TYPES = (
    ("residential_lease", "Residential Lease", "long_term_lease", "lease"),
    ("lot_lease", "Lot Lease", "lot_lease", "lot_lease"),
    ("commercial_lease", "Commercial Lease", "commercial", "commercial_lease"),
    ("seasonal_stay", "Seasonal Stay", "seasonal", "seasonal_stay"),
)
LEASE_WORDS = {k: w for k, w, _m, _r in LEASE_TYPES}
LEASE_MODE = {k: m for k, _w, m, _r in LEASE_TYPES}
LEASE_REASON = {k: r for k, _w, _m, r in LEASE_TYPES}
OCCUPANCY_AGREEMENTS = tuple(LEASE_WORDS)
AGREEMENT_WORDS = LEASE_WORDS | {"reservation": "Reservation"}

# The income account each lease type's rent is billed to (upp.ledger.books STANDARD_CHART).
RENT_ACCOUNT = {
    "residential_lease": "Residential rent",
    "lot_lease": "Lot rent",
    "commercial_lease": "Commercial base rent",
    "seasonal_stay": "Seasonal rent",
    "reservation": "Rooms revenue",
}

# Who holds each kind of agreement. "Resident" for a home (D16 vocabulary: resident, never
# tenant); "tenant" for a business in commercial space, the term of the commercial lease;
# "guest" for a stay.
HOLDER_WORDS = {
    "residential_lease": ("Resident", "Residents"),
    "lot_lease": ("Resident", "Residents"),
    "seasonal_stay": ("Guest", "Guests"),
    "commercial_lease": ("Tenant", "Tenants"),
    "reservation": ("Guest", "Guests"),
}


def units_word(asset_class: str | None) -> str:
    return CLASS_UNITS.get(asset_class or "", "Units")


def unit_word(space_type: str | None) -> str:
    return SPACE_WORDS.get(space_type or "", "Unit")


def lease_types_for(modes) -> list[tuple[str, str]]:
    """The lease types a space with these occupancy modes can carry."""
    have = set(modes or ())
    return [(k, w) for k, w, m, _r in LEASE_TYPES if m in have]


def holder_word(agreement_type: str | None, plural: bool = False) -> str:
    one, many = HOLDER_WORDS.get(agreement_type or "", ("Resident", "Residents"))
    return many if plural else one


# Places, chosen from a list rather than typed (Ara 2026-12-10: a dropdown wherever one fits).
COUNTRIES = [("US", "United States"), ("CA", "Canada"), ("MX", "Mexico")]
US_STATES = [
    ("AL", "Alabama"),
    ("AK", "Alaska"),
    ("AZ", "Arizona"),
    ("AR", "Arkansas"),
    ("CA", "California"),
    ("CO", "Colorado"),
    ("CT", "Connecticut"),
    ("DE", "Delaware"),
    ("DC", "District of Columbia"),
    ("FL", "Florida"),
    ("GA", "Georgia"),
    ("HI", "Hawaii"),
    ("ID", "Idaho"),
    ("IL", "Illinois"),
    ("IN", "Indiana"),
    ("IA", "Iowa"),
    ("KS", "Kansas"),
    ("KY", "Kentucky"),
    ("LA", "Louisiana"),
    ("ME", "Maine"),
    ("MD", "Maryland"),
    ("MA", "Massachusetts"),
    ("MI", "Michigan"),
    ("MN", "Minnesota"),
    ("MS", "Mississippi"),
    ("MO", "Missouri"),
    ("MT", "Montana"),
    ("NE", "Nebraska"),
    ("NV", "Nevada"),
    ("NH", "New Hampshire"),
    ("NJ", "New Jersey"),
    ("NM", "New Mexico"),
    ("NY", "New York"),
    ("NC", "North Carolina"),
    ("ND", "North Dakota"),
    ("OH", "Ohio"),
    ("OK", "Oklahoma"),
    ("OR", "Oregon"),
    ("PA", "Pennsylvania"),
    ("RI", "Rhode Island"),
    ("SC", "South Carolina"),
    ("SD", "South Dakota"),
    ("TN", "Tennessee"),
    ("TX", "Texas"),
    ("UT", "Utah"),
    ("VT", "Vermont"),
    ("VA", "Virginia"),
    ("WA", "Washington"),
    ("WV", "West Virginia"),
    ("WI", "Wisconsin"),
    ("WY", "Wyoming"),
    ("PR", "Puerto Rico"),
    ("GU", "Guam"),
    ("VI", "U.S. Virgin Islands"),
]
CA_PROVINCES = [
    ("AB", "Alberta"),
    ("BC", "British Columbia"),
    ("MB", "Manitoba"),
    ("NB", "New Brunswick"),
    ("NL", "Newfoundland and Labrador"),
    ("NS", "Nova Scotia"),
    ("NT", "Northwest Territories"),
    ("NU", "Nunavut"),
    ("ON", "Ontario"),
    ("PE", "Prince Edward Island"),
    ("QC", "Quebec"),
    ("SK", "Saskatchewan"),
    ("YT", "Yukon"),
]
MX_STATES = [
    ("AGU", "Aguascalientes"),
    ("BCN", "Baja California"),
    ("BCS", "Baja California Sur"),
    ("CAM", "Campeche"),
    ("CHP", "Chiapas"),
    ("CHH", "Chihuahua"),
    ("CMX", "Ciudad de México"),
    ("COA", "Coahuila"),
    ("COL", "Colima"),
    ("DUR", "Durango"),
    ("GUA", "Guanajuato"),
    ("GRO", "Guerrero"),
    ("HID", "Hidalgo"),
    ("JAL", "Jalisco"),
    ("MEX", "Estado de México"),
    ("MIC", "Michoacán"),
    ("MOR", "Morelos"),
    ("NAY", "Nayarit"),
    ("NLE", "Nuevo León"),
    ("OAX", "Oaxaca"),
    ("PUE", "Puebla"),
    ("QUE", "Querétaro"),
    ("ROO", "Quintana Roo"),
    ("SLP", "San Luis Potosí"),
    ("SIN", "Sinaloa"),
    ("SON", "Sonora"),
    ("TAB", "Tabasco"),
    ("TAM", "Tamaulipas"),
    ("TLA", "Tlaxcala"),
    ("VER", "Veracruz"),
    ("YUC", "Yucatán"),
    ("ZAC", "Zacatecas"),
]
REGIONS = {"US": US_STATES, "CA": CA_PROVINCES, "MX": MX_STATES}
# One list for the form, grouped by country; the value carries the country so the pair is one
# choice.
REGION_OPTIONS = [
    (f"{c}-{code}", f"{name} ({c})") for c, rows in REGIONS.items() for code, name in rows
]


CA_PROVINCES = [
    ("AB", "Alberta"), ("BC", "British Columbia"), ("MB", "Manitoba"), ("NB", "New Brunswick"),
    ("NL", "Newfoundland and Labrador"), ("NS", "Nova Scotia"), ("NT", "Northwest Territories"),
    ("NU", "Nunavut"), ("ON", "Ontario"), ("PE", "Prince Edward Island"), ("QC", "Quebec"),
    ("SK", "Saskatchewan"), ("YT", "Yukon"),
]  # fmt: skip
# Every state and province a vendor's mailing address may name, as one dropdown (0078).
REGIONS = (
    list(US_STATES)
    + CA_PROVINCES
    + [
        (k, f"{v} (Mexico)")
        for k, v in MX_STATES
        if k not in {c for c, _ in US_STATES + CA_PROVINCES}
    ]
)
REGION_CODES = frozenset(k for k, _ in REGIONS)
