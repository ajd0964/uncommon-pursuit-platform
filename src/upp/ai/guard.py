"""What never reaches a model, and what goes straight to a person (decision 0054).

- Protected traits and their proxies: fields naming a characteristic fair housing law
  protects, or standing in for one, are dropped from any context before a call, whatever
  feature asks. One list at every property (Founding Charter §07): the Fair Housing Act,
  Michigan's Elliott-Larsen Civil Rights Act (MCL 37.2502, as amended by 2024 PA 180) and
  the proxies the fair housing audit names (FairHousingAuditMemo 2026-12-08 v01: age or
  birth date, language, accent or voice, source of income including SSI, SSDI, vouchers
  and subsidies, household composition, marital status, photos of people, zip code).
  Names are never sent at all (the pseudonymizer). A field the fair housing module's own
  test names (upp.fairhousing.wording.protected_field) is dropped too, so the two lists
  cannot drift apart. Every draft then passes that module's wording guard before a person
  sees it (upp.ai.service).
- Sensitive moments: words that mean safety, health, an accommodation, a complaint of
  discrimination or the law send the matter to a person with no draft at all. AI does not
  write the first reply to these (AI Strategy Register A36; D02 §06, §23)."""

from __future__ import annotations

import re

from upp.fairhousing.wording import protected_field

PROTECTED_FIELDS = frozenset(
    {
        "race",
        "color",
        "religion",
        "sex",
        "gender",
        "gender_identity",
        "sexual_orientation",
        "national_origin",
        "ethnicity",
        "ancestry",
        "citizenship",
        "immigration_status",
        "familial_status",
        "children",
        "pregnancy",
        "disability",
        "handicap",
        "medical",
        "health",
        "age",
        "birth_date",
        "date_of_birth",
        "marital_status",
        "source_of_income",
        "military_status",
        "veteran_status",
        "height",
        "weight",
        "gender_expression",
        "language",
        "primary_language",
        "spoken_language",
        "accent",
        "voice",
        "ssi",
        "ssdi",
        "voucher",
        "housing_voucher",
        "subsidy",
        "household_composition",
        "household_ages",
        "number_of_children",
        "photo",
        "zip",
        "zip_code",
        "postal_code",
    }
)

# Topic, then the words that raise it. Matched on whole words, case ignored.
ESCALATE: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Safety",
        (
            "gas",
            "smell of gas",
            "fire",
            "smoke",
            "carbon monoxide",
            "co alarm",
            "sparking",
            "electrocuted",
            "flood",
            "flooding",
            "sewage",
            "collapse",
            "emergency",
            "911",
        ),
    ),
    (
        "Health",
        (
            "mold",
            "mould",
            "injury",
            "injured",
            "hurt",
            "hospital",
            "ambulance",
            "bleeding",
            "lead paint",
            "asbestos",
        ),
    ),
    (
        "Accommodation",
        (
            "accommodation",
            "reasonable accommodation",
            "modification",
            "service animal",
            "assistance animal",
            "emotional support",
            "wheelchair",
            "disability",
            "disabled",
        ),
    ),
    (
        "Fair Housing",
        (
            "discrimination",
            "discriminate",
            "discriminated",
            "harassment",
            "harassed",
            "racist",
            "fair housing",
            "hud complaint",
        ),
    ),
    ("Legal", ("attorney", "lawyer", "lawsuit", "sue", "court", "eviction", "subpoena", "police")),
    (
        "Welfare",
        ("suicide", "kill myself", "abuse", "abused", "domestic violence", "unsafe at home"),
    ),
)

_PATTERNS = [
    (
        topic,
        re.compile(
            r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.IGNORECASE
        ),
    )
    for topic, words in ESCALATE
]


def clean_context(context: dict) -> tuple[dict, list[str]]:
    """The context with every protected-trait field removed, and the fields removed."""
    kept, dropped = {}, []
    for key, value in context.items():
        norm = re.sub(r"[^a-z]+", "_", key.casefold()).strip("_")
        if (
            norm in PROTECTED_FIELDS
            or any(norm.endswith("_" + f) for f in PROTECTED_FIELDS)
            or protected_field(key)
        ):
            dropped.append(key)
        else:
            kept[key] = value
    return kept, dropped


def escalation(text: str) -> str | None:
    """The first sensitive topic the text raises, or None."""
    for topic, pattern in _PATTERNS:
        if pattern.search(text or ""):
            return topic
    return None
