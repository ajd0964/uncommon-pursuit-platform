"""Every kind of notification the platform sends (decision 0079), as data.

A kind names its category, its priority, the channels it takes by default on each door, and
the Register text it is written in (D16 v80 Rule 5 and the Register-Compliant Example
table; D15 v80 maintenance standards). Each traces to the canon passage or register row
that asks for it. A kind not listed here cannot be emitted: every notification template is
a named, reviewable text approved before activation (D16 Review and Approval Authority:
"Push notification templates · General Manager · Yes, before activation").

Text is written for `gettext` so a resident who chose Spanish reads Spanish once the
translators approve the draft (decision 0068); the English is the source.
"""

from __future__ import annotations

from dataclasses import dataclass

CHANNELS = ("email", "sms", "push")
CHANNEL_WORDS = {"email": "Email", "sms": "Text", "push": "Push"}

# Categories a person may switch per channel, in the order the settings page shows them,
# with the sentence that explains each.
CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("service", "Service", "Requests you made or that need you, and their progress."),
    ("account", "Account", "Payments received, leases sent and signed."),
    ("packages", "Packages And Visitors", "A package or a visitor waiting for you."),
    ("bookings", "Bookings", "Amenity reservations confirmed or changed."),
    ("community", "Community", "Broadcasts from your community and the Daily Digest."),
    ("approvals", "Approvals", "Invoices, payment requests and close tasks waiting for you."),
    ("steward", "Steward", "A draft from the AI Steward is ready for your review."),
    ("compliance", "Compliance", "An accommodation request or a fair housing matter."),
)
# Nobody can switch these off, and they ignore quiet hours and the summary.
LOCKED: tuple[tuple[str, str, str], ...] = (
    ("security", "Security", "Sign-ins, password changes and locks on your account."),
    ("emergency", "Emergency", "Safety information from your community (D13)."),
)
CATEGORY_WORDS = {k: name for k, name, _ in CATEGORIES + LOCKED}
PRIORITIES = ("urgent", "normal", "quiet")


@dataclass(frozen=True)
class Kind:
    key: str
    category: str
    title: str  # Register text with {placeholders}; the inbox line
    body: str  # Register text; the fuller sentence, also the email or text body
    trace: str  # the canon passage or register function it answers
    priority: str = "normal"
    # Default outside channels by door before the person chooses. In-app is always on.
    resident: tuple[str, ...] = ()
    team: tuple[str, ...] = ()
    vendor: tuple[str, ...] = ()
    purpose: str = "account"  # the comms purpose the email or text is sent under


def _k(key, category, title, body, trace, priority="normal", *, resident=(), team=(),
       vendor=(), purpose="account"):  # fmt: skip
    return Kind(key, category, title, body, trace, priority, resident, team, vendor, purpose)


KINDS: tuple[Kind, ...] = (
    # Service -------------------------------------------------------------------------------
    _k(
        "service.received",
        "service",
        "We have your request about {summary}",
        "{name}, thank you. We have your request about {summary} and {owner} owns it from "
        "here. You will hear from us by {due}.",
        "D02 §06 response clock; D16 Rule 5",
        resident=("push", "sms"),
    ),
    _k(
        "service.responded",
        "service",
        "An update on {summary}",
        "{name}, an update on {summary}: {note}",
        "D16 Register table, maintenance scheduled; D15 maintenance standards",
        resident=("push", "sms"),
    ),
    _k(
        "service.resolved",
        "service",
        "All set: {summary}",
        "All set, {name}. {note} If you notice anything at all, please reach out to the "
        "office directly.",
        "D16 Register table, maintenance complete",
        resident=("push", "sms"),
    ),
    _k(
        "service.new_at_property",
        "service",
        "New request: {summary}",
        "{household} asked for help with {summary}. The response clock runs to {due}.",
        "D02 §06; F04.01",
        team=("push",),
    ),
    _k(
        "service.assigned",
        "service",
        "Assigned to you: {summary}",
        "{summary} at {site} is yours. {household} is expecting to hear by {due}.",
        "F04.03 assignment; D04 §06",
        team=("push",),
    ),
    # Account -------------------------------------------------------------------------------
    _k(
        "account.payment_received",
        "account",
        "Thank you, your payment of {amount} is received",
        "{name}, your payment of {amount} reached your account today. Thank you.",
        "F05.03 receipts; D16 I Trust These People",
        resident=("email",),
    ),
    _k(
        "account.lease_sent",
        "account",
        "Your lease is ready to sign",
        "{name}, your lease is ready. You can read and sign it from your phone whenever "
        "suits you; nothing is final until you do.",
        "D03 Welcome Home; F04.11",
        resident=("email", "push"),
    ),
    _k(
        "account.lease_signed",
        "account",
        "{household} signed their lease",
        "{household} signed the lease for home site {site}. The welcome arc begins (D03).",
        "D03 §10; F04.11",
        team=("push",),
    ),
    _k(
        "account.vendor_paid",
        "account",
        "Payment issued: {amount}",
        "{vendor}, a payment of {amount} from {property} was issued today. The remittance "
        "advice is in your portal.",
        "D07 vendor payment; F05.07",
        vendor=(),
    ),
    # Packages and visitors -----------------------------------------------------------------
    _k(
        "packages.arrived",
        "packages",
        "A package arrived for you",
        "{name}, a package arrived for you. It is waiting at {where}. Would you like us to "
        "bring it to your home?",
        "D16 Register table, package arrival; D02 §06 30 minutes",
        resident=("push",),
    ),
    # Bookings ------------------------------------------------------------------------------
    _k(
        "bookings.confirmed",
        "bookings",
        "{amenity} is yours on {when}",
        "{name}, {amenity} is reserved for you on {when}. We look forward to seeing you.",
        "F06.09 amenities; D16 Register event invitation",
        resident=("email", "push"),
    ),
    # Community -----------------------------------------------------------------------------
    _k(
        "community.broadcast",
        "community",
        "{subject_line}",
        "{body}",
        "D04 §05 community news; decision 0032",
        priority="quiet",
        purpose="community",
    ),
    _k(
        "community.digest",
        "community",
        "Tomorrow at {property}",
        "{body}",
        "D04 §05A Daily Resident Digest",
        priority="quiet",
        purpose="community",
    ),
    # Approvals -----------------------------------------------------------------------------
    _k(
        "approvals.invoice",
        "approvals",
        "Invoice from {vendor} awaits your approval",
        "{vendor} sent an invoice for {amount} at {property}. It waits for your approval "
        "before it is entered.",
        "AP workflow (owner 2026-12-08): receipt > approval > entry; F05.06",
        team=("email",),
    ),
    _k(
        "approvals.payment_request",
        "approvals",
        "Payment request for {amount} awaits your approval",
        "A request to pay {count} vendors {amount} from {property} on {pay_on} waits for "
        "your approval.",
        "AP workflow: request for payment > approval of payment; F05.07",
        team=("email",),
    ),
    _k(
        "approvals.close_task",
        "approvals",
        "{task} is prepared for your sign-off",
        "{task} for {period} at {property} is prepared. It waits for a person to sign it off.",
        "Month-end close (owner 2026-12-09): finalized by a person; F05.10",
        team=("email",),
    ),
    _k(
        "approvals.close_certified",
        "approvals",
        "{period} at {property} is certified",
        "The {period} close at {property} was certified by {who}. The books for the period "
        "are final.",
        "F05.10 close certification",
        priority="quiet",
        team=(),
    ),
    # Steward -------------------------------------------------------------------------------
    _k(
        "steward.draft",
        "steward",
        "{steward} drafted {what}",
        "{steward} drafted {what} for {property}. Nothing goes out until you review it.",
        "AI strategy (owner 2026-12-08): always disclosed, reviewed before it leaves; A02",
        team=(),
    ),
    # Compliance ----------------------------------------------------------------------------
    _k(
        "compliance.accommodation",
        "compliance",
        "Accommodation request from {who}",
        "{who} asked for an accommodation at {property}. The interactive process begins; "
        "the request is on the record as it was made.",
        "Fair housing guardrails (decision 0053); HUD/DOJ Joint Statement Q12",
        team=("email",),
    ),
    # Security (locked) ---------------------------------------------------------------------
    _k(
        "security.signed_in",
        "security",
        "New sign-in to your account",
        "{name}, your account was signed into from a device we had not seen before "
        "({device}). If this was you, nothing is needed. If not, change your password now.",
        "Defense-grade security (decision 0059); S-4 account notice",
        priority="urgent",
        resident=("email", "sms", "push"),
        team=("email", "sms", "push"),
        vendor=("email", "sms", "push"),
        purpose="legal",
    ),
    _k(
        "security.locked",
        "security",
        "Your account is locked for a while",
        "{name}, after several wrong passwords your account is locked for {minutes} minutes. "
        "If this was not you, please call the office.",
        "Decision 0062 lockout",
        priority="urgent",
        resident=("email", "sms", "push"),
        team=("email", "sms", "push"),
        vendor=("email", "sms", "push"),
        purpose="legal",
    ),
    _k(
        "security.password_changed",
        "security",
        "Your password was changed",
        "{name}, the password on your account was changed just now. If this was not you, "
        "please call the office at once.",
        "Decision 0062",
        priority="urgent",
        resident=("email", "sms", "push"),
        team=("email", "sms", "push"),
        vendor=("email", "sms", "push"),
        purpose="legal",
    ),
    # Emergency (locked) --------------------------------------------------------------------
    _k(
        "emergency.notice",
        "emergency",
        "{title}",
        "{body}",
        "D13 v85 Stabilization: within sixty minutes, push then email; every channel",
        priority="urgent",
        resident=("email", "sms", "push"),
        team=("email", "sms", "push"),
        vendor=("email", "sms", "push"),
        purpose="legal",
    ),
)

BY_KEY: dict[str, Kind] = {k.key: k for k in KINDS}
LOCKED_CATEGORIES = frozenset(k for k, _, _ in LOCKED)
SWITCHABLE = frozenset(k for k, _, _ in CATEGORIES)


def defaults(kind: Kind, door: str) -> tuple[str, ...]:
    """The outside channels a kind takes on a door before the person chooses."""
    return {"resident": kind.resident, "team": kind.team, "vendor": kind.vendor}.get(door, ())


def category_of(kind_key: str) -> str:
    return BY_KEY[kind_key].category
