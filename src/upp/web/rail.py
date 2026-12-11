"""The console sidebar as a tree (decision 0044): sections that fold, pages that carry their
own sub-pages, and the branch holding the page in view always open.

The rail is data, not markup, so the template draws every level the same way and the role
editor can later hide an entry by its key. What is folded is a display preference kept in
one cookie, read here so the page arrives already drawn the way it was left (no flash), and
written by console.js in place or by /team/rail/fold without script.

Ara 2026-12-10 (decision 0078): sections by function (Operate, Property, Marketing,
Communications, Accounting, Portfolio, Insight, Administration), none named for a property,
and pages nested to any depth, so the property's records read Properties > Units > Assets >
Residents.

Defaults: a section is open, a page's sub-pages are closed, except the Property hierarchy,
which starts open. The cookie lists only the keys
flipped from their default, so a new section or sub-page arrives in its default state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

FOLD_COOKIE = "upp_rail_fold"
SEP = "."


@dataclass(frozen=True)
class Entry:
    key: str
    label: str
    href: str
    nav: str | None = None  # the page key a screen passes to _base, when it owns the entry
    count: str | None = None  # a nav_counts key, or "properties" / "assets"
    rail_only: bool = True  # False = also a tab on the phone tab bar
    paths: tuple[str, ...] = ()  # extra paths that belong to this entry
    children: tuple[Entry, ...] = ()
    hide_zero: bool = False  # a count shown only when there is something to do
    open_default: bool = False  # its sub-pages start open (the Property hierarchy)


@dataclass(frozen=True)
class Section:
    key: str
    label: str  # "{property}" is replaced by the property in view
    entries: tuple[Entry, ...] = field(default_factory=tuple)


TREE: tuple[Section, ...] = (
    # The primary mission first: the experience the platform exists to deliver (decision 0071).
    Section(
        "pursuit",
        "The Uncommon Pursuit",
        (
            Entry(
                "experience",
                "Experience Delivery",
                "/team/experience",
                "experience",
                children=(Entry("canon", "Canon Library", "/team/experience/canon", "canon"),),
            ),
        ),
    ),
    Section(
        "operate",
        "Operate",
        (
            Entry("today", "Today", "/team", "today", rail_only=False),
            Entry("field", "Field Mode", "/field", "field"),
            Entry(
                "requests",
                "Service",
                "/team/requests",
                "requests",
                "requests",
                rail_only=False,
                children=(
                    Entry("intake", "Intake", "/team/intake", "intake", "intake", hide_zero=True),
                    Entry("walks", "Unit Inspections", "/team/walks", "walks"),
                ),
            ),
            Entry(
                "maintenance",
                "Maintenance",
                "/team/maintenance",
                "maintenance",
                "pm_overdue",
                hide_zero=True,
                children=(
                    Entry("parts", "Parts", "/team/maintenance/parts"),
                    Entry("orders", "Purchase Orders", "/team/maintenance/orders"),
                ),
            ),
            Entry("vendors", "Vendors", "/team/vendors", "vendors", "vendors"),
            Entry(
                "frontdesk",
                "Front Desk",
                "/team/front-desk",
                "frontdesk",
                "packages",
                hide_zero=True,
                children=(Entry("stays", "Stays", "/team/stays", "stays"),),
            ),
            Entry("digest", "Daily Digest", "/team/digest", "digest"),
        ),
    ),
    # Ara 2026-12-10: no section named for a property or an asset; the property's records
    # read as one hierarchy, Property > Units > Assets > Residents (decision 0078).
    Section(
        "property",
        "Property",
        (
            Entry(
                "properties",
                "Properties",
                "/team/properties",
                "properties",
                "properties",
                open_default=True,
                children=(
                    Entry(
                        "sites",
                        "Units",
                        "/team/sites",
                        "sites",
                        "sites",
                        rail_only=False,
                        paths=("/team/unit-types",),
                        open_default=True,
                        children=(
                            Entry(
                                "assets",
                                "Assets",
                                "/team/assets",
                                "assets",
                                "assets",
                                open_default=True,
                                children=(
                                    Entry("homes", "Homes", "/team/homes"),
                                    Entry(
                                        "residents",
                                        "Residents",
                                        "/team/residents",
                                        "residents",
                                        "residents",
                                        False,
                                        paths=("/team/households",),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            Entry(
                "community",
                "Property Overview",
                "/team/community",
                "community",
                rail_only=False,
                children=(
                    Entry("sitemap", "Site Map", "/team/sitemap"),
                    Entry("amenities", "Amenities", "/team/amenities", "amenities", "amenities"),
                    Entry("community_benchmarks", "Benchmarks", "/team/community/benchmarks"),
                    Entry(
                        "fairhousing",
                        "Fair Housing",
                        "/team/fair-housing",
                        "fairhousing",
                        "accommodations",
                        hide_zero=True,
                    ),
                ),
            ),
        ),
    ),
    Section(
        "marketing",
        "Marketing",
        (
            Entry("prospects", "Prospects", "/team/prospects", "prospects"),
            Entry("reviews", "Reviews", "/team/community/reviews"),
            Entry("market", "Market Comparables", "/team/community/market"),
        ),
    ),
    Section(
        "comms",
        "Communications",
        (
            Entry(
                "inbox",
                "Email",
                "/team/inbox",
                "inbox",
                children=(Entry("signatures", "Signatures", "/team/signatures", "signatures"),),
            ),
            Entry("texts", "Text", "/team/texts", "texts"),
            Entry("calls", "Calls", "/team/calls", "calls"),
            Entry("broadcasts", "Broadcasts", "/team/broadcasts", "broadcasts"),
            Entry("notifications", "Notifications", "/team/notifications", "notifications"),
            Entry("translations", "Translations", "/team/translations", "translations"),
        ),
    ),
    Section(
        "accounting",
        "Accounting",
        (
            Entry(
                "ledger",
                "General Ledger",
                "/team/ledger",
                "ledger",
                children=(
                    Entry("journal", "Journal Entries", "/team/ledger/journal"),
                    Entry("chart", "Chart Of Accounts", "/team/ledger/accounts"),
                    Entry("books", "Trial Balance", "/team/community/books", "books"),
                    Entry("banks", "Bank Accounts", "/team/ledger/banks", "banks"),
                ),
            ),
            Entry(
                "payables",
                "Accounts Payable",
                "/team/payables",
                "payables",
                "ap_waiting",
                hide_zero=True,
                children=(
                    Entry(
                        "payment_requests",
                        "Payment Requests",
                        "/team/payables/requests",
                        "payment_requests",
                    ),
                ),
            ),
            Entry(
                "balances",
                "Accounts Receivable",
                "/team/balances",
                "balances",
                "owing",
                children=(
                    Entry("billing", "Billing", "/team/billing", "billing"),
                    Entry(
                        "card_payments",
                        "Card Payments",
                        "/team/card-payments",
                        "card_payments",
                        children=(
                            Entry("onboarding", "Onboarding", "/team/card-payments/onboarding"),
                        ),
                    ),
                ),
            ),
            Entry(
                "close",
                "Closing Periods",
                "/team/close",
                "close",
                "close_waiting",
                hide_zero=True,
            ),
            Entry("currency", "Currency", "/team/currency", "currency"),
        ),
    ),
    Section(
        "portfolio",
        "Portfolio",
        (
            Entry("portfolio", "Overview", "/team/portfolio", nav="portfolio"),
            Entry("owners", "Owners", "/team/owners", "owners", "owners"),
            Entry("entities", "Entities", "/team/entities", "entities"),
            Entry("benchmarks", "Benchmarks", "/team/benchmarks", "benchmarks"),
        ),
    ),
    Section(
        "insight",
        "Insight",
        (
            Entry("reports", "Reports", "/team/reports", "reports"),
            Entry("surveys", "Surveys", "/team/surveys", "surveys", "follow_ups", hide_zero=True),
            Entry("polls", "Polls", "/team/polls", "polls", "polls", hide_zero=True),
            Entry("ask", "Ask", "/team/ask", "ask"),
            Entry("ai", "AI Drafts", "/team/ai", "ai", "ai_drafts", hide_zero=True),
        ),
    ),
    Section(
        "admin",
        "Administration",
        (
            Entry("people", "Team Members And Access", "/team/admin/people", "people"),
            Entry("roles", "Roles And Permissions", "/team/admin/roles", "roles"),
            Entry("ai_controls", "AI Controls", "/team/ai/controls", "ai_controls"),
            Entry("api", "API Access", "/team/admin/api", "api"),
            Entry("fields", "Custom Fields", "/team/admin/fields", "fields"),
        ),
    ),
    # Every team member sees Process Help; each chart opens with View on its own feature
    # (decision 0080).
    Section("help", "Help", (Entry("help", "Process Help", "/team/help", "help"),)),
)

# The catalog feature whose View shows each entry (decision 0040, upp.access.catalog). An
# entry not listed here (Today) is shown to every team member.
FEATURES = {
    "experience": "experience.delivery",
    "canon": "experience.delivery",
    "portfolio": "portfolio.overview",
    "properties": "portfolio.properties",
    "owners": "portfolio.owners",
    "entities": "admin.entities",
    "homes": "units.homes",
    "prospects": "leasing.prospects",
    "stays": "leasing.reservations",
    "journal": "acct.journal",
    "chart": "acct.journal",
    "fields": "admin.fields",
    "sites": "units.sites",
    "residents": "residents.households",
    "vendors": "service.vendors",
    "assets": "units.equipment",
    "field": "service.field",
    "requests": "service.requests",
    "intake": "service.intake",
    "walks": "service.inspections",
    "maintenance": "service.preventive",
    "parts": "service.parts",
    "orders": "service.purchasing",
    "frontdesk": "service.frontdesk",
    "digest": "comms.digest",
    "calls": "comms.calls",
    "inbox": "comms.inbox",
    "signatures": "comms.signatures",
    "broadcasts": "comms.broadcasts",
    "notifications": "comms.notifications",
    "billing": "acct.billing",
    "community": "portfolio.properties",
    "sitemap": "units.sitemap",
    "reviews": "portfolio.reviews",
    "market": "portfolio.market",
    "community_benchmarks": "portfolio.benchmarks",
    "amenities": "service.amenities",
    "fairhousing": "compliance.fair_housing",
    "balances": "residents.collections",
    "ledger": "acct.gl",
    "books": "acct.trial_balance",
    "payables": "acct.payables",
    "payment_requests": "acct.vendor_payments",
    "close": "acct.close",
    "currency": "acct.currency",
    "translations": "comms.translations",
    "texts": "comms.messages",
    "card_payments": "pay.card",
    "onboarding": "pay.merchant",
    "reports": "insight.reports",
    "benchmarks": "portfolio.benchmarks",
    "surveys": "insight.surveys",
    "polls": "insight.polls",
    "roles": "admin.roles",
    "people": "admin.people",
    "banks": "acct.bank_rec",
    "ask": "ai.copilot",
    "ai": "ai.review",
    "ai_controls": "admin.ai",
    "api": "admin.api",
}


def walk(entries: tuple[Entry, ...] | None = None) -> list[Entry]:
    """Every entry at every depth, parents before their sub-pages."""
    if entries is None:
        return [x for sec in TREE for x in walk(sec.entries)]
    return [x for e in entries for x in (e, *walk(e.children))]


SECTION_KEYS = frozenset(s.key for s in TREE)
PARENT_KEYS = frozenset(e.key for e in walk() if e.children)
OPEN_KEYS = frozenset(e.key for e in walk() if e.children and e.open_default)
FOLD_KEYS = SECTION_KEYS | PARENT_KEYS


def flipped(cookie: str | None) -> set[str]:
    """The keys the person has flipped from their default; anything unknown is dropped."""
    return {k for k in (cookie or "").split(SEP) if k in FOLD_KEYS}


def flip(cookie: str | None, key: str) -> str:
    keys = flipped(cookie) ^ {key} if key in FOLD_KEYS else flipped(cookie)
    return SEP.join(sorted(keys))


def _owns(entry: Entry, path: str) -> bool:
    """The entry is the page in view: its own path, a deeper path under it, or one of its
    named extra paths. /team owns only itself."""
    for p in (entry.href, *entry.paths):
        if path == p or (p != "/team" and path.startswith(p + "/")):
            return True
    return False


def _count(entry: Entry, nc: dict, assets: list) -> Any:
    if entry.count == "properties":
        return len(assets)
    if entry.count == "assets":
        if nc.get("equipment") is None:
            return None
        return (nc.get("homes") or 0) + nc["equipment"]
    value = nc.get(entry.count) if entry.count else None
    return None if entry.hide_zero and not value else value


def build(
    path: str,
    nav: str | None,
    cookie: str | None,
    nc: dict,
    assets: list,
    prop: str | None = None,
    can: Callable[[str], bool] | None = None,
) -> list[dict]:
    """The rail as drawn for this page: each section and entry, at any depth, with its open
    state, the current page marked, and each parent that holds the current page marked as
    holding it. The deepest page that owns the path wins, so Reviews is current on
    /team/community/reviews and Trial Balance on /team/community/books. An entry whose
    feature the caller's roles cannot View is left out, its sub-pages with it, and a
    section left empty is not drawn (decision 0040). `prop` is kept for callers; no
    section is named for a property any more (decision 0078)."""
    flips = flipped(cookie)

    def shown(entry: Entry) -> bool:
        feature = FEATURES.get(entry.key)
        return can is None or feature is None or bool(can(feature))

    def prune(entries: tuple[Entry, ...]) -> list[tuple[Entry, list]]:
        """A page the caller cannot open is left out; its sub-pages they can open move up
        to its place, so Amenities stays reachable for a role without the property page."""
        out: list[tuple[Entry, list]] = []
        for e in entries:
            if shown(e):
                out.append((e, prune(e.children)))
            else:
                out.extend(prune(e.children))
        return out

    tree = [(sec, kept) for sec in TREE if (kept := prune(sec.entries))]

    def flat(nodes, depth=0):
        for e, kids in nodes:
            yield e, depth
            yield from flat(kids, depth + 1)

    every = [x for _, nodes in tree for x in flat(nodes)]
    owners = [(e, d) for e, d in every if _owns(e, path)]
    chosen = max(owners, key=lambda x: (len(x[0].href), x[1]))[0].key if owners else None
    if chosen is None:
        chosen = next((e.key for e, _ in every if e.nav is not None and e.nav == nav), None)

    def draw(nodes, depth=0) -> list[dict]:
        out = []
        for e, kids in nodes:
            children = draw(kids, depth + 1)
            holds = any(k["current"] or k["holds"] for k in children)
            default = e.open_default
            out.append(
                {
                    "key": e.key,
                    "label": e.label,
                    "href": e.href,
                    "rail_only": e.rail_only,
                    "count": _count(e, nc, assets),
                    "current": e.key == chosen,
                    "holds": holds,
                    "depth": depth,
                    "children": children,
                    "open": bool(children)
                    and (holds or e.key == chosen or (default != (e.key in flips))),
                }
            )
        return out

    sections = []
    for s, nodes in tree:
        entries = draw(nodes)
        holds = any(x["current"] or x["holds"] for x in entries)
        sections.append(
            {
                "key": s.key,
                "label": s.label,
                "entries": entries,
                "holds": holds,
                "open": holds or s.key not in flips,
            }
        )
    return sections
