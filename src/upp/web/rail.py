"""The console sidebar as a tree (decision 0044): sections that fold, pages that carry their
own sub-pages, and the branch holding the page in view always open.

The rail is data, not markup, so the template draws every level the same way and the role
editor can later hide an entry by its key. What is folded is a display preference kept in
one cookie, read here so the page arrives already drawn the way it was left (no flash), and
written by console.js in place or by /team/rail/fold without script.

Defaults: a section is open, a page's sub-pages are closed. The cookie lists only the keys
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
        "portfolio",
        "Portfolio",
        (
            Entry("portfolio", "Overview", "/team/portfolio", nav="portfolio"),
            Entry("properties", "Properties", "/team/properties", "properties", "properties"),
            Entry("owners", "Owners", "/team/owners", "owners", "owners"),
            Entry("entities", "Entities", "/team/entities", "entities"),
            Entry(
                "sites",
                "Units",
                "/team/sites",
                "sites",
                "sites",
                rail_only=False,
                paths=("/team/unit-types",),
                children=(Entry("homes", "Homes", "/team/homes"),),
            ),
            Entry(
                "residents",
                "Residents",
                "/team/residents",
                "residents",
                "residents",
                False,
                paths=("/team/households",),
                children=(
                    Entry("prospects", "Prospects", "/team/prospects", "prospects"),
                    Entry("stays", "Stays", "/team/stays", "stays"),
                ),
            ),
            Entry("vendors", "Vendors", "/team/vendors", "vendors", "vendors"),
            Entry("assets", "Assets", "/team/assets", "assets", "assets"),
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
            Entry(
                "frontdesk",
                "Front Desk",
                "/team/front-desk",
                "frontdesk",
                "packages",
                hide_zero=True,
            ),
            Entry("digest", "Daily Digest", "/team/digest", "digest"),
            Entry(
                "inbox",
                "Email",
                "/team/inbox",
                "inbox",
                children=(Entry("signatures", "Signatures", "/team/signatures", "signatures"),),
            ),
            Entry("calls", "Calls", "/team/calls", "calls"),
            Entry("broadcasts", "Broadcasts", "/team/broadcasts", "broadcasts"),
            Entry("translations", "Translations", "/team/translations", "translations"),
            Entry("billing", "Billing", "/team/billing", "billing"),
        ),
    ),
    Section(
        "property",
        "{property}",
        (
            Entry(
                "community",
                "Community",
                "/team/community",
                "community",
                rail_only=False,
                children=(
                    Entry("sitemap", "Site Map", "/team/sitemap"),
                    Entry("reviews", "Reviews", "/team/community/reviews"),
                    Entry("market", "Market", "/team/community/market"),
                    Entry("community_benchmarks", "Benchmarks", "/team/community/benchmarks"),
                ),
            ),
            Entry("amenities", "Amenities", "/team/amenities", "amenities", "amenities"),
            Entry(
                "fairhousing",
                "Fair Housing",
                "/team/fair-housing",
                "fairhousing",
                "accommodations",
                hide_zero=True,
            ),  # fmt: skip
            Entry("balances", "Open Balance", "/team/balances", "balances", "owing"),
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
                    Entry("books", "Trial Balance", "/team/community/books", "books"),
                    Entry("journal", "Journal Entries", "/team/ledger/journal"),
                    Entry("chart", "Chart Of Accounts", "/team/ledger/accounts"),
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
                "close", "Month-End Close", "/team/close", "close", "close_waiting", hide_zero=True
            ),  # fmt: skip
            Entry("currency", "Currency", "/team/currency", "currency"),
            Entry(
                "card_payments",
                "Card Payments",
                "/team/card-payments",
                "card_payments",
                children=(Entry("onboarding", "Onboarding", "/team/card-payments/onboarding"),),
            ),
        ),
    ),
    Section(
        "insight",
        "Insight",
        (
            Entry("reports", "Reports", "/team/reports", "reports"),
            Entry("benchmarks", "Benchmarks", "/team/benchmarks", "benchmarks"),
            Entry("surveys", "Surveys", "/team/surveys", "surveys", "follow_ups", hide_zero=True),
            Entry("polls", "Polls", "/team/polls", "polls", "polls", hide_zero=True),
            Entry("ask", "Ask", "/team/ask", "ask"),
            Entry("ai", "AI Drafts", "/team/ai", "ai", "ai_drafts", hide_zero=True),
        ),
    ),
)

TREE = TREE + (
    Section(
        "admin",
        "Administration",
        (
            Entry("roles", "Roles And Permissions", "/team/admin/roles", "roles"),
            Entry("ai_controls", "AI Controls", "/team/ai/controls", "ai_controls"),
            Entry("api", "API Access", "/team/admin/api", "api"),
            Entry("fields", "Custom Fields", "/team/admin/fields", "fields"),
        ),
    ),
    # Every team member sees Process Help; each chart opens with View on its own feature
    # (decision 0078).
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
    "card_payments": "pay.card",
    "onboarding": "pay.merchant",
    "reports": "insight.reports",
    "benchmarks": "portfolio.benchmarks",
    "surveys": "insight.surveys",
    "polls": "insight.polls",
    "roles": "admin.roles",
    "ask": "ai.copilot",
    "ai": "ai.review",
    "ai_controls": "admin.ai",
    "api": "admin.api",
}

SECTION_KEYS = frozenset(s.key for s in TREE)
PARENT_KEYS = frozenset(e.key for s in TREE for e in s.entries if e.children)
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
    prop: str | None,
    can: Callable[[str], bool] | None = None,
) -> list[dict]:
    """The rail as drawn for this page: each section and entry with its open state, the
    current page marked, and each parent that holds the current page marked as holding it.
    The deepest match wins, so Reviews is current on /team/community/reviews, not
    Community. An entry whose feature the caller's roles cannot View is left out, its
    sub-pages with it, and a section left empty is not drawn (decision 0040)."""
    flips = flipped(cookie)

    def shown(entry: Entry) -> bool:
        feature = FEATURES.get(entry.key)
        return can is None or feature is None or bool(can(feature))

    tree = []
    for sec in TREE:
        es = [(e, [c for c in e.children if shown(c)]) for e in sec.entries if shown(e)]
        if es:
            tree.append((sec, es))

    def current(entry: Entry) -> bool:
        return _owns(entry, path) or (entry.nav is not None and entry.nav == nav)

    # One entry is current: a sub-page that owns the path beats its parent (Trial Balance
    # lives under /team/community/books), then a page by path or by its nav key.
    every = [(e, c) for _, es in tree for e, kids in es for c in kids]
    chosen = next((c.key for _, c in every if _owns(c, path)), None)
    if chosen is None:
        chosen = next((e.key for _, es in tree for e, _k in es if current(e)), None)
    if chosen is None:
        chosen = next((c.key for _, c in every if c.nav and c.nav == nav), None)

    sections = []
    for s, es in tree:
        entries = []
        for e, children in es:
            kids = [
                {"key": c.key, "label": c.label, "href": c.href, "current": c.key == chosen}
                for c in children
            ]
            holds = any(k["current"] for k in kids)
            entries.append(
                {
                    "key": e.key,
                    "label": e.label,
                    "href": e.href,
                    "rail_only": e.rail_only,
                    "count": _count(e, nc, assets),
                    "current": e.key == chosen,
                    "holds": holds,
                    "children": kids,
                    "open": bool(kids) and (holds or e.key == chosen or (e.key in flips)),
                }
            )
        holds = any(x["current"] or x["holds"] for x in entries)
        sections.append(
            {
                "key": s.key,
                "label": s.label.replace("{property}", prop or "Property"),
                "entries": entries,
                "holds": holds,
                "open": holds or s.key not in flips,
            }
        )
    return sections
