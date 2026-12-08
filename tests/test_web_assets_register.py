"""Review pass PR D (decision 0028): the Portfolio rail opens to Properties, Owners and
Assets; the equipment register lists homes and equipment by kind with warranty and service
history; equipment is added at a home site or a place, retired with its reason, and named on
a request. Synthetic communities only."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_assets"
TEAM = "jordan@kingsbrook.example"


@pytest.fixture(scope="module")
def world(admin):
    from tests.conftest import TEST_URL

    _recreate(admin, DB, TEMPLATE)
    url = TEST_URL.set(database=DB).render_as_string(hide_password=False)
    plain, ledger = create_engine(url), ledger_engine(url)
    build(plain, ledger)
    yield {"app": create_app(plain, ledger), "plain": plain}
    plain.dispose()
    ledger.dispose()


def client(world) -> TestClient:
    c = TestClient(world["app"], base_url="https://testserver")
    assert c.post("/sign-in", data={"login": TEAM, "password": PASSWORD}).status_code == 200
    return c


def q(world, sql, **params):
    with world["plain"].connect() as c:
        return c.execute(text(sql), params).scalar()


def csrf(c, page) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)


def test_the_rail_opens_to_properties_owners_and_assets(world):
    c = client(world)
    page = c.get("/team/portfolio").text
    for href in (
        "/team/properties",
        "/team/owners",
        "/team/sites",
        "/team/residents",
        "/team/vendors",
        "/team/assets",
    ):
        assert f'href="{href}"' in page
    props = c.get("/team/properties").text
    assert "Kingsbrook" in props and "Kingsbrook Demonstration Holdings" in props
    owners = c.get("/team/owners").text
    assert "Kingsbrook Demonstration Holdings" in owners and "100%" in owners
    assert "homes owned by residents" in owners


def test_assets_lists_homes_and_equipment_by_kind(world):
    c = client(world)
    page = c.get("/team/assets").text
    assert "Clubhouse laundry" in page and "Washer 1" in page and "Home site" in page
    laundry = c.get("/team/assets?show=laundry").text
    assert (
        "Dryer 4" in laundry
        and "Water heater" not in laundry.split("<h2>Equipment")[1].split("</table>")[0]
    )
    homes = c.get("/team/assets?show=homes").text
    assert "<h2>Homes</h2>" in homes and "<h2>Equipment</h2>" not in homes
    found = c.get("/team/assets?q=DEMO-WA-002").text
    assert "Washer 2" in found and "Washer 3" not in found
    assert "Ends " in page  # a laundry warranty within 90 days


def test_equipment_is_added_named_on_a_request_and_retired(world):
    c = client(world)
    t = csrf(c, "/team/assets")
    site = q(
        world, "SELECT code FROM inventory.space WHERE space_type = 'lot' ORDER BY code LIMIT 1"
    )
    bad = c.post(
        "/team/assets/equipment",
        data={"csrf": t, "kind": "dryer", "owned_by": "community", "site": site, "place": "Both"},
        follow_redirects=False,
    )
    assert "problem=equipment" in bad.headers["location"]
    r = c.post(
        "/team/assets/equipment",
        data={
            "csrf": t,
            "kind": "dryer",
            "owned_by": "resident",
            "site": site,
            "make": "Brightwash",
            "serial_number": "TEST-DRY-1",
            "installed_on": "2024-01-02",
            "warranty_until": "2026-01-02",
        },
        follow_redirects=False,
    )
    assert r.headers["location"].endswith("done=equipment_added")
    url = r.headers["location"].split("?")[0]
    piece = url.rsplit("/", 1)[1]
    page = c.get(url).text
    assert "TEST-DRY-1" in page and "Ended" in page and f"Home site {site}" in page
    space = q(world, "SELECT space_id FROM inventory.equipment WHERE id = :e", e=piece)
    assert "Dryer" in c.get(f"/team/sites/{space}").text
    # Name it on a request: it joins the piece's service history.
    issue = q(world, "SELECT id FROM service.service_issue ORDER BY reported_at LIMIT 1")
    assert "About which piece" in c.get(f"/team/requests/{issue}").text
    r = c.post(
        f"/team/requests/{issue}/equipment",
        data={"csrf": t, "equipment_id": piece},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert f"/team/requests/{issue}" in c.get(url).text
    # Retire it, with its reason; it stays on the register.
    assert (
        "problem=retire"
        in c.post(f"{url}/retire", data={"csrf": t, "why": ""}, follow_redirects=False).headers[
            "location"
        ]
    )
    r = c.post(f"{url}/retire", data={"csrf": t, "why": "Replaced"}, follow_redirects=False)
    assert r.headers["location"].endswith("done=equipment_retired")
    assert "Retired" in c.get(url).text
    assert "TEST-DRY-1" not in c.get("/team/assets").text


def test_equipment_is_never_deleted_and_stays_at_its_own_property(world):
    e = q(world, "SELECT id FROM inventory.equipment LIMIT 1")
    with world["plain"].connect() as c, pytest.raises(DBAPIError):
        c.execute(text("DELETE FROM inventory.equipment WHERE id = :e"), {"e": e})
    other = q(
        world,
        "SELECT s.id FROM inventory.space s JOIN entity.entity e ON e.id = "
        "s.property_id WHERE e.shortcode <> (SELECT shortcode FROM entity.entity x JOIN "
        "inventory.equipment q ON q.property_id = x.id LIMIT 1) LIMIT 1",
    )
    if other is not None:
        with world["plain"].connect() as c, pytest.raises(DBAPIError):
            c.execute(
                text("UPDATE inventory.equipment SET space_id = :s, place = NULL WHERE id = :e"),
                {"s": other, "e": e},
            )


def test_vendor_register_flags_insurance_and_w9(world):
    c = client(world)
    page = c.get("/team/vendors").text
    assert "Demo Plumbing Co." in page and "Demo Appliance Service" in page
    assert "Lapsed" in page and "None on file" in page
    lapsed = c.get("/team/vendors?show=lapsed").text
    assert "Demo Appliance Service" in lapsed and "Demo Home Movers" in lapsed
    assert "Demo Plumbing Co." not in lapsed
    assert "Demo Lawn" in c.get("/team/vendors?show=no_w9").text
    plumber = q(
        world,
        "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = "
        "v.party_id WHERE p.organization_name = 'Demo Plumbing Co.'",
    )
    detail = c.get(f"/team/vendors/{plumber}").text
    assert "Work Orders" in detail and "A plumber" not in detail  # resident words stay theirs
    assert 'class="pill attn">Open' in detail


def test_add_renew_and_retire_a_vendor(world):
    c = client(world)
    token = csrf(c, "/team/vendors")
    r = c.post(
        "/team/vendors",
        data={"csrf": token, "name": "Demo Roofing", "trade": "roofing", "email": "bad"},
        follow_redirects=False,
    )
    assert "problem=vendor" in r.headers["location"]
    r = c.post(
        "/team/vendors",
        data={
            "csrf": token,
            "name": "Demo Roofing",
            "trade": "roofing",
            "phone": "(555) 555-0199",
            "w9_on_file": "no",
        },
        follow_redirects=False,
    )
    url = r.headers["location"].split("?")[0]
    assert "Missing" in c.get(url).text
    c.post(
        url + "/insurance",
        data={"csrf": token, "insurance_until": "2027-06-30", "w9_on_file": "yes"},
    )
    vid = url.rsplit("/", 1)[1]
    assert q(world, "SELECT w9_on_file FROM service.vendor WHERE id = :v", v=vid) is True
    c.post(url + "/retire", data={"csrf": token, "why": "Stopped roofing work"})
    assert q(world, "SELECT retired_why FROM service.vendor WHERE id = :v", v=vid)
    assert "Demo Roofing" not in c.get("/team/vendors").text
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(text("DELETE FROM service.vendor WHERE id = :v"), {"v": vid})


def test_the_asset_record_shows_the_site_plan_with_every_site_placed(world):
    c = client(world)
    page = c.get("/team/community").text
    assert 'class="plan"' in page and "/team/sitemap/plan/" in page
    sites = q(world, "SELECT count(*) FROM inventory.space WHERE space_type = 'lot'")
    full = c.get("/team/sitemap").text
    assert full.count('class="pin ') == sites
    assert f"<b>{sites}</b> of {sites} home sites placed" in full
    plan = re.search(r"/team/sitemap/plan/([0-9a-f-]+)", full).group(1)
    img = c.get(f"/team/sitemap/plan/{plan}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    owes = c.get("/team/sitemap?show=owes").text
    assert 0 < owes.count('class="pin owes"') == owes.count('class="pin ')


def test_a_new_plan_is_filed_and_a_site_moved(world):
    from upp.web.siteplan import demo_plan

    c = client(world)
    token = csrf(c, "/team/sitemap")
    bad = c.post(
        "/team/sitemap/plan",
        data={"csrf": token, "title": "Plat"},
        files={"plan": ("plat.pdf", b"%PDF-1.4 not an image", "application/pdf")},
        follow_redirects=False,
    )
    assert "problem=plan" in bad.headers["location"]
    r = c.post(
        "/team/sitemap/plan",
        data={"csrf": token, "title": "Recorded plat", "carry": "yes"},
        files={"plan": ("plat.png", demo_plan(10), "image/png")},
        follow_redirects=False,
    )
    assert "done=plan_filed" in r.headers["location"]
    assert q(world, "SELECT count(*) FROM inventory.site_plan WHERE superseded_at IS NULL") == 1
    assert q(world, "SELECT count(*) FROM inventory.site_plan") == 2
    full = c.get("/team/sitemap").text
    assert "Recorded plat" in full and "home sites placed" in full
    c.post("/team/sitemap/place", data={"csrf": token, "site": "001", "x": "0.5", "y": "0.5"})
    assert q(
        world,
        "SELECT pc.x FROM inventory.space_position_current pc JOIN inventory.site_plan p "
        "ON p.id = pc.plan_id AND p.superseded_at IS NULL JOIN inventory.space s "
        "ON s.id = pc.space_id WHERE s.code = '001'",
    ) == Decimal("0.50000")
    bad = c.post(
        "/team/sitemap/place",
        data={"csrf": token, "site": "001", "x": "1.5", "y": "0.5"},
        follow_redirects=False,
    )
    assert "problem=place" in bad.headers["location"]
    with world["plain"].begin() as conn, pytest.raises(DBAPIError):
        conn.execute(text("DELETE FROM inventory.space_position"))
