"""Fair housing wording checks (decision 0053).

Every word the platform publishes for a community (broadcasts, texts and emails to
residents, the Daily Digest, survey and poll questions, amenity rules and descriptions, the
community description) is read before it goes out. Two outcomes:

- held: the words state a preference, limitation or discrimination that the law forbids
  on its face (42 U.S.C. 3604(c); 24 CFR 100.75; MCL 37.2502(1)(f) and (3)(h)). Nothing is
  sent or saved, the team sees the words and the reason, and the attempt is logged.
- flagged: the words are lawful as written but are ones fair housing reviews look at
  (a "no pets" rule without the assistance-animal sentence, a criminal-record bar). They go
  out, and the Fair Housing screen lists them for review.

The lists are deliberately narrow: words that describe a home, a feature or a place
("family room", "master bedroom", "great view", "wheelchair accessible") are never held
(HUD, Guidance Regarding Advertisements Under 804(c), 9 January 1995, as described in DOJ's
Miami Valley brief). Age-qualified wording ("55 and over") is lawful only at a community
that is age qualified and whose occupancy is verified (24 CFR 100.305 and 100.307), so it is
held anywhere else.

One standard everywhere (Founding Charter §07: the posture does not change at the property
line): the checks apply at every property and in every state, including the source of
income words Michigan forbids even where a property's own state would not.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

HELD, FLAGGED = "held", "flagged"


@dataclass(frozen=True)
class Rule:
    code: str
    severity: str  # HELD or FLAGGED
    pattern: re.Pattern
    basis: str
    why: str
    instead: str
    age_qualified_ok: bool = False  # lawful at a verified 55-and-over community


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    matched: str
    basis: str
    why: str
    instead: str

    def as_dict(self) -> dict:
        return asdict(self)


def _r(code, severity, pattern, basis, why, instead, age_qualified_ok=False) -> Rule:
    return Rule(code, severity, re.compile(pattern, re.I), basis, why, instead, age_qualified_ok)


FHA_C = "42 U.S.C. 3604(c); 24 CFR 100.75"
ELCRA = "MCL 37.2502(1)(f)"
SOI = "MCL 37.2502(3)(h)"
CHILD_WORDS = r"(?:children|kids|minors|youths?|teens|teenagers|toddlers|infants|babies)"
RACE_WORDS = (
    r"(?:whites?|blacks?|caucasians?|hispanics?|latinos?|latinas?|asians?|mexicans?|arabs?|"
    r"africans?|indians?|immigrants?|foreigners?|minorities|refugees)"
)
FAITH_WORDS = (
    r"(?:christians?|catholics?|protestants?|jews|jewish|muslims?|hindus?|buddhists?|"
    r"mormons?|atheists?|sikhs?)"
)
FAITH_ADJ = r"(?:christian|catholic|protestant|jewish|muslim|hindu|buddhist|mormon|sikh)"
SEX_WORDS = (
    r"(?:males?|females?|men|women|ladies|gentlemen|gay|gays|lesbians?|straight|"
    r"transgender|trans|homosexuals?)"
)
AID_WORDS = (
    r"(?:section[ -]?8|vouchers?|housing (?:choice )?vouchers?|hcv|subsid(?:y|ies|ized)|"
    r"housing assistance|welfare|ssi|ssdi|government assistance|public assistance|"
    r"rental assistance)"
)

RULES: tuple[Rule, ...] = (
    # Familial status -----------------------------------------------------------------------
    _r(
        "children_excluded",
        HELD,
        rf"\bno {CHILD_WORDS}\b|\bno famil(?:y|ies)\b|\b(?:child|kid)[- ]free\b|"
        rf"\bnot (?:suitable|ideal|appropriate|safe) for (?:{CHILD_WORDS}|famil(?:y|ies))\b|"
        r"\bno pregnant\b|\bno one under (?:the age of )?1\d\b",
        f"{FHA_C} (familial status); {ELCRA}",
        "It shuts out households with children, which the Fair Housing Act forbids.",
        "Describe the home or the rule itself, for everyone who uses it.",
    ),
    _r(
        "children_supervised",
        HELD,
        rf"\b(?:{CHILD_WORDS}|anyone|persons?|people|those|guests?|swimmers?)\s+(?:who are\s+)?"
        r"(?:under|below|younger than)\s+(?:the age of\s+)?\d{1,2}\b[^.]{0,60}?"
        r"\b(?:adults?|parents?|guardians?|supervis\w*|accompan\w*)\b|"
        rf"\b{CHILD_WORDS}\b[^.]{{0,40}}?\b(?:with|accompanied by|supervised by|"
        r"under the supervision of)\s+(?:an?\s+|their\s+)?(?:adults?|parents?|guardians?)\b",
        f"{FHA_C} (familial status); HUD v. Paradise Gardens (HUD ALJ 1992); "
        "Iniestra v. Cliff Warren Investments (C.D. Cal. 2012)",
        "An age-based supervision rule singles out children; safety and quiet have not "
        "justified one where a rule written for every user would do.",
        "Write the rule for every user, for example: Swimmers who cannot swim stay with a "
        "swimmer who can. No lifeguard on duty.",
    ),
    _r(
        "children_limited",
        HELD,
        r"\b(?:maximum|max\.?|limit(?:ed)? (?:of|to)|no more than|at most) (?:one|1|two|2|three|3) "
        r"(?:child|children|kids)\b|\b(?:adults?|grown-?ups?)[- ]only\b",
        f"{FHA_C} (familial status)",
        "It limits households with children or reserves a place for adults.",
        "Use the occupancy standard in the published screening criteria, counted per bedroom.",
        age_qualified_ok=True,
    ),
    _r(
        "household_preference",
        HELD,
        r"\b(?:singles?|couples?|married couples?|empty[- ]nesters?|retirees?|students?|"
        r"(?:young )?professionals?)[- ]only\b|"
        r"\b(?:perfect|ideal|great|made) for (?:singles?|a single (?:person|professional)|"
        r"couples?|a couple|empty[- ]nesters?|retirees?|young professionals?|students?)\b|"
        r"\b(?:no|not) (?:unmarried|cohabiting) (?:couples?|partners?)\b",
        f"{FHA_C} (familial status); {ELCRA} (marital status, age)",
        "It says which kind of household is wanted, which reads as a preference by "
        "familial status, marital status or age.",
        "Describe the home: its size, its features, its setting.",
    ),
    # Age (Michigan) and housing for older persons ------------------------------------------
    _r(
        "age_qualified",
        HELD,
        r"\b(?:55|62)\s?(?:\+|and (?:over|older|up)|or (?:over|older)|years? (?:and|or) "
        r"(?:over|older))|\bseniors?[- ](?:community|living|housing|only|park)\b|"
        r"\bage[- ](?:restricted|qualified)\b|\bactive adult\b|"
        r"\badult (?:community|living|park|building)\b",
        f"{FHA_C}; 24 CFR 100.305 and 100.307; MCL 37.2503(1)(c)",
        "Age-qualified wording is lawful only at a community that operates as housing for "
        "older persons and has verified that at least 80% of occupied homes have a resident "
        "55 or over, surveyed at least every two years.",
        "Record the age verification on the Fair Housing screen first, or describe the "
        "community without an age.",
        age_qualified_ok=True,
    ),
    _r(
        "age_limit",
        HELD,
        r"\b(?:must be|applicants? must be|residents? must be|only) "
        r"(?:over|under|at least|older than|younger than) \d{2}\b",
        f"{ELCRA} (age); {FHA_C} (familial status)",
        "Michigan protects age in housing; an age floor or ceiling is lawful only as "
        "verified housing for older persons.",
        "Leave age out. Lease signers must be adults under contract law, which needs no statement.",
        age_qualified_ok=True,
    ),
    # Race, color, national origin ----------------------------------------------------------
    _r(
        "race_origin",
        HELD,
        rf"\b{RACE_WORDS}[- ]only\b|\bno {RACE_WORDS}\b|"
        r"\b(?:english|american)[- ](?:speakers?|speaking)[- ]only\b|\benglish only\b|"
        r"\bmust speak (?:fluent |good )?english\b|"
        r"\b(?:us|u\.s\.|american) citizens? only\b|\bno (?:illegals|undocumented)\b",
        f"{FHA_C} (race, color, national origin); {ELCRA}",
        "It states a preference by race, color or national origin, or uses language or "
        "citizenship as a stand-in for national origin.",
        "Remove it. Every applicant is held to the same published criteria.",
    ),
    _r(
        "neighborhood_character",
        FLAGGED,
        r"\b(?:white|black|hispanic|latino|asian|ethnic|integrated|segregated|exclusive|"
        r"restricted)\s+(?:neighborhood|area|community|street|section|enclave)\b|"
        r"\b(?:you|they|he|she) (?:would|will|might|may) (?:not )?(?:fit in|be (?:more )?"
        r"comfortable)\b",
        "42 U.S.C. 3604(a), (c); 24 CFR 100.70(c) (steering)",
        "Words about who lives in an area, or who would fit in, are what steering reviews "
        "look for.",
        "Describe places and features (the trail, the bus stop, the view), not people.",
    ),
    # Religion ------------------------------------------------------------------------------
    _r(
        "religion",
        HELD,
        rf"\b{FAITH_WORDS}[- ]only\b|\bno {FAITH_WORDS}\b|"
        rf"\b{FAITH_ADJ}\s+(?:community|home|environment|family|families|values|"
        r"tenants?|residents?|preferred|neighbors?)\b",
        f"{FHA_C} (religion); {ELCRA}",
        "It states a preference by religion.",
        "Remove it. Events may be announced; the housing is for everyone.",
    ),
    # Sex, sexual orientation, gender identity, marital status ------------------------------
    _r(
        "sex",
        HELD,
        rf"\b{SEX_WORDS}[- ]only\b|\bno {SEX_WORDS}\b|\b(?:ladies|women|men)'?s? (?:swim|hour|"
        r"night|time)s? only\b",
        f"{FHA_C} (sex); {ELCRA} (sex, sexual orientation, gender identity or expression)",
        "It limits housing or a facility by sex, sexual orientation or gender identity.",
        "Open it to every resident.",
    ),
    # Disability ----------------------------------------------------------------------------
    _r(
        "disability",
        HELD,
        r"\bno (?:wheelchairs?|walkers?|mobility scooters?|scooters?|handicapped|disabled|"
        r"mentally ill|service (?:animals?|dogs?)|assistance animals?|support animals?|"
        r"emotional support animals?|esas?)\b|\bable[- ]bodied\b|\bphysically fit\b|"
        r"\bmust be able to (?:walk|climb|see|hear|live independently)\b|"
        r"\bindependent living only\b|\bmust live independently\b|\bnot for (?:the )?"
        r"(?:blind|deaf|disabled|handicapped)\b",
        "42 U.S.C. 3604(c), (f); 24 CFR 100.75, 100.204; MCL 37.1502",
        "It excludes people with disabilities or the animals and aids they need.",
        "Describe the home's features (stairs, a step-free entry) and let each person "
        "decide. Assistance animals are welcome under the law.",
    ),
    _r(
        "no_pets",
        FLAGGED,
        r"\bno (?:pets|animals|dogs|cats)\b",
        "24 CFR 100.204(b)(1); D17 S-07 Pet Policy; D22 Service and Assistance Animals",
        "A no-pets rule is lawful, but it never reaches an assistance animal, and a reader "
        "can take it to.",
        "Add: Assistance animals for people with disabilities are always welcome.",
    ),
    # Source of income (Michigan) -----------------------------------------------------------
    _r(
        "source_of_income",
        HELD,
        rf"\bno {AID_WORDS}\b|\b{AID_WORDS} (?:not accepted|not allowed|need not apply)\b|"
        rf"\b(?:does ?n[o']t|do not|will not|won'?t) accept {AID_WORDS}\b|"
        r"\b(?:employed|employment income|working professionals?) only\b|"
        r"\bmust be (?:employed|working)\b|\bincome from (?:employment|wages|a job) only\b",
        f"{SOI}; D02 Compliance (Source of Income)",
        "It turns people away by how they pay rent. Michigan forbids it for landlords of "
        "five or more units, and the canon forbids it everywhere.",
        "Say what is required (income at the published multiple, counting every lawful "
        "source), not where the money comes from.",
    ),
    # Criminal history ----------------------------------------------------------------------
    _r(
        "criminal_bar",
        FLAGGED,
        r"\bno (?:felons?|felonies|criminals?|criminal (?:records?|history|backgrounds?)|"
        r"ex[- ]?(?:cons?|offenders?))\b",
        "42 U.S.C. 3604(a); HUD OGC Guidance on Criminal Records (4 April 2016)",
        "A blanket bar on criminal history falls hardest on protected groups and ignores "
        "the individual assessment the screening criteria require.",
        "Refer to the published screening criteria: convictions only, a look-back period, "
        "and an individual assessment.",
    ),
)

ASSISTANCE_SENTENCE = re.compile(r"assistance animal|service animal|support animal", re.I)


def _norm(text: str) -> str:
    t = (text or "").replace("’", "'").replace("‘", "'").replace("–", "-")
    return " ".join(t.replace("—", " - ").split())


def check(text: str, *, age_qualified: bool = False) -> list[Finding]:
    """Every finding in `text`, held first. `age_qualified` is true only at a community whose
    housing-for-older-persons status is verified (fairhousing.service.age_status)."""
    t = _norm(text)
    if not t:
        return []
    out: list[Finding] = []
    for rule in RULES:
        m = rule.pattern.search(t)
        if not m:
            continue
        if rule.age_qualified_ok and age_qualified:
            continue
        if rule.code == "no_pets" and ASSISTANCE_SENTENCE.search(t):
            continue
        out.append(
            Finding(rule.code, rule.severity, m.group(0), rule.basis, rule.why, rule.instead)
        )
    out.sort(key=lambda f: f.severity != HELD)
    return out


def held(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == HELD]


def explain(findings: list[Finding]) -> str:
    """The team's words for why something was held: each phrase, why, and what to write."""
    parts = [f"“{f.matched}”: {f.why} {f.instead}" for f in held(findings)]
    return "Held for fair housing. " + " ".join(parts)


# Fields that record a protected characteristic, or a close stand-in for one. A custom field
# with such a name is refused (fairhousing.service.refuse_protected_field), and the schema
# test (tests/test_fair_housing.py) fails if a migration adds such a column outside the
# allowlist there.
PROTECTED_FIELD = re.compile(
    r"(?:^|[_ \-])(?:race|racial|ethnic\w*|color_of_skin|skin|religio\w*|faith|church|"
    r"national_?origin|nationality|ancestry|citizen\w*|immigra\w*|birth_?place|"
    r"primary_?language|native_?language|sex|gender\w*|sexual\w*|orientation|pronoun\w*|"
    r"marital\w*|married|spouse_?status|pregnan\w*|children|child_?count|kids|"
    r"number_?of_?children|famil(?:y|ial)_?status|dob|date_?of_?birth|birth_?date|"
    r"birthday|age|disabilit\w*|handicap\w*|diagnos\w*|medical\w*|ssi|ssdi|"
    r"voucher\w*|section_?8|source_?of_?income|income_?source|subsid\w*|veteran\w*|"
    r"military_?status|height|weight)(?:$|[_ \-])",
    re.I,
)


def protected_field(name: str) -> bool:
    """Whether a field name records a protected characteristic or a stand-in for one."""
    key = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return bool(PROTECTED_FIELD.search(f"_{key}_"))
