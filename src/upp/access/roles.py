"""The roles the platform starts with (decision 0040).

These are starting definitions, not code paths. Each becomes a row an administrator can
edit, copy or retire in the role editor, and a new role is defined the same way: a name, a
door, a scope and its grants. Nothing on the platform checks a role's name; screens,
the rail and the dashboard read only the grants.

Grants are written as patterns: a feature key ("acct.gl"), a module prefix ("acct.*") or
everything on a door ("*"), each mapped to the rights it carries ("VAED"; Enable is implied
by any right). Later patterns override earlier ones, and "-" removes a feature. Rights a
feature does not have (Add on a report) are dropped."""

from __future__ import annotations

from dataclasses import dataclass, field

from upp.access.catalog import BY_KEY, FEATURES, Feature

# Scope: where a holder's rights apply. Row-level security still decides which records.
#   portfolio  every property the person is assigned at, and portfolio-level screens
#   district   a group of properties the person is assigned at, compared side by side
#   property   the property (or properties) the person works at, one at a time
#   own        the person's own records only (their household, stay, statement, work)
SCOPES = ("portfolio", "district", "property", "own")


@dataclass(frozen=True)
class RoleTemplate:
    key: str
    name: str
    door: str
    scope: str
    summary: str
    grants: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    # Modules whose widgets lead the dashboard, so a controller opens on the books and a
    # property manager on the day's work. Set in the role editor like any other field.
    focus: tuple[str, ...] = ()

    def rights(self) -> dict[str, str]:
        """Feature key -> rights ("VAED" subset) after expanding patterns."""
        out: dict[str, str] = {}
        for pattern, rights in self.grants:
            for f in _match(pattern, self.door):
                if rights == "-":
                    out.pop(f.key, None)
                    continue
                kept = "".join(r for r in "VAED" if r in rights and r in f.actions)
                if kept:
                    out[f.key] = kept
        return out


def _match(pattern: str, door: str) -> list[Feature]:
    if pattern == "*":
        return [f for f in FEATURES if f.door == door]
    if pattern.endswith(".*"):
        prefix = pattern[:-1]
        return [f for f in FEATURES if f.key.startswith(prefix)]
    return [BY_KEY[pattern]]


def _r(key, name, door, scope, summary, *grants, focus=()):
    # Every team role reads the Experience Delivery page: the primary mission is the
    # delivery of the experience (decision 0071). A role can still remove it with "-".
    if door == "team":
        grants = (("experience.delivery", "V"), *grants)
    return RoleTemplate(key, name, door, scope, summary, tuple(grants), tuple(focus))


ROLES: tuple[RoleTemplate, ...] = (
    # Team ---------------------------------------------------------------------------------
    _r(
        "principal",
        "Owner (Principal)",
        "team",
        "portfolio",
        "Sees and can do everything across the portfolio.",
        ("*", "VAED"),
    ),
    _r(
        "asset_manager",
        "Asset Manager",
        "team",
        "portfolio",
        "Performance, market and capital across the portfolio; reads operations.",
        ("portfolio.*", "VAED"),
        ("residents.households", "V"),
        ("residents.collections", "V"),
        ("leasing.*", "V"),
        ("units.*", "V"),
        ("service.requests", "V"),
        ("service.intake", "V"),
        ("service.amenities", "V"),
        ("comms.broadcasts", "V"),
        ("comms.digest", "V"),
        ("acct.*", "V"),
        ("acct.budgets", "VAE"),
        ("acct.owner_statements", "VE"),
        ("pay.card", "V"),
        ("insight.*", "V"),
        ("ai.review", "V"),
        ("ai.copilot", "V"),
        ("admin.ai", "V"),
        ("compliance.fair_housing", "V"),
    ),
    _r(
        "district_manager",
        "District Manager",
        "team",
        "district",
        "Runs a group of properties through their managers; approves and coaches.",
        ("portfolio.*", "V"),
        ("portfolio.market", "VAE"),
        ("portfolio.benchmarks", "VE"),
        ("portfolio.reviews", "VAE"),
        ("residents.*", "VAE"),
        ("leasing.*", "VAE"),
        ("units.*", "VAE"),
        ("service.*", "VAE"),
        ("comms.*", "VA"),
        ("comms.notifications", "VE"),
        ("acct.gl", "V"),
        ("acct.trial_balance", "V"),
        ("acct.deposits", "V"),
        ("acct.budgets", "VE"),
        ("acct.spending", "VE"),
        ("pay.card", "V"),
        ("insight.*", "V"),
        ("admin.people", "V"),
        ("ai.review", "VAE"),
        ("ai.copilot", "VA"),
        ("admin.ai", "VE"),  # can switch AI off or stop it; switching on is the Principal's
        ("compliance.fair_housing", "V"),
        ("compliance.accommodations", "V"),
        ("compliance.intake", "VA"),
        focus=("Portfolio",),
    ),
    _r(
        "property_manager",
        "Property Manager",
        "team",
        "property",
        "Runs one property: residents, money owed, service, team and the day.",
        ("portfolio.overview", "V"),
        ("portfolio.watch", "V"),
        ("portfolio.compare", "V"),
        ("portfolio.properties", "VE"),
        ("portfolio.market", "VAED"),
        ("portfolio.benchmarks", "VE"),
        ("portfolio.reviews", "VAE"),
        ("residents.*", "VAED"),
        ("leasing.*", "VAED"),
        ("units.*", "VAED"),
        ("service.*", "VAED"),
        ("comms.*", "VA"),
        ("comms.notifications", "VE"),
        ("comms.digest", "VAD"),  # the General Manager writes the Digest (D04 §05A)
        ("comms.translations", "VAED"),  # a fluent General Manager reviews (D17 S-02)
        ("acct.gl", "V"),
        ("acct.trial_balance", "V"),
        ("acct.billing", "VA"),
        ("acct.deposits", "V"),
        ("acct.payables", "VA"),
        ("acct.vendor_banking", "V"),
        ("acct.vendor_portal", "VAD"),
        ("acct.close", "V"),
        ("acct.budgets", "V"),
        ("acct.spending", "V"),
        ("pay.card", "VA"),
        ("portfolio.owners", "V"),
        ("pay.refunds", "VA"),
        ("pay.methods", "V"),
        ("insight.*", "V"),
        ("insight.surveys", "VAED"),
        ("insight.polls", "VAED"),
        ("ai.review", "VAE"),
        ("ai.copilot", "VA"),
        ("admin.ai", "VE"),  # can switch AI off or stop it; switching on is the Principal's
        # The General Manager keeps the accommodation log and carries each request to the
        # Principal and counsel; the decision is the Principal's (D02, decision 0053).
        ("compliance.fair_housing", "VAE"),
        ("compliance.accommodations", "VAD"),
        ("compliance.intake", "VA"),
        focus=(
            "Service And Maintenance",
            "Residents And Leasing",
        ),
    ),
    _r(
        "leasing_consultant",
        "Leasing Consultant",
        "team",
        "property",
        "Prospects, applications, leases and move-ins.",
        ("residents.households", "VAE"),
        ("residents.timeline", "V"),
        ("leasing.*", "VAE"),
        ("units.sites", "V"),
        ("units.homes", "V"),
        ("units.sitemap", "V"),
        ("portfolio.market", "V"),
        ("portfolio.reviews", "V"),
        ("comms.messages", "VA"),
        ("comms.calls", "VAE"),
        ("comms.inbox", "VAE"),
        ("comms.signatures", "V"),
        ("comms.chat", "VA"),
        ("ai.copilot", "VA"),
        ("service.requests", "VA"),
        ("service.intake", "VA"),
        ("service.amenities", "VA"),
        ("pay.methods", "V"),
        ("compliance.intake", "VA"),
        focus=("Residents And Leasing",),
    ),
    _r(
        "community_ambassador",
        "Community Ambassador",
        "team",
        "property",
        "Front desk and resident services: requests, payments taken, messages, moves.",
        ("residents.households", "VE"),
        ("residents.timeline", "V"),
        ("residents.collections", "V"),
        ("residents.promises", "VA"),
        ("leasing.moves", "VE"),
        ("units.sites", "V"),
        ("units.sitemap", "V"),
        ("service.requests", "VAE"),
        ("service.intake", "VAE"),
        ("service.recovery", "VAE"),
        ("service.amenities", "VAE"),
        ("service.frontdesk", "VAED"),
        ("comms.messages", "VA"),
        ("comms.calls", "VAE"),
        ("comms.inbox", "VAE"),
        ("comms.signatures", "V"),
        ("comms.chat", "VA"),
        ("comms.digest", "VA"),
        ("ai.copilot", "VA"),
        ("portfolio.reviews", "V"),
        ("insight.polls", "VA"),
        ("pay.methods", "V"),
        ("compliance.intake", "VA"),
        focus=(
            "Service And Maintenance",
            "Residents And Leasing",
        ),
    ),
    _r(
        "maintenance_supervisor",
        "Maintenance Supervisor",
        "team",
        "property",
        "Assigns and checks the work: requests, clocks, inspections, vendors, equipment.",
        ("service.*", "VAED"),
        ("service.housekeeping", "-"),
        ("service.amenities", "V"),
        ("units.*", "VAE"),
        ("units.equipment", "VAED"),
        ("residents.households", "V"),
        ("residents.timeline", "V"),
        ("leasing.moves", "V"),
        ("comms.messages", "VA"),
        ("comms.calls", "VAE"),
        ("comms.inbox", "VAE"),
        ("comms.signatures", "V"),
        ("comms.chat", "VA"),
        ("acct.payables", "VA"),
        ("acct.spending", "V"),
        ("compliance.intake", "VA"),
        focus=("Service And Maintenance",),
    ),
    _r(
        "maintenance_tech",
        "Maintenance Technician",
        "team",
        "own",
        "The day's work on a phone: assigned requests, inspections, punch lists.",
        ("service.requests", "VAE"),
        ("service.recovery", "VE"),
        ("service.assignment", "V"),
        ("service.field", "VAE"),
        ("service.inspections", "VAE"),
        ("service.punch", "VAE"),
        ("service.preventive", "VE"),
        ("service.parts", "VA"),
        ("service.purchasing", "VA"),
        ("service.lineup", "V"),
        ("service.incidents", "VA"),
        ("units.sites", "V"),
        ("units.equipment", "VE"),
        ("units.sitemap", "V"),
        ("comms.messages", "VA"),
        ("comms.calls", "VAE"),
        ("comms.inbox", "VAE"),
        ("comms.signatures", "V"),
        ("comms.chat", "VA"),
        ("compliance.intake", "VA"),
        focus=("Service And Maintenance",),
    ),
    _r(
        "housekeeper",
        "Housekeeper",
        "team",
        "own",
        "Rooms to turn and inspect, on a phone.",
        ("service.housekeeping", "VE"),
        ("service.field", "VAE"),
        ("service.requests", "VA"),
        ("service.lineup", "V"),
        ("comms.chat", "VA"),
        focus=("Service And Maintenance",),
    ),
    _r(
        "controller",
        "Controller",
        "team",
        "portfolio",
        "Owns the books across every entity: close, reconciliation, statements, controls.",
        ("acct.*", "VAED"),
        # The year-end close is certified by the Principal (decision 0057 ruling 1).
        ("acct.year_end", "VA"),
        ("pay.*", "VAED"),
        ("portfolio.overview", "V"),
        ("portfolio.owners", "VAE"),
        ("portfolio.properties", "V"),
        ("residents.collections", "V"),
        ("residents.households", "V"),
        ("residents.timeline", "V"),
        ("service.amenities", "V"),
        ("insight.*", "V"),
        ("admin.entities", "VAE"),
        focus=(
            "Accounting",
            "Payments",
        ),
    ),
    _r(
        "accountant",
        "Accountant",
        "team",
        "portfolio",
        "Posts and reconciles: journal entries, bank reconciliation, payables, deposits.",
        ("acct.*", "VAE"),
        ("acct.journal", "VAED"),
        ("acct.close", "VAE"),
        ("acct.close_certify", "V"),
        ("acct.year_end", "V"),
        ("acct.spending", "V"),
        ("acct.tax", "VE"),
        ("pay.card", "V"),
        ("pay.refunds", "V"),
        ("residents.collections", "V"),
        ("residents.households", "V"),
        ("residents.timeline", "V"),
        ("service.amenities", "V"),
        ("insight.reports", "V"),
        focus=("Accounting",),
    ),
    _r(
        "bookkeeper",
        "Bookkeeper",
        "team",
        "property",
        "Day-to-day entry at a property: bills, deposits, receipts, the rent run.",
        ("acct.gl", "V"),
        ("acct.trial_balance", "V"),
        ("acct.journal", "VA"),
        ("acct.billing", "VA"),
        ("acct.deposits", "V"),
        ("acct.bank_rec", "V"),
        ("acct.payables", "VAE"),
        ("acct.vendor_payments", "VA"),
        ("acct.vendor_banking", "VA"),
        ("acct.vendor_portal", "VA"),
        ("pay.card", "V"),
        ("residents.collections", "V"),
        ("residents.households", "V"),
        ("residents.timeline", "V"),
        ("insight.reports", "V"),
        focus=("Accounting",),
    ),
    _r(
        "administrator",
        "Platform Administrator",
        "team",
        "portfolio",
        "Roles, people, access and entities. Reads nothing else.",
        ("admin.*", "VAED"),
        # Which canon the platform holds is the Principal's alone (decision 0071).
        ("admin.canon", "-"),
        ("insight.activity", "V"),
        focus=("Administration",),
    ),
    # Outside doors ------------------------------------------------------------------------
    _r(
        "resident",
        "Resident",
        "resident",
        "own",
        "Their home, balance, payments, requests, lease and how we reach them.",
        ("*", "VAED"),
    ),
    _r(
        "guest",
        "Guest",
        "guest",
        "own",
        "Their stay: before arrival, check-in and key, requests, folio.",
        ("*", "VAED"),
    ),
    _r(
        "owner_of_record",
        "Owner Of Record",
        "owner",
        "own",
        "An owner of a property the enterprise manages: performance, statements, approvals.",
        ("*", "VAED"),
    ),
    _r(
        "investor",
        "Investor",
        "investor",
        "own",
        "Their capital account, distributions, reports and documents.",
        ("*", "VAED"),
    ),
    _r(
        "vendor",
        "Vendor",
        "vendor",
        "own",
        "Their work orders, invoices, payment status, insurance and bids.",
        ("*", "VAED"),
    ),
)

BY_ROLE: dict[str, RoleTemplate] = {r.key: r for r in ROLES}
