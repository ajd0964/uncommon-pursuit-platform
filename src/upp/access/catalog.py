"""Every feature and function of the platform, the one list that roles grant against
(decision 0040).

A role grants five rights on a feature: Enable, View, Add, Edit and Delete.

- Enable is the switch. A feature that is not enabled for a role is gone for that role: no
  rail entry, no dashboard widget, no route. Switching it off keeps the other four rights
  as they were, so an administrator can pause a feature without re-entering its detail.
- View reads the feature's records within the role's scope.
- Add creates a record (a request, a payment, a broadcast, a journal entry).
- Edit changes one (assigns a request, replies to a review, edits a vendor).
- Delete removes one from use by the record's own rule: a request is cancelled, a vendor
  or an item of equipment is retired, a promise is withdrawn, a journal entry is reversed.
  Nothing on the platform is erased; the ledger and the audit trail keep every record.

Each feature names the register v04 function(s) it serves (PlatformFunctionRegister v04,
2026-12-04) so every grant and every widget traces to a canon standard or a cohort gap
through that row. `actions` lists which of View, Add, Edit and Delete mean something for
the feature; a report has only View. `status` says what is on main: live (the screens
exist), partial (the engine exists, its screen or door does not), or planned (nothing
yet; widgets show a named frame)."""

from __future__ import annotations

from dataclasses import dataclass

RIGHTS = ("enable", "view", "add", "edit", "delete")
DOORS = ("team", "resident", "guest", "owner", "investor", "vendor")
STATUSES = ("live", "partial", "planned")


@dataclass(frozen=True)
class Feature:
    key: str
    module: str
    name: str
    door: str
    functions: tuple[str, ...]
    status: str
    actions: str  # subset of "VAED"
    delete_means: str = ""
    route: str = ""  # a screen of its own, listed in the rail; features without one live
    # inside another screen (the household timeline is a tab of the household)


def _f(key, module, name, door, functions, status, actions, delete_means="", route=""):
    return Feature(
        key, module, name, door, tuple(functions.split()), status, actions, delete_means, route
    )


T, R, G, OW, IN, V = DOORS

FEATURES: tuple[Feature, ...] = (
    # Portfolio ----------------------------------------------------------------------------
    _f(
        "portfolio.overview",
        "Portfolio",
        "Portfolio Overview",
        T,
        "F08.01",
        "live",
        "V",
        route="/team/portfolio",
    ),
    _f("portfolio.watch", "Portfolio", "Watch List", T, "F08.01", "live", "V"),
    _f("portfolio.compare", "Portfolio", "KPI Comparison", T, "F08.01 F11.09", "live", "V"),
    _f(
        "portfolio.properties",
        "Portfolio",
        "Properties",
        T,
        "F01.01 F01.02",
        "live",
        "VAE",
        route="/team/properties",
    ),
    _f(
        "portfolio.owners",
        "Portfolio",
        "Owners Of Record",
        T,
        "F01.03",
        "live",
        "VAED",
        "ends the ownership interest on a date",
        "/team/owners",
    ),
    _f(
        "portfolio.market",
        "Portfolio",
        "Market Comparables",
        T,
        "F11.09",
        "live",
        "VAED",
        "removes a comparable; its readings stay",
        "/team/community/market",
    ),
    _f(
        "portfolio.reviews",
        "Portfolio",
        "Ratings And Reviews",
        T,
        "F03.11 F11.11",
        "live",
        "VAE",
        route="/team/community/reviews",
    ),
    _f(
        "portfolio.scorecard",
        "Portfolio",
        "Enterprise Scorecard",
        T,
        "F11.01",
        "planned",
        "V",
        route="/team/scorecard",
    ),
    _f(
        "portfolio.audience_scores", "Portfolio", "Audience Scorecards", T, "F11.02", "planned", "V"
    ),
    _f(
        "portfolio.valuations",
        "Portfolio",
        "Debt And Valuations",
        T,
        "F05.16 F08.07",
        "planned",
        "VAED",
        "closes the valuation or loan record",
    ),
    _f(
        "portfolio.acquisitions",
        "Portfolio",
        "Acquisitions Pipeline",
        T,
        "F08.02",
        "planned",
        "VAED",
        "drops the deal from the pipeline with its reason",
    ),
    # Residents and leasing ----------------------------------------------------------------
    _f(
        "residents.households",
        "Residents And Leasing",
        "Households",
        T,
        "F02.01 F02.02",
        "live",
        "VAE",
        route="/team/residents",
    ),
    _f(
        "residents.timeline",
        "Residents And Leasing",
        "Household Timeline",
        T,
        "F02.01",
        "live",
        "V",
    ),
    _f(
        "residents.collections",
        "Residents And Leasing",
        "Open Balance And Collections",
        T,
        "F05.03",
        "live",
        "VAE",
        route="/team/balances",
    ),
    _f(
        "residents.promises",
        "Residents And Leasing",
        "Promise To Pay",
        T,
        "F05.03",
        "live",
        "VAED",
        "withdraws the promise with its reason",
    ),
    _f(
        "residents.legal",
        "Residents And Leasing",
        "Eviction Status",
        T,
        "F13.06",
        "live",
        "VAED",
        "closes the matter with its outcome",
    ),
    _f(
        "residents.violations",
        "Residents And Leasing",
        "Community Rules And Violations",
        T,
        "F12.05",
        "planned",
        "VAED",
        "closes the violation as cured or withdrawn",
        "/team/violations",
    ),
    _f(
        "leasing.leases",
        "Residents And Leasing",
        "Leases And E-Signature",
        T,
        "F04.03",
        "live",
        "VAE",
    ),
    _f(
        "leasing.prospects",
        "Residents And Leasing",
        "Prospects And Leads",
        T,
        "F02.04 F02.05",
        "planned",
        "VAED",
        "closes the lead with its reason",
        "/team/prospects",
    ),
    _f(
        "leasing.applications",
        "Residents And Leasing",
        "Applications And Screening",
        T,
        "F04.02",
        "planned",
        "VAED",
        "withdraws the application",
    ),
    _f(
        "leasing.renewals",
        "Residents And Leasing",
        "Renewals",
        T,
        "F04.05",
        "partial",
        "VAE",
        route="/team/renewals",
    ),
    _f(
        "leasing.moves",
        "Residents And Leasing",
        "Move-Ins And Move-Outs",
        T,
        "F04.11 F04.12",
        "partial",
        "VAE",
    ),
    # Units and assets ---------------------------------------------------------------------
    _f(
        "units.sites",
        "Units And Assets",
        "Units And Home Sites",
        T,
        "F01.01 F12.01",
        "live",
        "VAE",
        route="/team/sites",
    ),
    _f("units.homes", "Units And Assets", "Homes", T, "F12.01 F12.02 F12.04", "live", "VAE"),
    _f(
        "units.types",
        "Units And Assets",
        "Unit Types And Rooms",
        T,
        "F01.01",
        "live",
        "VAED",
        "takes the room out of the plan",
    ),
    _f(
        "units.equipment",
        "Units And Assets",
        "Equipment Register",
        T,
        "F06.06",
        "live",
        "VAED",
        "retires the item with its reason",
        "/team/assets",
    ),
    _f(
        "units.sitemap",
        "Units And Assets",
        "Site Map",
        T,
        "F01.01",
        "live",
        "VAE",
        route="/team/sitemap",
    ),
    # Service and maintenance --------------------------------------------------------------
    _f(
        "service.requests",
        "Service And Maintenance",
        "Service Requests",
        T,
        "F06.01 F06.02",
        "live",
        "VAED",
        "cancels the request with its reason",
        "/team/requests",
    ),
    _f(
        "service.recovery",
        "Service And Maintenance",
        "Recovery Sequence",
        T,
        "F06.03",
        "live",
        "VAE",
    ),
    _f(
        "service.assignment",
        "Service And Maintenance",
        "Work Orders And Assignment",
        T,
        "F06.04",
        "partial",
        "VAE",
    ),
    _f(
        "service.field",
        "Service And Maintenance",
        "Field Mode",
        T,
        "F06.05 F01.09",
        "live",
        "VAE",
        route="/field",
    ),
    _f(
        "service.inspections",
        "Service And Maintenance",
        "Unit Inspections",
        T,
        "F06.07",
        "live",
        "VAE",
        route="/team/walks",
    ),
    _f(
        "service.punch",
        "Service And Maintenance",
        "Punch List And Keys",
        T,
        "F06.07 F04.11",
        "live",
        "VAE",
    ),
    _f(
        "service.preventive",
        "Service And Maintenance",
        "Preventive Maintenance",
        T,
        "F06.06",
        "live",
        "VAED",
        "retires the plan, or skips the work with its reason",
        "/team/maintenance",
    ),
    _f(
        "service.parts",
        "Service And Maintenance",
        "Parts Inventory",
        T,
        "F05.11",
        "live",
        "VAE",
        route="/team/maintenance/parts",
    ),
    _f(
        "service.vendors",
        "Service And Maintenance",
        "Vendor Register",
        T,
        "F07.01 F07.02",
        "live",
        "VAED",
        "retires the vendor with its reason",
        "/team/vendors",
    ),
    _f("service.lineup", "Service And Maintenance", "Daily Lineup", T, "F06.11", "partial", "VAE"),
    _f(
        "service.incidents",
        "Service And Maintenance",
        "Incidents And Safety",
        T,
        "F06.12 F06.13",
        "partial",
        "VAE",
    ),
    # Built by the front desk PR (decision 0041).
    _f(
        "service.frontdesk",
        "Service And Maintenance",
        "Front Desk: Packages, Guests And Shift Log",
        T,
        "F06.09",
        "live",
        "VAED",
        "closes a package or withdraws a guest pass",
        route="/team/front-desk",
    ),
    _f(
        "service.housekeeping",
        "Service And Maintenance",
        "Housekeeping",
        T,
        "F06.08",
        "planned",
        "VAE",
        route="/team/housekeeping",
    ),
    _f(
        "service.amenities",
        "Service And Maintenance",
        "Amenities",
        T,
        "F06.09",
        "live",
        "VAED",
        "an amenity is retired, a booking is cancelled or a rental ended",
        route="/team/amenities",
    ),
    # Communications -----------------------------------------------------------------------
    _f(
        "comms.messages",
        "Communications",
        "Texts, Calls And Email",
        T,
        "F01.07 F01.17",
        "live",
        "VA",
    ),
    _f(
        "comms.broadcasts",
        "Communications",
        "Broadcasts",
        T,
        "F01.07",
        "live",
        "VA",
        route="/team/broadcasts",
    ),
    # Built by the Daily Resident Digest PR (decision 0047).
    _f(
        "comms.digest",
        "Communications",
        "Daily Resident Digest",
        T,
        "F01.07",
        "live",
        "VAD",
        "removes an entry from an edition not yet sent",
        route="/team/digest",
    ),
    _f(
        "comms.chat",
        "Communications",
        "Team Chat",
        T,
        "F02.14",
        "planned",
        "VAED",
        "hides the message; the record keeps it",
        "/team/chat",
    ),
    _f(
        "comms.marketing",
        "Communications",
        "Marketing",
        T,
        "F02.15 F03.01",
        "planned",
        "VAED",
        "ends the campaign",
        "/team/marketing",
    ),
    # Accounting ---------------------------------------------------------------------------
    _f("acct.gl", "Accounting", "General Ledger", T, "F05.01", "live", "V", route="/team/ledger"),
    _f(
        "acct.journal",
        "Accounting",
        "Journal Entries",
        T,
        "F05.01",
        "partial",
        "VAED",
        "posts the reversing entry",
        "/team/ledger/entries",
    ),
    _f(
        "acct.trial_balance",
        "Accounting",
        "Trial Balance",
        T,
        "F05.01",
        "live",
        "V",
        route="/team/community/books",
    ),
    _f("acct.billing", "Accounting", "Rent Run", T, "F05.03", "live", "VA", route="/team/billing"),
    _f("acct.deposits", "Accounting", "Security Deposits", T, "F05.09 F05.17", "live", "V"),
    _f(
        "acct.bank_rec",
        "Accounting",
        "Bank Reconciliation",
        T,
        "F05.06",
        "partial",
        "VAE",
        route="/team/bank-reconciliation",
    ),
    _f(
        "acct.payables",
        "Accounting",
        "Accounts Payable",
        T,
        "F05.02",
        "planned",
        "VAED",
        "voids the bill",
        "/team/payables",
    ),
    _f(
        "acct.budgets",
        "Accounting",
        "Budgets And Forecasts",
        T,
        "F05.05",
        "planned",
        "VAED",
        "retires the budget version",
        "/team/budgets",
    ),
    _f(
        "acct.close",
        "Accounting",
        "Month-End Close",
        T,
        "F05.01",
        "planned",
        "VAE",
        route="/team/close",
    ),
    _f(
        "acct.owner_statements",
        "Accounting",
        "Owner Statements And Distributions",
        T,
        "F05.14",
        "planned",
        "VAE",
        route="/team/owner-statements",
    ),
    _f("acct.tax", "Accounting", "1099 And Tax Reporting", T, "F05.15 F05.18", "planned", "VAE"),
    _f("acct.spending", "Accounting", "Spending Authority", T, "F05.10", "partial", "VAE"),
    # Payments -----------------------------------------------------------------------------
    _f(
        "pay.card",
        "Payments",
        "Card Payments And Settlement",
        T,
        "F05.07 F05.08",
        "live",
        "VA",
        route="/team/card-payments",
    ),
    _f("pay.refunds", "Payments", "Refunds", T, "F05.07", "live", "VA"),
    _f(
        "pay.merchant",
        "Payments",
        "Merchant Onboarding And Risk Rules",
        T,
        "F05.08",
        "live",
        "VAED",
        "removes an owner from the onboarding file",
    ),
    _f("pay.methods", "Payments", "Payment Methods Policy", T, "F05.07", "live", "V"),
    # Insight ------------------------------------------------------------------------------
    _f(
        "insight.reports",
        "Insight",
        "Reports Library",
        T,
        "F11.07",
        "live",
        "V",
        route="/team/reports",
    ),
    # Surveys feed the audience scores (F11.02): built by the surveys thread (decision 0039).
    _f(
        "insight.surveys",
        "Insight",
        "Resident And Guest Surveys",
        T,
        "F11.02",
        "live",
        "VAED",
        "closes a survey",
        route="/team/surveys",
    ),
    # Polls: one question to a group, live results (decision 0045, built on the surveys).
    _f(
        "insight.polls",
        "Insight",
        "Polls",
        T,
        "F11.11",
        "live",
        "VAED",
        "closes a poll early or discards a draft",
        route="/team/polls",
    ),
    _f(
        "insight.activity",
        "Insight",
        "Activity And Audit Trail",
        T,
        "F01.13",
        "live",
        "V",
        route="/team/activity",
    ),
    # Administration -----------------------------------------------------------------------
    _f(
        "admin.roles",
        "Administration",
        "Roles And Permissions",
        T,
        "F01.05",
        "live",
        "VAED",
        "retires the role; people holding it keep it until reassigned",
        "/team/admin/roles",
    ),
    _f(
        "admin.people",
        "Administration",
        "Team Members And Access",
        T,
        "F01.05 F10.05",
        "partial",
        "VAED",
        "ends the assignment on a date",
        "/team/admin/people",
    ),
    _f(
        "admin.entities", "Administration", "Entities And Shortcodes", T, "F01.02", "partial", "VAE"
    ),
    # Resident door ------------------------------------------------------------------------
    _f(
        "resident.home",
        "Resident Door",
        "My Home And Balance",
        R,
        "F03.04 F01.11",
        "live",
        "V",
        route="/",
    ),
    _f(
        "resident.pay",
        "Resident Door",
        "Pay And Saved Cards",
        R,
        "F03.04 F05.07",
        "live",
        "VAED",
        "removes the saved card",
        "/pay",
    ),
    _f(
        "resident.requests",
        "Resident Door",
        "My Service Requests",
        R,
        "F03.04 F06.01",
        "live",
        "VA",
    ),
    _f(
        "resident.lease",
        "Resident Door",
        "My Lease And Documents",
        R,
        "F03.04 F04.03",
        "live",
        "VE",
        route="/lease",
    ),
    _f(
        "resident.reach",
        "Resident Door",
        "How We Reach You",
        R,
        "F02.08",
        "live",
        "VE",
        route="/account/reach",
    ),
    _f(
        "resident.review",
        "Resident Door",
        "Leave A Review",
        R,
        "F11.11",
        "live",
        "VA",
        route="/review",
    ),
    _f(
        "resident.community",
        "Resident Door",
        "Community News And Events",
        R,
        "F06.14",
        "planned",
        "V",
    ),
    _f(
        "resident.amenities",
        "Resident Door",
        "Packages And Amenities",
        R,
        "F06.09 F03.04",
        "live",
        "VA",
    ),
    # Guest door ---------------------------------------------------------------------------
    _f("guest.stay", "Guest Door", "My Stay", G, "F04.06", "planned", "VE"),
    _f("guest.prearrival", "Guest Door", "Pre-Arrival", G, "F03.05 F04.04", "planned", "VE"),
    _f(
        "guest.checkin",
        "Guest Door",
        "Mobile Check-In And Key",
        G,
        "F04.13 F06.10",
        "planned",
        "VA",
    ),
    _f("guest.folio", "Guest Door", "Folio And Payments", G, "F05.04", "planned", "VA"),
    _f(
        "guest.requests",
        "Guest Door",
        "Requests During My Stay",
        G,
        "F06.01 F06.02",
        "partial",
        "VA",
    ),
    # Owner door ---------------------------------------------------------------------------
    _f(
        "owner.performance",
        "Owner Door",
        "Property Performance",
        OW,
        "F03.07 F08.01",
        "partial",
        "V",
    ),
    _f("owner.statements", "Owner Door", "Owner Statements", OW, "F03.07 F05.14", "planned", "V"),
    _f("owner.distributions", "Owner Door", "Distributions", OW, "F05.14", "planned", "V"),
    _f("owner.approvals", "Owner Door", "Approvals", OW, "F03.07 F05.10", "planned", "VE"),
    _f("owner.documents", "Owner Door", "Owner Documents", OW, "F01.12", "partial", "V"),
    # Investor door ------------------------------------------------------------------------
    _f("investor.capital", "Investor Door", "Capital Account", IN, "F03.08 F09.02", "planned", "V"),
    _f(
        "investor.distributions",
        "Investor Door",
        "Distributions And Calls",
        IN,
        "F09.02",
        "planned",
        "V",
    ),
    _f("investor.reports", "Investor Door", "Quarterly Reports", IN, "F09.03", "planned", "V"),
    _f(
        "investor.documents",
        "Investor Door",
        "Tax Documents And Data Room",
        IN,
        "F09.05",
        "planned",
        "V",
    ),
    _f(
        "investor.updates",
        "Investor Door",
        "Updates From The Sponsor",
        IN,
        "F09.04",
        "planned",
        "V",
    ),
    # Vendor door --------------------------------------------------------------------------
    _f("vendor.work", "Vendor Door", "My Work Orders", V, "F03.09 F06.04", "planned", "VE"),
    _f(
        "vendor.invoices",
        "Vendor Door",
        "Invoices",
        V,
        "F03.09 F05.02",
        "planned",
        "VAED",
        "withdraws the invoice before it is approved",
    ),
    _f("vendor.payments", "Vendor Door", "Payment Status", V, "F03.09", "planned", "V"),
    _f(
        "vendor.compliance",
        "Vendor Door",
        "Insurance And Agreements",
        V,
        "F07.01 F07.05",
        "partial",
        "VAE",
    ),
    _f("vendor.bids", "Vendor Door", "Bids", V, "F07.06", "planned", "VAE"),
)

BY_KEY: dict[str, Feature] = {f.key: f for f in FEATURES}


def modules(door: str | None = None) -> list[tuple[str, list[Feature]]]:
    """Features grouped by module in catalog order, for the role editor."""
    out: dict[str, list[Feature]] = {}
    for f in FEATURES:
        if door is None or f.door == door:
            out.setdefault(f.module, []).append(f)
    return list(out.items())


# Which feature guards each team path (decision 0038). The first pattern that matches wins,
# so the more specific come first. A GET needs View; a POST that retires, removes or
# withdraws needs Delete; any other POST needs Add or Edit. Paths no pattern names (Today,
# search, the scope selector, documents and photos) are open to every team member; the
# records behind them stay under row-level security.
GUARDS: tuple[tuple[str, str], ...] = (
    (r"^/team/admin/roles", "admin.roles"),
    (r"^/team/residents/[^/]+/(promise)", "residents.promises"),
    (r"^/team/residents/[^/]+/legal", "residents.legal"),
    (r"^/team/residents/[^/]+/(send-lease|lease|welcome)", "leasing.leases"),
    (r"^/team/leases/", "leasing.leases"),
    (r"^/team/residents/[^/]+/(call|message|preference)", "comms.messages"),
    (r"^/team/residents/[^/]+/activity", "residents.timeline"),
    (r"^/team/residents/[^/]+/request", "service.requests"),
    (r"^/team/residents", "residents.households"),
    (r"^/team/requests/[^/]+/recovery", "service.recovery"),
    (r"^/team/requests/[^/]+/pm-skip", "service.preventive"),
    (r"^/team/requests/[^/]+/parts", "service.parts"),
    (r"^/team/requests", "service.requests"),
    (r"^/team/walks", "service.inspections"),
    (r"^/team/vendors", "service.vendors"),
    (r"^/team/broadcasts", "comms.broadcasts"),
    (r"^/team/digest", "comms.digest"),
    (r"^/team/billing", "acct.billing"),
    (r"^/team/balances", "residents.collections"),
    (r"^/team/ledger", "acct.gl"),
    (r"^/team/community/books", "acct.trial_balance"),
    (r"^/team/community/statement", "acct.gl"),
    (r"^/team/community/market", "portfolio.market"),
    (r"^/team/community/reviews", "portfolio.reviews"),
    (r"^/team/community", "portfolio.properties"),
    (r"^/team/card-payments/(onboarding|rules)", "pay.merchant"),
    (r"^/team/card-payments/[^/]+/refund", "pay.refunds"),
    (r"^/team/card-payments", "pay.card"),
    (r"^/team/sitemap", "units.sitemap"),
    (r"^/team/unit-types", "units.types"),
    (r"^/team/sites", "units.sites"),
    (r"^/team/assets/equipment/[^/]+/(plans|reading)", "service.preventive"),
    (r"^/team/assets", "units.equipment"),
    (r"^/team/owners", "portfolio.owners"),
    (r"^/team/properties", "portfolio.properties"),
    (r"^/team/portfolio", "portfolio.overview"),
    (r"^/team/reports", "insight.reports"),
    (r"^/team/surveys", "insight.surveys"),
    # Answering a poll the team was asked is open to every team member (decision 0045).
    (r"^/team/polls(?!/answer/)", "insight.polls"),
    (r"^/team/front-desk", "service.frontdesk"),
    (r"^/team/maintenance/(parts|stockrooms)", "service.parts"),
    (r"^/team/maintenance", "service.preventive"),
    (r"^/team/amenities", "service.amenities"),
    (r"^/field", "service.field"),
)


def guard_for(path: str, method: str) -> tuple[str, str] | None:
    """(feature, rights any of which suffice) for a team request, or None if open."""
    import re

    for pattern, key in GUARDS:
        if re.match(pattern, path):
            if method in ("GET", "HEAD"):
                return key, "V"
            if re.search(r"/(retire|remove|withdraw)$", path):
                return key, "D"
            return key, "AE"
    return None
