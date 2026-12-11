"""Review comment (decision 0038): the console sidebar folds away and back, and every
page opens the way it was left. Synthetic community only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_rail"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def app(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield create_app(plain, ledger)
    plain.dispose()
    ledger.dispose()


def test_sidebar_folds_and_every_page_remembers(app):
    c = TestClient(app, base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    page = c.get("/team/portfolio").text
    assert 'class="console inst"' in page and 'aria-expanded="true"' in page
    assert 'aria-controls="console-rail"' in page and 'id="console-rail"' in page
    r = c.get("/team/rail?next=/team/sites", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/team/sites"
    assert "upp_rail=closed" in r.headers["set-cookie"]
    closed = c.get("/team/sites").text
    assert 'class="console inst rail-closed"' in closed and 'aria-expanded="false"' in closed
    assert "Show the sidebar" in closed
    again = c.get("/team/rail?next=https://elsewhere.example/", follow_redirects=False)
    assert again.headers["location"] == "/team/portfolio"  # never leaves the console
    assert "upp_rail=open" in again.headers["set-cookie"]
    assert 'class="console inst"' in c.get("/team/community").text


def test_sidebar_is_a_tree_that_folds_and_keeps_the_page_in_view_open(app):
    """Decision 0044: sections fold, pages carry their sub-pages, the branch holding the
    page in view is always drawn open, and every page opens the way the rail was left."""
    c = TestClient(app, base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    page = c.get("/team/community/reviews").text
    # The deepest page is current; its parent holds it and is drawn open.
    # Reviews is its own Marketing page now (decision 0078); Site Map sits under the
    # property's overview, which holds it.
    assert '<a class="rail-only" href="/team/community/reviews" aria-current="page">' in page
    assert 'href="/team/community" aria-current' not in page
    smap = c.get("/team/sitemap").text
    assert '<a class="rail-only sub d1" href="/team/sitemap" aria-current="page">' in smap
    assert (
        'class="ritem d0 holds"' in smap
        and 'aria-controls="rk-community" aria-expanded="true"' in smap
    )
    # Trial Balance lives under /team/community/books but belongs to General Ledger.
    books = c.get("/team/community/books").text
    assert 'href="/team/community/books" aria-current="page"' in books
    assert 'aria-controls="rk-ledger" aria-expanded="true"' in books
    # Sub-pages start closed away from their branch; sections start open.
    today = c.get("/team").text
    assert 'aria-controls="rk-ledger" aria-expanded="false"' in today
    assert 'aria-controls="rl-accounting" aria-expanded="true"' in today
    # Fold a section and open a page's sub-pages without script; the cookie keeps both.
    r = c.get("/team/rail/fold?key=accounting&next=/team", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/team"
    assert "upp_rail_fold=accounting" in r.headers["set-cookie"]
    c.get("/team/rail/fold?key=requests&next=/team", follow_redirects=False)
    after = c.get("/team/residents").text
    assert 'class="rgroup folded"' in after
    assert 'aria-controls="rl-accounting" aria-expanded="false"' in after
    assert 'aria-controls="rk-requests" aria-expanded="true"' in after
    # The section holding the page in view opens even when folded.
    assert 'aria-controls="rl-accounting" aria-expanded="true"' in c.get("/team/ledger").text
    # Unknown keys and outside addresses change nothing.
    odd = c.get("/team/rail/fold?key=nope&next=https://elsewhere.example/", follow_redirects=False)
    assert odd.headers["location"] == "/team/portfolio"
    assert "accounting" in odd.headers["set-cookie"] and "nope" not in odd.headers["set-cookie"]
    # The phone tab bar keeps its five tabs: only rail-only links are hidden there.
    for h in ("/team/sites", "/team/residents", "/team", "/team/requests", "/team/community"):
        tag = re.search(rf'<a(?: class="([^"]*)")? href="{h}"', after)
        assert tag and "rail-only" not in (tag.group(1) or ""), h


def test_rail_tree_rules():
    from upp.web import rail

    assert rail.flip(None, "accounting") == "accounting"
    assert rail.flip("accounting", "accounting") == ""
    assert rail.flip("accounting.bogus", "ledger") == "accounting.ledger"
    secs = rail.build("/team/unit-types/x", "sites", "", {"sites": 3}, [], "Kingsbrook")

    def every(entries):
        for e in entries:
            yield e
            yield from every(e["children"])

    units = next(e for s in secs for e in every(s["entries"]) if e["key"] == "sites")
    assert units["current"] and units["count"] == 3
    # No section is named for the property in view (decision 0078).
    assert next(s for s in secs if s["key"] == "property")["label"] == "Property"
    deep = rail.build("/team/residents", "residents", "", {}, [], None)
    prop = next(s for s in deep if s["key"] == "property")["entries"][0]
    assert prop["key"] == "properties" and prop["open"] and prop["holds"]
    units = prop["children"][0]
    assert units["key"] == "sites" and units["children"][0]["key"] == "assets"
    assert [k["key"] for k in units["children"][0]["children"]] == ["homes", "residents"]
    assert units["children"][0]["children"][1]["current"]
    # The Property hierarchy starts open; a flip in the cookie closes it.
    closed = rail.build("/team", "today", "properties", {}, [], None)
    assert not next(s for s in closed if s["key"] == "property")["entries"][0]["open"]


def test_every_rail_entry_names_a_real_feature_and_follows_rights():
    """Decision 0040: an entry the caller's roles cannot View is left out with its
    sub-pages, and a section left empty is not drawn."""
    from upp.access import catalog
    from upp.web import rail

    known = {f.key for f in catalog.FEATURES}
    assert set(rail.FEATURES.values()) <= known
    every = {e.key for e in rail.walk()}
    # Today and Process Help are every team member's; each chart checks its own feature
    # (decision 0080).
    assert set(rail.FEATURES) <= every and every - set(rail.FEATURES) == {"today", "help"}

    def no_books(feature):
        return feature not in {
            "acct.gl",
            "acct.trial_balance",
            "acct.payables",
            "acct.vendor_payments",
            "acct.close",
            "acct.currency",
            "pay.card",
            "admin.roles",
            "admin.ai",
            "admin.api",
            "acct.journal",
            "admin.fields",
            "acct.billing",
            "residents.collections",
            "pay.merchant",
            "acct.bank_rec",
            "admin.people",
        }

    secs = rail.build("/team", "today", "", {}, [], None, no_books)
    keys = {s["key"] for s in secs}
    assert "accounting" not in keys and "admin" not in keys and "operate" in keys
    allowed = rail.build("/team", "today", "", {}, [], None, lambda f: True)
    assert {"accounting", "admin"} <= {s["key"] for s in allowed}
