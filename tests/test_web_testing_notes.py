"""Ara's testing notes of 2026-12-10 (decision 0078): confirmation before every change, the
sidebar hierarchy, the Text page, vendor contact details, views and saved views.
Synthetic Kingsbrook only."""

# ruff: noqa: F811  (the shared `world` fixture is imported, then requested by name)

from __future__ import annotations

import re

from tests.test_web import TEAM, client, csrf, q, world  # noqa: F401  (world is a fixture)
from upp.web.confirm import describe
from upp.web.demo import PRINCIPAL


def _vendor_id(world) -> str:
    return str(
        q(
            world,
            "SELECT v.id FROM service.vendor v JOIN identity.party p ON p.id = v.party_id "
            "WHERE p.organization_name = 'Demo Plumbing Co.'",
        )
    )


def test_every_console_form_carries_the_confirmation_mark(world):
    c = client(world, PRINCIPAL)
    for path in ("/team/vendors", "/team/residents", "/team/sites", "/team/texts"):
        html = c.get(path).text
        for form in re.findall(r"<form[^>]*method=\"post\".*?</form>", html, flags=re.S):
            if 'action="/sign-out"' in form:
                continue
            assert 'name="_confirm"' in form, (path, form[:120])


def test_a_change_sent_without_its_confirmation_is_asked_on_the_server(world):
    c = client(world, PRINCIPAL)
    vid = _vendor_id(world)
    token = csrf(c.get(f"/team/vendors/{vid}/edit").text)
    data = {"csrf": token, "_confirm": "1", "name": "Demo Plumbing Co.", "trade": "plumbing",
            "city": "Lansing", "region": "MI", "country": "US"}  # fmt: skip
    r = c.post(f"/team/vendors/{vid}/edit", data=data, follow_redirects=False)
    # Not saved: the confirmation page carries every field forward.
    assert r.status_code == 200 and "Please Confirm: Save Changes" in r.text
    assert 'name="city" value="Lansing"' in r.text and 'name="_confirmed" value="1"' in r.text
    assert q(world, "SELECT city FROM service.vendor WHERE id = :v", v=vid) is None
    # Confirmed: saved.
    r = c.post(f"/team/vendors/{vid}/edit", data={**data, "_confirmed": "1"},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert q(world, "SELECT city FROM service.vendor WHERE id = :v", v=vid) == "Lansing"


def test_the_confirmation_names_the_action():
    assert describe("/team/vendors") == ("Add", "Vendors", False)
    assert describe("/team/vendors/01a2-0000/retire")[0] == "Retire"
    assert describe("/team/vendors/01a26618-2a1a-764d-ac34-de33bb46725c/retire") == (
        "Retire",
        "Vendors",
        True,
    )
    assert describe("/team/maintenance/parts/01a26618-2a1a-764d-ac34-de33bb46725c/edit")[0] == (
        "Save Changes"
    )


def test_the_sidebar_reads_by_function_and_nests_the_property(world):
    c = client(world, TEAM)
    html = c.get("/team/residents").text
    assert ">Property<i" in html and ">Kingsbrook Estates<i" not in html
    for section in ("Operate", "Marketing", "Communications", "Accounting", "Portfolio"):
        assert f">{section}<i" in html
    # Properties > Units > Assets > Residents, drawn nested and open.
    i = [html.index(f'href="{h}"') for h in
         ("/team/properties", "/team/sites", "/team/assets", "/team/residents")]  # fmt: skip
    assert i == sorted(i)
    assert 'class="rail-only sub d3" href="/team/homes"' in html
    assert 'href="/team/residents" aria-current="page"' in html
    assert 'href="/team/texts"' in html and ">Closing Periods<" in html


def test_the_property_breadcrumb_names_no_asset_class(world):
    html = client(world, TEAM).get("/team/community").text
    crumbs = re.search(r'<nav class="crumbs".*?</nav>', html, flags=re.S).group(0)
    assert "Manufactured" not in crumbs and 'href="/team/properties"' in crumbs


def test_text_a_resident_and_a_vendor_from_the_platform(world):
    c = client(world, PRINCIPAL)
    page = c.get("/team/texts").text
    assert "New Text" in page and "Vendors" in page
    vid = _vendor_id(world)
    before = q(world, "SELECT count(*) FROM comms.message WHERE channel = 'sms'")
    r = c.post("/team/texts", data={"csrf": csrf(page), "_confirm": "1", "_confirmed": "1",
               "to": f"v:{vid}", "body": "Can you come by unit 012 tomorrow?"},
               follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert q(world, "SELECT count(*) FROM comms.message WHERE channel = 'sms'") == before + 1
    assert "Can you come by unit 012" in c.get("/team/texts").text
    # No console link hands a text to the phone's own app.
    assert 'href="sms:' not in c.get(f"/team/vendors/{vid}").text


def test_a_vendor_carries_its_address_and_contact(world):
    c = client(world, PRINCIPAL)
    vid = _vendor_id(world)
    token = csrf(c.get(f"/team/vendors/{vid}/edit").text)
    r = c.post(f"/team/vendors/{vid}/edit", data={
        "csrf": token, "name": "Demo Plumbing Co.", "trade": "plumbing",
        "address_line1": "410 Commerce Drive", "city": "Lansing", "region": "MI",
        "postal_code": "48911", "country": "US", "fax": "(555) 555-0199",
        "contact_name": "Dana Ortiz", "contact_title": "Dispatch Manager",
        "contact_email": "dana@vendor.example"}, follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    page = c.get(f"/team/vendors/{vid}").text
    assert "410 Commerce Drive" in page and "Lansing, MI 48911" in page
    assert "Dana Ortiz, Dispatch Manager" in page and "(555) 555-0199" in page
    bad = c.post(f"/team/vendors/{vid}/edit", data={"csrf": token, "name": "Demo Plumbing Co.",
                 "trade": "plumbing", "region": "ZZ"}, follow_redirects=False)  # fmt: skip
    assert bad.status_code == 422


def test_views_filter_by_the_modules_criteria_and_save(world):
    c = client(world, TEAM)
    allrows = c.get("/team/residents").text
    owing = c.get("/team/residents?preset=owing").text
    assert "Owing Over $500" in allrows and 'aria-current="true">Owing' in owing
    n_all = int(re.search(r"(\d+) of (\d+)</span>", allrows).group(2))
    n_owing = int(re.search(r"(\d+) of \d+</span>", owing).group(1))
    assert 0 < n_owing < n_all
    # A condition of the person's own, sent the way the Add Filter form sends it.
    mine = c.get("/team/residents?preset=owing&vf=balance&vo=gt&vv=500").text
    assert "Balance is more than 500" in mine
    assert int(re.search(r"(\d+) of \d+</span>", mine).group(1)) <= n_owing
    # Fields and tests not on the module's list are dropped, never run.
    odd = c.get("/team/residents?f=password:eq:x&f=balance:zz:1").text
    assert int(re.search(r"(\d+) of \d+</span>", odd).group(1)) == n_all
    # Saved, private by default, and shown on the Views row.
    r = c.post("/team/views", data={"csrf": csrf(mine), "_confirm": "1", "_confirmed": "1",
               "module": "residents", "name": "Big balances",
               "query": "preset=owing&f=balance:gt:500"}, follow_redirects=False)  # fmt: skip
    assert r.status_code == 303 and "view=" in r.headers["location"]
    saved = c.get(r.headers["location"]).text
    assert "Big balances" in saved and "Delete View" in saved
    assert client(world, PRINCIPAL).get("/team/residents").text.count("Big balances") == 0
    for path in ("/team/vendors", "/team/sites", "/team/prospects", "/team/requests"):
        assert 'class="viewbar"' in c.get(path).text, path
