"""The widget library and the rule that assembles a dashboard from a role (decision 0040).

Nobody draws a dashboard per role. Each widget states what it needs: one feature and one
right on it (View for a summary, Add or Edit for a work queue), the scopes it fits, and
its rank. A person's dashboard is every widget their role satisfies, in rank order: the
first eight figures form the strip, and cards fill the grid up to the default count. The
rest stay one tap away under More Widgets. A new role assembles its dashboard the moment
its grants are saved.

A widget whose feature is planned or partial still appears, as a frame that names the
register function it waits on, so every door shows its whole shape and its gaps.

Every widget traces through its feature to register v04 function rows, and from there to
the canon source or cohort gap recorded on that row."""

from __future__ import annotations

from dataclasses import dataclass

from upp.access.catalog import BY_KEY

KPI_STRIP = 8
DEFAULT_CARDS = 9


@dataclass(frozen=True)
class Widget:
    key: str
    title: str
    feature: str
    right: str  # V, A, E or D: the right on `feature` this widget needs
    kind: str  # "kpi" or "card"
    scopes: tuple[str, ...]  # which of portfolio / district / property / own it fits
    rank: int
    span: int = 4  # card width in a 12-column grid
    action: tuple[str, str, str] | None = None  # (feature, right, label) shown only if held

    @property
    def status(self) -> str:
        return BY_KEY[self.feature].status

    @property
    def functions(self) -> tuple[str, ...]:
        return BY_KEY[self.feature].functions


P, R, D, OWN = "portfolio", "district", "property", "own"


def _w(key, title, feature, right, kind, scopes, rank, span=4, action=None):
    return Widget(key, title, feature, right, kind, scopes, rank, span, action)


PD = (P, R, D)

WIDGETS: tuple[Widget, ...] = (
    # Figures for the strip ----------------------------------------------------------------
    _w("k.leads", "New Leads", "leasing.prospects", "V", "kpi", (D,), 7),
    _w("k.vacant", "Vacant Units", "units.sites", "V", "kpi", (D,), 8),
    _w("k.occupancy", "Occupancy", "portfolio.overview", "V", "kpi", PD, 10),
    _w("k.noi", "NOI · T12", "acct.gl", "V", "kpi", (P,), 11),
    _w("k.collected", "Collected", "residents.collections", "V", "kpi", PD, 12),
    _w("k.open_balance", "Open Balance", "residents.collections", "V", "kpi", PD, 13),
    _w("k.service_open", "Service Open", "service.requests", "V", "kpi", PD, 14),
    _w("k.on_time", "On Time · 30 Days", "service.requests", "V", "kpi", PD, 15),
    _w("k.market", "Rent vs Market", "portfolio.market", "V", "kpi", PD, 16),
    _w("k.rating", "Rating · 90 Days", "portfolio.reviews", "V", "kpi", PD, 17),
    _w("k.cash", "Operating Cash", "acct.gl", "V", "kpi", (P,), 18),
    _w("k.deposits", "Deposits Held", "acct.deposits", "V", "kpi", PD, 19),
    _w("k.unsigned", "Leases To Sign", "leasing.leases", "E", "kpi", (D,), 20),
    _w("k.unreconciled", "Unreconciled", "acct.bank_rec", "V", "kpi", PD, 21),
    _w("k.unposted", "Entries To Review", "acct.journal", "E", "kpi", PD, 22),
    _w("k.bills_due", "Bills Due · 7 Days", "acct.payables", "V", "kpi", PD, 23),
    _w("k.past_clock", "Past The Clock", "service.requests", "E", "kpi", (R, D), 9),
    _w("k.inspections", "Inspections Due", "service.inspections", "E", "kpi", (D,), 24),
    _w("k.vendor_coi", "Vendor Insurance", "service.vendors", "E", "kpi", (D,), 25),
    _w("k.pm_overdue", "Preventive Overdue", "service.preventive", "V", "kpi", (D, OWN), 24),
    _w("k.parts_reorder", "Parts To Reorder", "service.parts", "V", "kpi", (D,), 28),
    _w("k.po_waiting", "Orders To Approve", "service.purchasing", "E", "kpi", (D,), 29),
    _w("k.settled", "Card Settled", "pay.card", "V", "kpi", PD, 26),
    _w("k.audience", "Resident Score", "portfolio.audience_scores", "V", "kpi", PD, 27),
    _w("k.amenity_today", "Amenity Bookings Today", "service.amenities", "V", "kpi", (D,), 28),
    # Portfolio cards ----------------------------------------------------------------------
    _w("c.watch", "Watch List", "portfolio.watch", "V", "card", (P, R), 30),
    _w("c.noi", "Net Operating Income", "acct.gl", "V", "card", (P,), 31, 8),
    _w("c.occupancy_class", "Occupancy By Class", "portfolio.overview", "V", "card", (P,), 32),
    _w("c.scorecard", "Enterprise Scorecard", "portfolio.scorecard", "V", "card", (P,), 33),
    _w("c.market", "Market Position", "portfolio.market", "V", "card", PD, 55),
    _w("c.benchmarks", "Largest Gaps To Benchmark", "portfolio.benchmarks", "V", "card", PD, 34, 8),
    _w("c.reviews", "Ratings And Reviews", "portfolio.reviews", "V", "card", PD, 56),
    _w("c.assets", "Assets", "portfolio.overview", "V", "card", (P,), 36, 12),
    _w("c.valuations", "Debt And Valuations", "portfolio.valuations", "V", "card", (P,), 37),
    _w("c.pipeline", "Acquisitions Pipeline", "portfolio.acquisitions", "V", "card", (P,), 38),
    _w("c.budget_variance", "Budget Variance", "acct.budgets", "V", "card", PD, 57),
    # Property operations ------------------------------------------------------------------
    _w("c.day", "Today At The Property", "service.lineup", "V", "card", (D,), 40),
    _w(
        "c.service_queue",
        "Service Queue",
        "service.requests",
        "E",
        "card",
        (D,),
        41,
        8,
        ("service.requests", "A", "New Request"),
    ),
    _w("c.past_clock", "Past The Response Clock", "service.requests", "E", "card", (R, D), 42),
    _w("c.recovery", "Recovery In Progress", "service.recovery", "E", "card", (D,), 43),
    _w(
        "c.aging",
        "Open Balance Aging",
        "residents.collections",
        "E",
        "card",
        (D,),
        44,
        8,
        ("residents.promises", "A", "Record Promise"),
    ),
    _w("c.promises", "Promises Due This Week", "residents.promises", "E", "card", (D,), 45),
    _w("c.legal", "Eviction Matters", "residents.legal", "E", "card", (D,), 46),
    _w("c.leases", "Leases Waiting For Signature", "leasing.leases", "E", "card", (D,), 47),
    _w("c.prospects", "Prospect Pipeline", "leasing.prospects", "E", "card", (D,), 48, 8),
    _w("c.applications", "Applications To Decide", "leasing.applications", "E", "card", (D,), 49),
    _w("c.renewals", "Renewals Due · 90 Days", "leasing.renewals", "E", "card", (D,), 50),
    _w("c.moves", "Move-Ins And Move-Outs", "leasing.moves", "V", "card", (D,), 51),
    _w("c.violations", "Open Violations", "residents.violations", "E", "card", (D,), 52),
    _w(
        "c.amenities",
        "Amenity Bookings",
        "service.amenities",
        "V",
        "card",
        (D,),
        58,
        4,
        ("service.amenities", "A", "New Booking"),
    ),
    _w("c.messages", "Messages Waiting", "comms.messages", "A", "card", (D,), 53),
    _w(
        "c.broadcasts",
        "Recent Broadcasts",
        "comms.broadcasts",
        "A",
        "card",
        PD,
        54,
        4,
        ("comms.broadcasts", "A", "New Broadcast"),
    ),
    _w("c.properties", "My Properties", "portfolio.overview", "V", "card", (R,), 29, 12),
    _w("c.approvals", "Decisions Waiting On You", "acct.spending", "E", "card", (P, R), 28),
    # Maintenance --------------------------------------------------------------------------
    _w(
        "c.my_day",
        "My Day",
        "service.field",
        "A",
        "card",
        (OWN,),
        60,
        12,
        ("service.requests", "A", "Report Something"),
    ),
    _w("c.assign", "Unassigned Requests", "service.assignment", "E", "card", (D,), 61, 8),
    _w("c.techs", "Technicians Today", "service.assignment", "E", "card", (D,), 62),
    _w("c.inspections", "Unit Inspections Due", "service.inspections", "E", "card", (D, OWN), 63),
    _w("c.punch", "Punch Lists Before Keys", "service.punch", "E", "card", (D, OWN), 64),
    _w(
        "c.preventive",
        "Preventive Maintenance Due",
        "service.preventive",
        "V",
        "card",
        (D, OWN),
        61,
    ),
    _w("c.equipment", "Equipment Near End Of Life", "units.equipment", "E", "card", (D,), 66),
    _w("c.parts", "Parts To Reorder", "service.parts", "V", "card", (D, OWN), 61),
    _w("c.orders", "Purchase Orders", "service.purchasing", "V", "card", (D,), 61),
    _w("c.vendor_coi", "Vendor Insurance Expiring", "service.vendors", "E", "card", (D,), 67),
    _w("c.incidents", "Open Incidents", "service.incidents", "E", "card", (D,), 68),
    _w("c.rooms", "Rooms To Turn", "service.housekeeping", "E", "card", (OWN, D), 69, 12),
    # Accounting ---------------------------------------------------------------------------
    _w("c.close", "Month-End Close", "acct.close", "E", "card", PD, 70, 8),
    _w("c.bank_rec", "Bank Reconciliation", "acct.bank_rec", "E", "card", PD, 71),
    _w(
        "c.journal",
        "Journal Entries To Review",
        "acct.journal",
        "E",
        "card",
        PD,
        72,
        8,
        ("acct.journal", "A", "New Entry"),
    ),
    _w(
        "c.payables",
        "Bills To Enter And Approve",
        "acct.payables",
        "A",
        "card",
        PD,
        73,
        8,
        ("acct.payables", "A", "Enter Bill"),
    ),
    _w("c.trial_balance", "Trial Balance By Entity", "acct.trial_balance", "V", "card", PD, 74, 8),
    _w("c.settlements", "Card Settlements", "pay.card", "V", "card", PD, 75),
    _w("c.deposits", "Security Deposits Held", "acct.deposits", "V", "card", PD, 76),
    _w("c.rent_run", "Rent Run", "acct.billing", "A", "card", (D,), 77),
    _w("c.owner_statements", "Owner Statements", "acct.owner_statements", "E", "card", (P,), 78),
    _w("c.risk", "Card Risk Holds", "pay.merchant", "E", "card", (P,), 79),
    _w("c.tax", "1099 Readiness", "acct.tax", "E", "card", (P,), 80),
    # Insight and administration -----------------------------------------------------------
    _w("c.reports", "My Reports", "insight.reports", "V", "card", PD, 85),
    _w("c.activity", "Recent Activity", "insight.activity", "V", "card", PD, 86),
    _w("c.access_review", "Access Review", "admin.people", "E", "card", (P,), 87, 8),
    _w(
        "c.roles",
        "Roles",
        "admin.roles",
        "E",
        "card",
        (P,),
        88,
        4,
        ("admin.roles", "A", "New Role"),
    ),
    # Resident door ------------------------------------------------------------------------
    _w(
        "r.balance",
        "Your Balance",
        "resident.home",
        "V",
        "card",
        (OWN,),
        100,
        6,
        ("resident.pay", "A", "Pay"),
    ),
    _w(
        "r.requests",
        "Your Requests",
        "resident.requests",
        "V",
        "card",
        (OWN,),
        101,
        6,
        ("resident.requests", "A", "Ask For Something"),
    ),
    _w("r.team", "Your Community Team", "resident.reach", "V", "card", (OWN,), 101, 6),
    _w("r.lease", "Your Lease", "resident.lease", "V", "card", (OWN,), 102, 6),
    _w("r.reach", "How We Reach You", "resident.reach", "V", "card", (OWN,), 103, 6),
    _w(
        "r.community",
        "This Week In The Community",
        "resident.community",
        "V",
        "card",
        (OWN,),
        104,
        6,
    ),
    _w("r.amenities", "Packages And Amenities", "resident.amenities", "V", "card", (OWN,), 105, 6),
    _w("r.review", "Tell Us How We Are Doing", "resident.review", "A", "card", (OWN,), 106, 6),
    # Guest door ---------------------------------------------------------------------------
    _w("g.stay", "Your Stay", "guest.stay", "V", "card", (OWN,), 110, 12),
    _w("g.prearrival", "Before You Arrive", "guest.prearrival", "V", "card", (OWN,), 111, 6),
    _w("g.key", "Check-In And Key", "guest.checkin", "V", "card", (OWN,), 112, 6),
    _w("g.desk", "Front Desk", "guest.requests", "V", "card", (OWN,), 111, 6),
    _w("g.requests", "Anything You Need", "guest.requests", "V", "card", (OWN,), 113, 6),
    _w("g.folio", "Your Folio", "guest.folio", "V", "card", (OWN,), 114, 6),
    # Owner door ---------------------------------------------------------------------------
    _w("o.performance", "Your Properties", "owner.performance", "V", "card", (OWN,), 120, 12),
    _w("o.contact", "Your Asset Manager", "owner.performance", "V", "card", (OWN,), 120, 4),
    _w("o.statements", "Statements", "owner.statements", "V", "card", (OWN,), 121),
    _w("o.distributions", "Distributions", "owner.distributions", "V", "card", (OWN,), 122),
    _w("o.approvals", "Waiting For Your Approval", "owner.approvals", "V", "card", (OWN,), 123),
    _w("o.documents", "Documents", "owner.documents", "V", "card", (OWN,), 124, 12),
    # Investor door ------------------------------------------------------------------------
    _w("i.capital", "Your Capital Account", "investor.capital", "V", "card", (OWN,), 130, 8),
    _w(
        "i.distributions",
        "Distributions And Calls",
        "investor.distributions",
        "V",
        "card",
        (OWN,),
        131,
    ),
    _w("i.reports", "Quarterly Reports", "investor.reports", "V", "card", (OWN,), 132),
    _w("i.updates", "From The Sponsor", "investor.updates", "V", "card", (OWN,), 133),
    _w(
        "i.documents", "Tax Documents And Data Room", "investor.documents", "V", "card", (OWN,), 134
    ),
    # Vendor door --------------------------------------------------------------------------
    _w("v.work", "Your Work Orders", "vendor.work", "V", "card", (OWN,), 140, 8),
    _w("v.contacts", "Your Property Contacts", "vendor.work", "V", "card", (OWN,), 140, 4),
    _w("v.compliance", "Insurance And Agreements", "vendor.compliance", "V", "card", (OWN,), 141),
    _w(
        "v.invoices",
        "Invoices",
        "vendor.invoices",
        "V",
        "card",
        (OWN,),
        142,
        6,
        ("vendor.invoices", "A", "Submit Invoice"),
    ),
    _w("v.payments", "Payment Status", "vendor.payments", "V", "card", (OWN,), 143, 6),
    _w("v.bids", "Open Bids", "vendor.bids", "V", "card", (OWN,), 144, 12),
)

BY_WIDGET: dict[str, Widget] = {w.key: w for w in WIDGETS}


def allowed(rights: dict[str, str], scope: str) -> list[Widget]:
    """Every widget a role with these rights and this scope may see, in rank order."""
    out = [w for w in WIDGETS if scope in w.scopes and w.right in rights.get(w.feature, "")]
    return sorted(out, key=lambda w: w.rank)


@dataclass(frozen=True)
class Dashboard:
    strip: list[Widget]
    cards: list[Widget]
    more: list[Widget]
    actions: list[tuple[str, str]]  # (widget key, label) the role may take from a card


def assemble(
    rights: dict[str, str],
    scope: str,
    focus: tuple[str, ...] = (),
    pinned: tuple[str, ...] = (),
) -> Dashboard:
    """The dashboard for a role. A person's own pinned widgets come first, then widgets of
    the role's focus modules, then the rest, each in rank order."""
    ws = allowed(rights, scope)
    order = {k: i for i, k in enumerate(pinned)}
    ws.sort(
        key=lambda w: (
            order.get(w.key, len(order)),
            0 if BY_KEY[w.feature].module in focus else 1,
            w.rank,
        )
    )
    kpis = [w for w in ws if w.kind == "kpi"]
    cards = [w for w in ws if w.kind == "card"]
    actions = [
        (w.key, w.action[2])
        for w in cards
        if w.action and w.action[1] in rights.get(w.action[0], "")
    ]
    return Dashboard(
        strip=kpis[:KPI_STRIP],
        cards=cards[:DEFAULT_CARDS],
        more=kpis[KPI_STRIP:] + cards[DEFAULT_CARDS:],
        actions=actions,
    )
