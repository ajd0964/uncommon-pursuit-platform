"""The metrics the platform benchmarks (decision 0043), each defined the way the platform
measures it, so a published figure is loaded against the same definition, and the
improvement actions offered when a property trails its benchmark.

An action names a canon standard only where the platform holds that standard as data
(governance.standard); the citation is checked against the record before it is shown.
Every action is advisory: a person decides, and the decision is recorded.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ALL_CLASSES = ("manufactured_housing", "multifamily", "mixed_use", "hospitality")
RESIDENTIAL = ("manufactured_housing", "multifamily", "mixed_use")
CLASS_WORDS = {
    "manufactured_housing": "Manufactured housing",
    "multifamily": "Multifamily",
    "mixed_use": "Mixed use",
    "hospitality": "Hospitality",
    "all": "All classes",
}
SIZE_BANDS = (
    ("any", "Any size", 0, 10**9),
    ("under_100", "Under 100 units", 0, 99),
    ("100_299", "100 to 299 units", 100, 299),
    ("300_plus", "300 units or more", 300, 10**9),
)
SIZE_WORDS = {k: w for k, w, _, _ in SIZE_BANDS}
STATISTICS = (
    ("median", "Median"),
    ("mean", "Mean"),
    ("top_quartile", "Top quartile"),
    ("bottom_quartile", "Bottom quartile"),
)
STATISTIC_WORDS = dict(STATISTICS)
CONFIDENCE = (
    ("confirmed", "Confirmed", "Read from the source document"),
    ("reported", "Reported", "Taken from a secondhand account of the source"),
    ("derived", "Derived", "Computed by the platform from its own records"),
    ("synthetic", "Synthetic", "Demonstration figure, not a market fact"),
)
CONFIDENCE_WORDS = {k: w for k, w, _ in CONFIDENCE}


@dataclass(frozen=True)
class Action:
    key: str
    title: str
    why: str
    canon: tuple[str, str] | None = None  # (document, section), checked against the record


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str  # pct, usd_month, usd_year, hours, rating
    better: str  # higher or lower
    group: str
    definition: str
    classes: tuple[str, ...] = RESIDENTIAL
    actions: tuple[Action, ...] = field(default_factory=tuple)


OPEX_LINES = (
    ("payroll", "Payroll", ("payroll", "salar", "wage", "benefit", "workers comp")),
    ("management", "Management Fee", ("management fee", "mgmt fee", "management")),
    ("repairs", "Repairs and Maintenance", ("repair", "maint", "make ready", "turnover")),
    (
        "utilities",
        "Utilities",
        ("utilit", "electric", "water", "sewer", "gas", "trash", "refuse"),
    ),  # fmt: skip
    ("insurance", "Insurance", ("insur",)),
    ("taxes", "Real Estate Taxes", ("tax",)),
    ("marketing", "Marketing", ("marketing", "advertis")),
    (
        "contract",
        "Contract Services",
        ("contract", "landscap", "snow", "pest", "security", "cleaning"),
    ),  # fmt: skip
    (
        "administrative",
        "Administrative",
        ("admin", "office", "legal", "accounting", "professional", "bank", "software", "telephone"),
    ),  # fmt: skip
)
OPEX_LINE_WORDS = {k: w for k, w, _ in OPEX_LINES} | {"other": "Other Operating"}


def opex_line(account_name: str) -> str:
    """The benchmark line an operating expense account falls under, by its name. Accounts
    no keyword matches are counted under Other and still count toward total opex."""
    name = account_name.lower()
    for key, _, words in OPEX_LINES:
        if any(w in name for w in words):
            return key
    return "other"


_LINE_ACTIONS = {
    "payroll": Action(
        "opex.payroll.staffing",
        "Review Staffing Against Sites Per Team Member",
        "Compare sites per team member with the benchmark set; share roles such as leasing "
        "or maintenance across nearby communities before adding hours.",
    ),
    "management": Action(
        "opex.management.basis",
        "Check the Management Fee Basis",
        "Confirm the fee is charged on the basis the management agreement sets (collected "
        "income, not billed) and at its rate.",
    ),
    "repairs": Action(
        "opex.repairs.preventive",
        "Move Reactive Repairs to Preventive Schedules",
        "Put recurring failures (water lines, roads, common systems) on preventive schedules "
        "and bid repeat repair work instead of calling it in.",
    ),
    "utilities": Action(
        "opex.utilities.audit",
        "Audit Water and Sewer and Bill Back Where the Lease Allows",
        "Read the master meters against billed usage for leaks; where the lease permits, "
        "submeter or bill back utilities.",
    ),
    "insurance": Action(
        "opex.insurance.rebid",
        "Rebid the Policy and Review Deductibles at Renewal",
        "Market the property policy at renewal, test higher deductibles, and price placing "
        "the portfolio together.",
    ),
    "taxes": Action(
        "opex.taxes.appeal",
        "Review the Assessment and Appeal Where It Runs Above Value",
        "Compare the assessed value with the property's market value and file an appeal "
        "where the assessment is high, within the appeal window.",
    ),
    "marketing": Action(
        "opex.marketing.channels",
        "Measure Cost Per Move-In by Channel",
        "Keep the channels that produce move-ins and cut those that produce none.",
    ),
    "contract": Action(
        "opex.contract.rebid",
        "Rebid Contract Services Across the Portfolio",
        "Bid landscaping, snow, pest and security together across nearby properties.",
    ),
    "administrative": Action(
        "opex.administrative.consolidate",
        "Consolidate Office, Software and Professional Contracts",
        "Move each property's separate contracts onto portfolio agreements.",
    ),
    "other": Action(
        "opex.other.review",
        "Review Each Uncategorized Expense Line",
        "Open the operating statement and place each line under a benchmark line, so the "
        "comparison reads on the same terms.",
    ),
}

METRICS: tuple[Metric, ...] = (
    Metric(
        "occupancy",
        "Occupancy",
        "pct",
        "higher",
        "Occupancy and Leasing",
        "Occupied units or home sites as a share of all units, physical, today.",
        ALL_CLASSES,
        (
            Action(
                "occupancy.open_sites_plan",
                "Give Every Open Site an Owner, a Plan and a Date",
                "Work the vacant list weekly: each open site gets a named owner, a plan (home "
                "placement, home sale or rental home) and a target move-in date.",
            ),
            Action(
                "occupancy.lead_follow_up",
                "Follow Up Every Lead Within One Business Day",
                "Track lead to tour to move-in conversion and close the gap at the step "
                "where prospects are lost.",
            ),
            Action(
                "occupancy.price_check",
                "Check Pricing Against the Comp Set Before Discounting",
                "Read the Market tab first: if our rent is at or below market, the gap is "
                "product or follow-up, not price.",
            ),
        ),
    ),
    Metric(
        "avg_rent",
        "Average Rent",
        "usd_month",
        "higher",
        "Occupancy and Leasing",
        "Average monthly base rent (home site or apartment rent) on current leases, "
        "without fees or home rent.",
        RESIDENTIAL,
        (
            Action(
                "rent.renewal_review",
                "Review Rent at Each Renewal Against the Comp Set",
                "Bring below-market rents toward market in measured steps at renewal, "
                "within the lease and the law, with the notice each requires.",
            ),
            Action(
                "rent.premiums",
                "Price Premium Sites Separately",
                "Set premiums for larger, corner or amenity-facing sites instead of one rent "
                "for every site.",
            ),
        ),
    ),
    Metric(
        "noi_margin",
        "NOI Margin",
        "pct",
        "higher",
        "Financial",
        "Net operating income as a share of operating revenue, trailing twelve months, "
        "accrual, from the journal.",
        ALL_CLASSES,
        (
            Action(
                "noi.expense_lines",
                "Work the Expense Lines That Run Above Benchmark",
                "Start with the largest dollar gaps in Opex Per Unit below; each line names "
                "its own action.",
            ),
            Action(
                "noi.other_income",
                "Review Other Income the Lease Already Allows",
                "Utility bill-backs, late fees as the lease sets them, storage and amenity "
                "fees: confirm each is billed where the lease provides for it.",
            ),
        ),
    ),
    Metric(
        "opex_per_unit",
        "Opex Per Unit",
        "usd_year",
        "lower",
        "Financial",
        "Operating expense per unit or home site, trailing twelve months, before debt "
        "service, capital and depreciation.",
        ALL_CLASSES,
        (_LINE_ACTIONS["other"],),
    ),
    *(
        Metric(
            f"opex_{key}",
            f"Opex Per Unit · {words}",
            "usd_year",
            "lower",
            "Financial",
            f"{words} expense per unit or home site, trailing twelve months, from the "
            "accounts whose names place them on this line.",
            ALL_CLASSES,
            (_LINE_ACTIONS[key],),
        )
        for key, words in OPEX_LINE_WORDS.items()
    ),
    Metric(
        "turnover",
        "Turnover",
        "pct",
        "lower",
        "Occupancy and Leasing",
        "Leases ended in the last twelve months as a share of units.",
        RESIDENTIAL,
        (
            Action(
                "turnover.renewal_calls",
                "Call Every Household 90 Days Before Lease End",
                "Ask what would keep them, and record the reason at every move-out.",
            ),
            Action(
                "turnover.reasons",
                "Read Move-Out Reasons for Service Causes",
                "Where service or condition is the reason, fix the cause at the community, "
                "not only for the next resident.",
            ),
        ),
    ),
    Metric(
        "delinquency",
        "Delinquency",
        "pct",
        "lower",
        "Receivables",
        "What households owe today as a share of one month's scheduled charges.",
        RESIDENTIAL,
        (
            Action(
                "delinquency.promise_to_pay",
                "Offer a Promise to Pay to Every Household Past Due",
                "Record the promised date on the household and follow up that day.",
            ),
            Action(
                "delinquency.reminders",
                "Send Reminders on Schedule and the Lease's Notices on Time",
                "A reminder before the due date and on the first day late, then each notice "
                "the lease and the law allow, on its day.",
            ),
        ),
    ),
    Metric(
        "response_hours",
        "Response Time",
        "hours",
        "lower",
        "Service",
        "Median hours from a request being reported to the first response, last twelve months.",
        ALL_CLASSES,
        (
            Action(
                "service.clock",
                "Answer Every Request Within Its Category's Clock",
                "The Response Clock report shows which categories run late; staff and "
                "on-call cover to those first.",
                ("D02", "§06"),
            ),
            Action(
                "service.on_call",
                "Set On-Call Cover for After-Hours Requests",
                "One named team member each night and weekend, shown on the field phone.",
                ("D02", "§06"),
            ),
        ),
    ),
    Metric(
        "review_rating",
        "Review Rating",
        "rating",
        "higher",
        "Reputation",
        "Online rating out of 5, weighted by review count, from ratings observed in the "
        "last 90 days.",
        ALL_CLASSES,
        (
            Action(
                "reviews.reply",
                "Reply to Every Online Review, Low Ratings First",
                "The Reviews tab lists those waiting for a reply.",
            ),
            Action(
                "reviews.invite",
                "Invite Residents to Review After a Resolved Request",
                "Ask when the experience is fresh and the outcome was good.",
            ),
        ),
    ),
    Metric(
        "adr",
        "Average Daily Rate",
        "usd_month",
        "higher",
        "Hospitality",
        "Rooms revenue divided by rooms sold.",
        ("hospitality",),
    ),
    Metric(
        "revpar",
        "RevPAR",
        "usd_month",
        "higher",
        "Hospitality",
        "Rooms revenue divided by rooms available.",
        ("hospitality",),
    ),
)
BY_KEY = {m.key: m for m in METRICS}
GROUPS = ("Occupancy and Leasing", "Financial", "Receivables", "Service", "Reputation",
          "Hospitality")  # fmt: skip


def size_band(units: int | None) -> str:
    for key, _, lo, hi in SIZE_BANDS[1:]:
        if units is not None and lo <= units <= hi:
            return key
    return "any"
