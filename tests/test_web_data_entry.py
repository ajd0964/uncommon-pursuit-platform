# ruff: noqa: F811  (the shared `world` fixture is imported, then requested by name)
"""Data entry for every record (decision 0076): each record type has its list, detail, add
and edit screens, for every asset class, and every Rent Manager field without a column is
entered on the record's More Details page, from a list wherever a list exists. Synthetic
Kingsbrook only."""

from __future__ import annotations

import re

from tests.test_web import TEAM, client, csrf, q, world  # noqa: F401  (world is a fixture)
from upp.fields.standard import FIELDS
from upp.web.demo import PRINCIPAL


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def post(team, page_url: str, url: str, data: dict, **kw):
    token = csrf(team.get(page_url).text)
    return team.post(url, data={"csrf": token, **data}, follow_redirects=False, **kw)


def test_the_standard_fields_never_carry_a_sealed_fact():
    for f in FIELDS:
        said = f"{f[2]} {f[7]}".lower()
        for sealed in ("date of birth", "dateofbirth", "ssi payment", "primary language"):
            assert sealed not in said, f
    keys = [(f[0], f[1]) for f in FIELDS]
    assert len(keys) == len(set(keys))
    # Every list has its choices or draws them from a live list.
    for _rt, key, _label, dtype, _section, choices, listed, source in FIELDS:
        if dtype == "choice" and not choices and not listed:
            assert source.startswith(("UDF:", "Properties.Screening", "Tenants.", "UDF")), key


def test_an_entity_is_added_and_owns_a_property(world):
    team = client(world, PRINCIPAL)
    r = post(
        team,
        "/team/entities",
        "/team/entities",
        {"kind": "spe", "shortcode": "TSTH", "legal_name": "Test Holdings LLC"},
    )
    assert r.status_code == 303, r.text
    eid = q(world, "SELECT entity_id FROM entity.shortcode_assignment WHERE shortcode = 'TSTH'")
    assert eid is not None
    page = team.get(f"/team/entities/{eid}")
    assert page.status_code == 200
    assert "Test Holdings LLC" in page.text


def test_a_property_of_any_asset_class_is_opened_with_its_books(world):
    team = client(world, PRINCIPAL)
    page = team.get("/team/properties/new")
    assert page.status_code == 200
    assert '<select class="select" name="jurisdiction">' in page.text
    r = post(
        team,
        "/team/properties/new",
        "/team/properties",
        {
            "shortcode": "TSMF",
            "asset_class": "multifamily",
            "legal_name": "Test Flats LLC",
            "display_name": "Test Flats",
            "address_line1": "1 Main St",
            "locality": "Detroit",
            "jurisdiction": "US-MI",
            "postal_code": "48201",
            "time_zone": "America/Detroit",
        },
    )
    assert r.status_code == 303, r.text
    pid = q(world, "SELECT entity_id FROM entity.shortcode_assignment WHERE shortcode = 'TSMF'")
    assert (
        q(world, "SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p", p=pid)
        == "US-MI"
    )
    assert q(world, "SELECT count(*) FROM ledger.entity_book WHERE entity_id = :p", p=pid) == 1
    # Typing a region is refused: it is chosen from the list.
    bad = post(
        team,
        "/team/properties/new",
        "/team/properties",
        {
            "shortcode": "TSXX",
            "asset_class": "multifamily",
            "legal_name": "X LLC",
            "address_line1": "1 Main St",
            "locality": "Detroit",
            "jurisdiction": "Michigan",
            "postal_code": "48201",
            "time_zone": "America/Detroit",
        },
    )
    assert bad.status_code == 422
    assert "state or province" in bad.text


def test_more_details_saves_a_value_from_a_list_and_keeps_history(world):
    team = client(world, TEAM)
    aid = q(
        world,
        "SELECT id FROM agreement.agreement WHERE status = 'active' ORDER BY reference LIMIT 1",
    )
    url = f"/team/residents/{aid}/more"
    page = team.get(url)
    assert page.status_code == 200, page.text
    body = text_of(page.text)
    assert "Emergency Contacts" in body and "Pets" in body
    assert "Lease To Own" in body
    # A list field refuses a value that is not on its list.
    r = post(team, url, url, {"f_pet_1_kind": "Dragon"})
    assert r.status_code == 422
    r = post(
        team,
        url,
        url,
        {"f_pet_1_kind": "Dog", "f_no_late_fees": "yes", "f_lease_to_own_down_payment": "2,500"},
    )
    assert r.status_code == 303, r.text
    assert (
        q(
            world,
            "SELECT count(*) FROM governance.field_value fv JOIN "
            "governance.field_definition fd ON fd.id = fv.definition_id WHERE "
            "fv.record_id = :a AND fv.superseded_at IS NULL",
            a=aid,
        )
        == 3
    )
    r = post(team, url, url, {"f_pet_1_kind": "Cat"})
    assert r.status_code == 303
    assert (
        q(
            world,
            "SELECT count(*) FROM governance.field_value fv JOIN "
            "governance.field_definition fd ON fd.id = fv.definition_id WHERE "
            "fv.record_id = :a AND fd.key = 'pet_1_kind'",
            a=aid,
        )
        == 2
    )
    assert 'value="Cat" selected' in team.get(url).text


def test_a_team_adds_its_own_field_and_enters_it(world):
    team = client(world, PRINCIPAL)
    page = team.get("/team/admin/fields?record=vendor")
    assert page.status_code == 200, page.text
    r = post(
        team,
        "/team/admin/fields?record=vendor",
        "/team/admin/fields",
        {
            "record_type": "vendor",
            "label": "Preferred Crew",
            "data_type": "choice",
            "choices": "Day crew\nNight crew",
            "section": "",
            "new_section": "Dispatch",
        },
    )
    assert r.status_code == 303, r.text
    vid = q(world, "SELECT id FROM service.vendor ORDER BY created_at LIMIT 1")
    url = f"/team/vendors/{vid}/more"
    body = team.get(url).text
    assert "Dispatch" in body and "Night crew" in body
    assert post(team, url, url, {"f_preferred_crew": "Night crew"}).status_code == 303


def test_a_home_is_added_placed_measured_finished_and_moved(world):
    team = client(world, TEAM)
    assert team.get("/team/homes").status_code == 200
    page = team.get("/team/homes/new")
    assert page.status_code == 200, page.text
    site = re.search(
        r'name="site_id"><option value="">Not placed yet</option><option value="([0-9a-f-]+)"',
        page.text,
    )
    r = post(
        team,
        "/team/homes/new",
        "/team/homes",
        {
            "serial_number": "TEST-SN-001",
            "hud_labels": "mic100, mic101",
            "manufacturer": "",
            "manufacturer__new": "Test Homes Inc",
            "model_year": "2021",
            "width_ft": "28",
            "length_ft": "56",
            "bedrooms": "3",
            "bathrooms": "2",
            "title_state": "MI",
            "site_id": site.group(1) if site else "",
            "since": "2026-01-15",
        },
    )
    assert r.status_code == 303, r.text
    url = r.headers["location"].split("?")[0]
    hid = url.rsplit("/", 1)[1]
    assert q(world, "SELECT hud_labels FROM inventory.home WHERE id = :h", h=hid) == [
        "MIC100",
        "MIC101",
    ]
    detail = team.get(url)
    assert detail.status_code == 200, detail.text
    assert "Test Homes Inc" in detail.text
    assert (
        post(
            team, url, f"{url}/rooms", {"kind": "kitchen", "length_ft": "12", "width_ft": "13.5"}
        ).status_code
        == 303
    )
    assert (
        post(
            team,
            url,
            f"{url}/finishes",
            {"surface": "siding", "color__new": "Sage", "material": ""},
        ).status_code
        == 303
    )
    assert (
        post(
            team,
            url,
            f"{url}/status",
            {"track": "condition", "status": "Occupied", "since": "2026-01-15"},
        ).status_code
        == 303
    )
    body = text_of(team.get(url).text)
    assert "Kitchen" in body and "Sage" in body and "Occupied" in body
    if site:
        assert post(team, url, f"{url}/move-off", {"last_day": "2026-06-30"}).status_code == 303
        assert (
            q(
                world, "SELECT upper(valid) FROM inventory.home_placement WHERE home_id = :h", h=hid
            ).isoformat()
            == "2026-07-01"
        )
    edit = team.get(f"{url}/edit")
    assert edit.status_code == 200 and 'value="28" selected' in edit.text
    assert team.get(f"{url}/more").status_code == 200
