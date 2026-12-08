# ruff: noqa: F811  (the shared `world` fixture is imported, then requested by name)
"""The detail screens (decision 0012): every list row and figure in the team console opens a
record, every figure on a record agrees with the ledger, and row-level security still
decides who may open it. Synthetic Kingsbrook only."""

from __future__ import annotations

import re
from decimal import Decimal

from tests.test_web import TEAM, client, csrf, q, resident, world  # noqa: F401  (world is a fixture)


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def money(value) -> str:
    v = Decimal(value)
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def test_the_community_screen_shows_occupancy_and_the_books(world):
    team = client(world, TEAM)
    page = team.get("/team/community")
    assert page.status_code == 200
    body = text_of(page.text)
    lots = q(world, "SELECT count(*) FROM inventory.space WHERE space_type = 'lot'")
    assert f"{lots} home sites" in body
    deposits = q(
        world,
        "SELECT -sum(j.signed_amount) FROM ledger.journal_line j JOIN ledger.account a "
        "ON a.id = j.account_id WHERE lower(a.name) = 'security deposits held'",
    )
    assert money(deposits) in body
    for link in ("/team/balances", "/team/sites", "/team/community/books", "/team/requests"):
        assert f'href="{link}' in page.text


def test_the_trial_balance_is_in_balance(world):
    body = text_of(client(world, TEAM).get("/team/community/books").text)
    assert "In balance" in body
    assert "resident receivables" in body.lower()


def test_the_open_balance_adds_up_to_the_ledger(world):
    team = client(world, TEAM)
    body = text_of(team.get("/team/balances").text)
    receivable = q(
        world,
        "SELECT sum(signed_amount) FROM ledger.journal_line WHERE account_type = 'RECEIVABLE'",
    )
    owed = q(
        world,
        "SELECT sum(b) FROM (SELECT sum(signed_amount) AS b FROM ledger.journal_line "
        "WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL "
        "GROUP BY agreement_id) x WHERE b > 0",
    )
    assert money(receivable) in body  # the ledger's total
    assert money(owed) in body  # the households' total, drilled into
    # Today's figure opens this screen and is the same figure, former residents included.
    today = team.get("/team").text
    assert 'href="/team/balances"' in today
    assert money(owed) in text_of(today)
    assert "former resident" in body


def test_every_household_row_opens_its_statement_with_the_carried_balance(world):
    team = client(world, TEAM)
    page = team.get("/team/balances")
    first = re.search(r'href="(/team/residents/[0-9a-f-]+/statement)"', page.text).group(1)
    statement = text_of(team.get(first).text)
    assert "Balance carried over" in statement
    assert "From Rent Manager at conversion" in statement


def test_home_sites_list_and_detail_with_the_home_and_neighbours(world):
    team = client(world, TEAM)
    listing = team.get("/team/sites")
    assert listing.status_code == 200
    occupied = q(
        world,
        "SELECT hp.lot_id FROM inventory.home_placement hp JOIN inventory.occupancy_claim oc "
        "ON oc.space_id = hp.lot_id AND oc.released_at IS NULL LIMIT 1",
    )
    assert f"/team/sites/{occupied}" in listing.text
    detail = team.get(f"/team/sites/{occupied}")
    body = text_of(detail.text)
    assert "The Home" in body and "Serial Number" in body and "DEMO" in body
    for words in (
        "Colors and Finishes",
        "Siding",
        "Rooms",
        "Home Details",
        "Site Details",
        "Lot Size",
        "Status History",
        "standard plan",
    ):
        assert words in body, words
    assert 'class="pager"' in detail.text
    assert re.search(r'href="/team/residents/[0-9a-f-]+"', detail.text)
    vacant = q(
        world,
        "SELECT s.id FROM inventory.space s WHERE s.space_type = 'lot' AND NOT EXISTS "
        "(SELECT 1 FROM inventory.occupancy_claim c WHERE c.space_id = s.id) LIMIT 1",
    )
    assert "This home site is open." in text_of(team.get(f"/team/sites/{vacant}").text)
    assert "Open" in text_of(team.get("/team/sites?show=vacant").text)


def test_the_lease_screen_shows_terms_signers_charges_and_the_filed_document(world):
    team = client(world, TEAM)
    agreement = q(world, "SELECT id FROM agreement.agreement WHERE status = 'active' LIMIT 1")
    page = team.get(f"/team/residents/{agreement}/lease")
    body = text_of(page.text)
    for words in ("Terms", "On the Lease", "Charges", "Versions", "Documents", "Signed"):
        assert words in body
    doc = re.search(r'href="(/team/documents/[0-9a-f-]+)\?', page.text).group(1)
    filed = team.get(doc)
    assert filed.status_code == 200
    assert "SHA-256" in filed.text


def test_the_household_overview_links_to_its_site_statement_and_lease(world):
    team = client(world, TEAM)
    agreement = q(world, "SELECT id FROM agreement.agreement WHERE status = 'active' LIMIT 1")
    page = team.get(f"/team/residents/{agreement}").text
    for part in ("/statement", "/lease"):
        assert f'href="/team/residents/{agreement}{part}"' in page
    assert re.search(r'href="/team/sites/[0-9a-f-]+"', page)
    assert "Household" in text_of(page)


def test_residents_cannot_open_the_team_detail_screens(world):
    login, home = resident(world, 0)
    me = client(world, login)
    for path in (
        "/team/community",
        "/team/balances",
        "/team/sites",
        f"/team/residents/{home.id}/statement",
        f"/team/residents/{home.id}/lease",
    ):
        assert me.get(path).url.path == "/", path


def test_a_record_outside_the_team_scope_is_not_found(world):
    team = client(world, TEAM)
    nobody = "00000000-0000-7000-8000-000000000000"
    for path in (
        f"/team/sites/{nobody}",
        f"/team/residents/{nobody}/statement",
        f"/team/residents/{nobody}/lease",
        f"/team/documents/{nobody}",
    ):
        assert team.get(path).status_code == 404, path


def test_the_resident_account_shows_the_balance_carried_over(world):
    login, _ = resident(world, 0)
    body = text_of(client(world, login).get("/account").text)
    balance = q(
        world,
        "SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j "
        "JOIN agreement.agreement_party ap ON ap.agreement_id = j.agreement_id "
        "JOIN identity.user_account u ON u.party_id = ap.party_id "
        "WHERE j.account_type = 'RECEIVABLE' AND u.login = :l",
        l=login,
    )
    if balance:
        assert "carried over" in body


def test_the_community_shows_designed_empty_states_never_blanks(world):
    body = text_of(client(world, TEAM).get("/team/community").text)
    for section in ("Location", "Ownership", "Utilities", "Amenities", "The team", "Documents"):
        assert section in body
    assert "None" not in body.split("Location", 1)[1][:400]


def test_a_team_member_can_edit_the_community_details(world):
    team = client(world, TEAM)
    page = team.get("/team/community/edit")
    assert page.status_code == 200 and "Edit Details" in page.text
    r = team.post(
        "/team/community/edit",
        data={
            "csrf": csrf(page.text),
            "opened_year": "1968",
            "acreage": "40.25",
            "age_qualified": "yes",
            "amenities": "Clubhouse\r\nPool\r\n\r\nDog park",
            "water": "submetered",
            "sewer": "not-a-choice",
            "website": "example.org",
            "description": "Tree-lined streets.",
        },
    )
    assert r.status_code == 200
    body = text_of(r.text)
    assert "1968" in body and "40.25" in body and "Dog park" in body
    assert q(world, "SELECT website FROM inventory.property_profile LIMIT 1") == (
        "https://example.org"
    )
    assert q(world, "SELECT sewer::text FROM inventory.property_profile LIMIT 1") is None


def test_the_community_edit_refuses_an_impossible_year(world):
    team = client(world, TEAM)
    page = team.get("/team/community/edit")
    r = team.post(
        "/team/community/edit",
        data={"csrf": csrf(page.text), "opened_year": "1492"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303) and "problem=number" in r.headers["location"]
    assert q(world, "SELECT opened_year FROM inventory.property_profile LIMIT 1") != 1492


def test_the_rail_counts_match_the_screens_they_open(world):
    team = client(world, TEAM)
    page = text_of(team.get("/team").text)
    sites = q(world, "SELECT count(*) FROM inventory.space WHERE space_type = 'lot'")
    assert f"Units {sites}" in page
    listed = team.get("/team/residents").text
    current = len(re.findall(r'<tr><td><a class="title u-fw-500" href="/team/residents/', listed))
    assert f"Residents {current}" in page


def test_lists_have_a_filter_bar_and_sortable_columns(world):
    team = client(world, TEAM)
    for url in ("/team/residents", "/team/sites"):
        html = team.get(url).text
        assert 'class="filterbar"' in html and 'class="table sortable' in html
        assert 'data-sort="num"' in html and 'href="' + url + '">Reset' in html
    assert team.get("/static/console.js").status_code == 200


def test_color_labels_show_on_the_site_list_and_the_household(world):
    team = client(world, TEAM)
    labelled = q(
        world,
        "SELECT la.record_id FROM governance.label_assignment la WHERE la.record_type = "
        "'agreement' LIMIT 1",
    )
    assert "Collections" in text_of(team.get(f"/team/residents/{labelled}").text)
    listing = team.get("/team/sites").text
    assert 'class="lbl"' in listing and "Make Ready" in text_of(listing)
    assert "style=" not in listing.split('class="lbl"')[1][:200]  # no inline style (CSP)
