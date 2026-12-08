"""The standard survey set (decision 0039): what each survey asks, when it goes, and the
canon each choice traces to. Read from the renderings at the Artifacts root on 2026-12-08:
D02 v157, D03 v94, D04 v92, D12 v87, D13 v85, D16 v80; guest questions from the Guest
Experience draft held for counsel (PROPOSED D25 v05), used as design input.

The questions ask about the Seven Standards in the words a resident would use. Each names
the Standard it asks about and the Emotional Signature its answers are evidence for. No
signature is scored: D02 §21, "These are not survey items. They are the cumulative outcome
of every system ... measured qualitatively through observation, conversation, feedback
themes, and the stories people tell." The results read the words beside the figures, as
the Quarterly Review reads Resident Voice "verbatim ... not summarized" (D02 §21).
"""

from __future__ import annotations

from dataclasses import dataclass, field

KINDS = (
    ("move_in", "After Move-In"),
    ("service", "After a Service Request"),
    ("renewal", "Before Renewal"),
    ("pulse", "Quarterly Resident Survey"),
    ("annual", "Annual Resident Survey"),
    ("stay", "After a Guest Stay"),
    ("custom", "Survey of Your Own"),
)
KIND_WORDS = dict(KINDS)

QUESTION_KINDS = (
    ("nps", "Likely to recommend, 0 to 10"),
    ("csat", "Rating, 1 to 5"),
    ("confirm", "Yes or no"),
    ("choice", "Choose one"),
    ("text", "In their own words"),
)
QUESTION_WORDS = dict(QUESTION_KINDS)

# The Seven Standards, as the Credo Card names them (D02 §02).
STANDARDS = (
    (1, "The Person Comes First"),
    (2, "Notice, Recognize, Respect"),
    (3, "This Place Runs Like a Clock"),
    (4, "Intention Over Default"),
    (5, "Own It Completely"),
    (6, "Make It Home"),
    (7, "Create a Mutual Impression"),
)
STANDARD_WORDS = dict(STANDARDS)

# The Five Emotional Signatures, in their canonical listing order (D02 §21).
SIGNATURES = (
    ("home", "Feels Like Home"),
    ("know_me", "They Know Me Here"),
    ("trust", "I Trust These People"),
    ("clock", "This Place Runs Like a Clock"),
    ("alive", "The Standard Is Alive"),
)
SIGNATURE_WORDS = dict(SIGNATURES)

# When each triggered survey goes, held as rulings for the owner's veto (decision 0039).
MOVE_IN_DAY = 5  # D12 §04: "Post-move-in satisfaction (Day 5 check-in)"
MOVE_IN_LAST_DAY = 30  # a move-in survey is not sent after the first month
SERVICE_WITHIN_HOURS = 48  # D16 §07: "Satisfaction follow-up within 48 hours"
RENEWAL_DAYS_BEFORE = 120  # D04 §10: renewal preparation, 120 days before expiration
RENEWAL_LAST_DAY = 90  # ... and before the Renewal Conversation at 90 days
PULSE_FROM_MONTH = 2  # quarterly survey from the quarter's second month
ANNUAL_QUARTER = 1  # D02 §25: the Q1 calendar carries the "NPS survey"
STAY_AFTER_HOURS = 48  # PROPOSED D25 §13: the 24-hour note of thanks is never bundled
OPEN_DAYS = 14  # a link stays open this long
OPEN_DAYS_SERVICE = 7
GAP_DAYS = 14  # no more than one survey to a person in this many days ...
GAP_DAYS_SERVICE = 7  # ... except a service follow-up, which waits only this long
NEW_RESIDENT_DAYS = 30  # the quarterly survey skips anyone here less than a month


@dataclass(frozen=True)
class Q:
    kind: str
    prompt: str
    standard: int | None = None
    signature: str | None = None
    hint: str | None = None
    choices: tuple[str, ...] | None = None
    required: bool = True


@dataclass(frozen=True)
class Standard:
    kind: str
    name: str
    intro: str
    trace: str
    questions: tuple[Q, ...] = field(default_factory=tuple)
    audience: str = "resident"


RECOMMEND = "How likely are you to recommend {community} to a friend or family member?"

STANDARD_SURVEYS: tuple[Standard, ...] = (
    Standard(
        "move_in",
        "Your First Days Home",
        "A few questions about your first days with us. It takes about two minutes, and "
        "your answers go straight to the community team.",
        "D12 §04 Post-move-in satisfaction, Day 5; D03 Welcome Home",
        (
            Q("confirm", "Was everything in your home ready, as we promised it would be?",
              3, "clock"),
            Q("csat", "How was your move-in day?", 1, "home"),
            Q("confirm", "Did we remember what you told us before you arrived?", 2, "know_me"),
            Q("text", "Is there anything we have not yet taken care of?", 5, "trust",
              required=False),
            Q("text", "What would make this feel more like home?", 6, "home", required=False),
        ),
    ),
    Standard(
        "service",
        "Your Service Request",
        "We'd like to know how we did. Two minutes at most.",
        "D16 §07 satisfaction follow-up within 48 hours; D02 §25 maintenance satisfaction "
        "surveys; D02 §06 Recovery Sequence step 5",
        (
            Q("confirm", "Is it resolved to your satisfaction?", 5, "trust"),
            Q("csat", "How much care did we take in your home?", 1, "trust",
              hint="Craft with care, not only the repair."),
            Q("confirm", "Did we arrive when we said we would?", 3, "clock"),
            Q("text", "Anything else you'd like us to know?", None, None, required=False),
        ),
    ),
    Standard(
        "renewal",
        "Before We Talk About Your Renewal",
        "Before we sit down together about your renewal, we want anything outstanding taken "
        "care of. Tell us here.",
        "D04 §10 renewal preparation at 120 days: outstanding concerns identified and "
        "service recovery completed before the Renewal Conversation",
        (
            Q("nps", RECOMMEND, None, "home"),
            Q("confirm", "Is everything in your home and the community in good order?",
              3, "clock"),
            Q("text", "If anything is outstanding, tell us and we will take care of it "
              "before we talk.", 5, "trust", required=False),
            Q("text", "What has made this place home for you this year?", 6, "home",
              required=False),
        ),
    ),
    Standard(
        "pulse",
        "Quarterly Resident Survey",
        "Each quarter we ask every household how we are doing. Your answers shape what we "
        "do next, including the events on the calendar.",
        "D04 §07 the Quarterly Resident Survey shapes the programming calendar; D12 §03 "
        "Net Promoter Score, quarterly",
        (
            Q("nps", RECOMMEND, None, "home"),
            Q("csat", "How well is the community cared for?", 3, "clock"),
            Q("csat", "How well do we keep you informed?", 3, "clock"),
            Q("choice", "Which would you most like to see on next season's calendar?",
              None, None,
              choices=("Seasonal gatherings", "Family events", "Classes and workshops",
                       "Outdoor activities", "Local causes and volunteering"),
              required=False),
            Q("text", "What is one thing we could do better?", 4, None, required=False),
        ),
    ),
    Standard(
        "annual",
        "Annual Resident Survey",
        "Once a year we ask a little more. About five minutes. Thank you for telling us the "
        "truth; it is how we get better.",
        "D02 §25 Q1 calendar, NPS survey; D04 §15 The Standard Is Alive: a resident, asked "
        "what makes the place different, names a person",
        (
            Q("nps", RECOMMEND, None, "home"),
            Q("csat", "How would you rate living here overall?", 6, "home"),
            Q("csat", "How would you rate the care of your home and home site?", 3, "clock"),
            Q("csat", "How quickly do we answer when you need us?", 3, "clock"),
            Q("confirm", "When you raise a concern, do we follow through?", 5, "trust"),
            Q("confirm", "Does the team know you by name?", 2, "know_me"),
            Q("text", "What, if anything, makes this place different?", None, "alive",
              required=False),
            Q("text", "Who on our team has made a difference for you?", 2, "alive",
              required=False),
        ),
    ),
    Standard(
        "stay",
        "Your Stay",
        "Thank you for staying with us. A few questions about your stay, two minutes at "
        "most.",
        "PROPOSED D25 §15 signatures and advocacy score; §13 the note of thanks is never "
        "bundled with a survey",
        (
            Q("confirm", "Was your room ready at the hour we promised?", 3, "clock"),
            Q("confirm", "Was every price and charge exactly what we said it would be?",
              5, "trust"),
            Q("csat", "How was your stay?", 6, "home"),
            Q("nps", RECOMMEND, None, "home"),
            Q("text", "What would make your next stay feel more like home?", 6, "home",
              required=False),
        ),
        audience="guest",
    ),
)  # fmt: skip
STANDARD_BY_KIND = {s.kind: s for s in STANDARD_SURVEYS}
