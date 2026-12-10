"""Every feature reachable through the API (decision 0069): the plan, held as data so a test
can hold the platform to it.

A feature in the catalog that is live or partial is either served by at least one API
operation (an operation declares its feature with `op`) or named here with the API pull
request that will serve it. The test `test_every_feature_is_covered_or_planned` fails when a
new feature lands on main with neither, and when a feature is listed here after it is
served, so this list only shrinks. A feature still planned in the catalog (nothing built)
gets its API in the same pull request that builds it."""

from __future__ import annotations

# API pull request -> what it brings. API-1 is the foundation (tokens, limits, the record,
# idempotency, OpenAPI) with properties, households, service requests and API access.
PLAN: dict[str, tuple[str, tuple[str, ...]]] = {
    "API-2": (
        "Residents and leasing",
        (
            "residents.timeline",
            "residents.sign_in",
            "residents.collections",
            "residents.promises",
            "residents.legal",
            "leasing.leases",
            "leasing.renewals",
            "leasing.moves",
            "comms.messages",
        ),
    ),
    "API-3": (
        "Home sites, homes and equipment",
        (
            "units.sites",
            "units.homes",
            "units.types",
            "units.equipment",
            "units.sitemap",
            "portfolio.owners",
        ),
    ),
    "API-4": (
        "Service operations and the field",
        (
            "service.recovery",
            "service.intake",
            "service.assignment",
            "service.field",
            "service.inspections",
            "service.punch",
            "service.preventive",
            "service.parts",
            "service.purchasing",
            "service.vendors",
            "service.lineup",
            "service.incidents",
            "service.frontdesk",
            "service.amenities",
        ),
    ),
    "API-5": (
        "Accounting and the close",
        (
            "acct.gl",
            "acct.journal",
            "acct.trial_balance",
            "acct.billing",
            "acct.deposits",
            "acct.bank_rec",
            "acct.payables",
            "acct.vendor_payments",
            "acct.vendor_banking",
            "acct.close",
            "acct.close_certify",
            "acct.year_end",
            "acct.spending",
            "acct.currency",
            "vendor.payments",
        ),
    ),
    "API-6": (
        "Payments (vault tokens only; no card or account number ever crosses the API)",
        ("pay.card", "pay.refunds", "pay.merchant", "pay.methods"),
    ),
    "API-7": (
        "Communications",
        (
            "comms.calls",
            "comms.inbox",
            "comms.signatures",
            "comms.broadcasts",
            "comms.digest",
            "comms.translations",
        ),
    ),
    "API-8": (
        "Portfolio, market and insight",
        (
            "portfolio.overview",
            "portfolio.watch",
            "portfolio.compare",
            "portfolio.market",
            "portfolio.benchmarks",
            "portfolio.benchmark_sources",
            "portfolio.reviews",
            "insight.reports",
            "insight.surveys",
            "insight.polls",
            "insight.activity",
        ),
    ),
    "API-9": (
        "Administration, AI and fair housing",
        (
            "admin.roles",
            "admin.people",
            "admin.ai",
            "admin.entities",
            "ai.review",
            "ai.copilot",
            "compliance.fair_housing",
            "compliance.accommodations",
            "compliance.intake",
            "experience.delivery",
            "admin.canon",
        ),
    ),
    "API-10": (
        "The resident app",
        (
            "resident.home",
            "resident.pay",
            "resident.requests",
            "resident.lease",
            "resident.reach",
            "resident.review",
            "resident.amenities",
        ),
    ),
    "API-11": (
        "The guest, owner and vendor doors (their engines exist; each API lands with its door)",
        (
            "guest.requests",
            "owner.performance",
            "owner.documents",
            "vendor.compliance",
            "acct.vendor_portal",
        ),
    ),
    "API-12": (
        "The data entry screens of decision 0076 (prospects, stays, custom field definitions)",
        (
            "leasing.prospects",
            "leasing.reservations",
            "admin.fields",
        ),
    ),
}

PENDING: dict[str, str] = {key: pr for pr, (_, keys) in PLAN.items() for key in keys}
