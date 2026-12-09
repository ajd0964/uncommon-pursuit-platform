"""What the Experience Delivery page shows, as locators into the canon (decision 0063).

Nothing in this module is canon text. Each concept names where its words live (document,
section, heading) and the page reads them from the loaded current version. If the current
version no longer carries that heading, the page says the passage was not found and shows
no words of its own: the canon's own words, never a paraphrase.

Traces link a concept to the catalog features that deliver it. Each trace names the canon
passage that makes the link (its `basis`), so a reader can open the reason in the canon's
words. Traces are the platform's reading of the canon and are held for the owner's veto
like every other ruling."""

from __future__ import annotations

from dataclasses import dataclass

from upp.access.catalog import BY_KEY

D01 = "D01_OurConviction"
D02 = "D02_UncommonPursuitPlaybook"
D04 = "D04_ResidentExperience"
D05 = "D05_GraciousDeparture"


@dataclass(frozen=True)
class Locator:
    doc_key: str
    section: str | None
    heading: str | None  # None with a section: the section's opening passages
    sentence: str | None = None  # take only the sentence that starts with these words


@dataclass(frozen=True)
class Concept:
    key: str
    number: int
    name: str  # the canon's own name for it, as the heading is written
    words: Locator
    practice: Locator | None = None


# The Credo (D02 §02, the content of the Credo Card). Standard names are the panel headings.
PURPOSE = Locator(D02, "02", "Our Purpose")
PROMISE = Locator(D02, "02", "Our Promise")
AFFIRMATION = Locator(D02, "02", "Credo Card — Panel 4: Back: Daily Affirmation")
DEFINITION = Locator(D01, None, None)  # Our Conviction, the whole declaration

_PRACTICE = "The Standards in Practice"
STANDARDS: tuple[Concept, ...] = tuple(
    Concept(
        f"standard.{n}",
        n,
        name,
        Locator(D02, "02", name),
        Locator(D02, "02", _PRACTICE, f"{name} — S{n} "),
    )
    for n, name in enumerate(
        (
            "The Person Comes First",
            "Notice, Recognize, Respect",
            "This Place Runs Like a Clock",
            "Intention Over Default",
            "Own It Completely",
            "Make It Home",
            "Create a Mutual Impression",
        ),
        start=1,
    )
)

# The Five Emotional Signatures (D02 §21), in the canonical listing order.
SIGNATURES: tuple[Concept, ...] = tuple(
    Concept(f"signature.{n}", n, name, Locator(D02, "21", name))
    for n, name in enumerate(
        (
            "Feels Like Home",
            "They Know Me Here",
            "I Trust These People",
            "This Place Runs Like a Clock",
            "The Standard Is Alive",
        ),
        start=1,
    )
)


@dataclass(frozen=True)
class Audience:
    key: str
    name: str
    door: str  # the catalog door whose features serve this audience
    documents: tuple[str, ...]  # the canon documents that govern this audience's experience
    feelings: tuple[Locator, ...]  # the sentences of Our Conviction that name this audience
    gap: str = ""  # the platform's statement when no canon document governs the audience


def _d01(start: str) -> Locator:
    return Locator(D01, None, None, start)


# The six audiences the platform is designed for (owner's direction, 2026-12-04).
AUDIENCES: tuple[Audience, ...] = (
    Audience(
        "resident",
        "Resident",
        "resident",
        ("D03_WelcomeHome", D04, D05),
        (
            _d01("Before a word is spoken, the prospect knows"),
            _d01("The resident stops noticing what works"),
            _d01("The person who leaves carries this organization"),
        ),
    ),
    Audience(
        "guest",
        "Guest",
        "guest",
        (),
        (),
        "No canon document at the Artifacts root governs the hotel guest's experience. The "
        "proposed Guest Experience document (D25) is held for counsel and is not canon, so "
        "nothing from it is shown here.",
    ),
    Audience(
        "team",
        "Team Member",
        "team",
        (
            "D08_UncommonHire",
            "D09_TrainingCurriculum",
            "D10_LeadershipDevelopmentGuide",
            "D11_GraciousFarewell",
        ),
        (_d01("The team member who delivers this standard"),),
    ),
    Audience(
        "owner",
        "Owner",
        "owner",
        (),
        (),
        "No canon document at the Artifacts root governs the experience of an owner whose "
        "property we manage. D06 governs investors and the Principal.",
    ),
    Audience(
        "investor",
        "Investor",
        "investor",
        ("D06_InvestorExperience",),
        (_d01("The investor is a partner"),),
    ),
    Audience(
        "vendor",
        "Vendor",
        "vendor",
        ("D07_VendorPartnerExperience",),
        (_d01("The vendor is a craftsman"),),
    ),
)

# Team-door features that serve the team member's own experience (D08 to D11).
TEAM_MEMBER_FEATURES = ("admin.people", "service.lineup")


@dataclass(frozen=True)
class Trace:
    concept: str
    feature: str
    basis: Locator


def _t(concept, basis, *features):
    return tuple(Trace(concept, f, basis) for f in features)


_P = Locator(D02, "02", _PRACTICE)
_S06 = Locator(D02, "06", None)

TRACES: tuple[Trace, ...] = (
    # Standards: the "In practice" sentence of D02 §02 names the act each feature carries.
    *_t("standard.1", _P, "service.field", "service.requests"),
    *_t("standard.1", Locator(D02, "08", None), "service.incidents"),
    *_t("standard.2", _P, "service.lineup"),
    *_t("standard.2", Locator(D04, "03", None), "ai.copilot", "residents.timeline"),
    *_t("standard.3", _P, "service.requests"),
    *_t("standard.3", _S06, "service.preventive", "service.assignment"),
    *_t("standard.4", Locator(D02, "02", "Intention Over Default"), "portfolio.benchmarks"),
    *_t("standard.5", _P, "service.requests"),
    *_t("standard.5", _S06, "service.recovery"),
    *_t("standard.6", _P, "leasing.moves", "service.punch"),
    *_t("standard.7", _P, "service.lineup"),
    # Signatures: what D02 §21 says each is evidenced or measured through.
    *_t("signature.1", Locator(D02, "21", "Feels Like Home"), "leasing.renewals"),
    *_t("signature.1", Locator(D04, "10", None), "leasing.renewals"),
    *_t(
        "signature.2",
        Locator(D02, "21", "They Know Me Here"),
        "residents.timeline",
        "ai.copilot",
        "vendor.work",
    ),  # fmt: skip
    *_t(
        "signature.3",
        Locator(D02, "21", "I Trust These People"),
        "acct.deposits",
        "service.recovery",
        "investor.reports",
    ),  # fmt: skip
    *_t(
        "signature.4",
        Locator(D02, "21", "This Place Runs Like a Clock"),
        "service.requests",
        "service.preventive",
        "investor.reports",
        "vendor.work",
    ),  # fmt: skip
    *_t("signature.5", Locator(D02, "21", "The Standard Is Alive"), "service.lineup"),
)


def traces_for(concept: str) -> list[Trace]:
    seen, out = set(), []
    for t in TRACES:
        if t.concept == concept and t.feature not in seen:
            seen.add(t.feature)
            out.append(t)
    return out


def check() -> list[str]:
    """Every trace names a catalog feature and a concept the page shows."""
    keys = {c.key for c in STANDARDS + SIGNATURES}
    problems = [f"{t.concept} -> {t.feature}: no such feature" for t in TRACES
                if t.feature not in BY_KEY]  # fmt: skip
    problems += [f"{t.concept}: no such concept" for t in TRACES if t.concept not in keys]
    problems += [f"{a.key}: no such feature {f}" for a in AUDIENCES if a.key == "team"
                 for f in TEAM_MEMBER_FEATURES if f not in BY_KEY]  # fmt: skip
    return problems
