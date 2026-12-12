# ruff: noqa: F811  (the shared `world` fixture is imported, then requested by name)
"""Data entry for every record (decision 0076): each record type has its list, detail, add
and edit screens, for every asset class, and every Rent Manager field without a column is
entered on the record's More Details page, from a list wherever a list exists. Synthetic
Kingsbrook only."""

from __future__ import annotations

import re

from tests.test_web import TEAM, client, csrf, q, world  # noqa: F401  (world is a fixture)
from upp.fields.service import FIELDS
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
    assert all(re.match(r"^[a-z][a-z0-9_]*$", k) and len(k) <= 80 for _rt, k in keys)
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


def _vacant_site(world):
    return q(
        world,
        "SELECT s.id FROM inventory.space s WHERE s.space_type = 'lot' AND s.retired_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM inventory.occupancy_claim oc WHERE oc.space_id = s.id "
        "AND oc.released_at IS NULL AND (upper_inf(oc.during) OR upper(oc.during) > now())) "
        "ORDER BY s.code LIMIT 1",
    )


def test_a_lease_is_drafted_on_a_vacant_site_and_its_people_and_charges_edited(world):
    team = client(world, TEAM)
    site = _vacant_site(world)
    assert site is not None
    page = team.get(f"/team/households/new?space={site}")
    assert page.status_code == 200, page.text
    assert f'value="{site}" selected' in page.text
    form = {
        "space_id": str(site),
        "lease_type": "lot_lease",
        "lessee_0_kind": "person",
        "lessee_0_given": "Avery",
        "lessee_0_family": "Testlessee",
        "lessee_0_email": "avery@example.test",
        "lessee_0_phone": "555-0100",
        "occupant_0_given": "Rowan",
        "occupant_0_family": "Testlessee",
        "starts_on": "2027-01-01",
        "term": "12",
        "notice_days": "30",
        "rent": "650",
        "due_day": "1",
        "deposit": "5000",
        "charge_0_code": "water",
        "charge_0_amount": "45",
    }
    # Michigan caps a deposit at one and a half months' rent.
    r = post(team, "/team/households/new", "/team/households", form)
    assert r.status_code == 422
    assert "months' rent" in text_of(r.text).replace("&#39;", "'")
    r = post(team, "/team/households/new", "/team/households", {**form, "deposit": "650"})
    assert r.status_code == 303, text_of(r.text)[:2000]
    aid = r.headers["location"].split("/")[3].split("?")[0]
    assert q(world, "SELECT status::text FROM agreement.agreement WHERE id = :a", a=aid) == "draft"
    assert (
        q(
            world,
            "SELECT upper(term) FROM agreement.term_version WHERE agreement_id = :a",
            a=aid,
        ).isoformat()
        == "2028-01-01"
    )
    charges = dict(
        (
            q(
                world,
                "SELECT string_agg(code || '=' || ledger_account, ';' ORDER BY code) FROM "
                "agreement.charge_schedule WHERE agreement_id = :a",
                a=aid,
            )
        )
        .replace("=", ";")
        .split(";")[i : i + 2]
        for i in range(0, 6, 2)
    )
    assert charges == {
        "lot_rent": "Lot rent",
        "water": "Lot rent",
        "security_deposit": "Security deposits held",
    }

    # People: the occupant's name is corrected and a guarantor added.
    people = team.get(f"/team/residents/{aid}/people")
    assert people.status_code == 200
    occupant = q(
        world,
        "SELECT p.id FROM agreement.agreement_party ap JOIN identity.party p ON p.id = "
        "ap.party_id WHERE ap.agreement_id = :a AND ap.role = 'occupant'",
        a=aid,
    )
    r = post(
        team,
        f"/team/residents/{aid}/people",
        f"/team/residents/{aid}/people/{occupant}",
        {"given": "Rowen", "family": "Testlessee", "phone": "555-0101"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT given_name FROM identity.party WHERE id = :p", p=occupant) == "Rowen"
    r = post(
        team,
        f"/team/residents/{aid}/people",
        f"/team/residents/{aid}/people",
        {"role": "guarantor", "new_0_given": "Sam", "new_0_family": "Backer"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]

    # Terms: the draft moves a month and the water charge changes in place.
    terms = team.get(f"/team/residents/{aid}/lease/terms")
    assert terms.status_code == 200
    r = post(
        team,
        f"/team/residents/{aid}/lease/terms",
        f"/team/residents/{aid}/lease/terms",
        {"starts_on": "2027-02-01", "last_day": "2028-01-31", "notice_days": "60"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    water = q(
        world,
        "SELECT id FROM agreement.charge_schedule WHERE agreement_id = :a AND code = 'water'",
        a=aid,
    )
    r = post(
        team,
        f"/team/residents/{aid}/lease/terms",
        f"/team/residents/{aid}/lease/charges/{water}",
        {"amount": "50", "due_day": "1"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert (
        str(q(world, "SELECT amount FROM agreement.charge_schedule WHERE id = :i", i=water))
        == "50.00"
    )
    assert (
        q(
            world, "SELECT lower(effective) FROM agreement.charge_schedule WHERE id = :i", i=water
        ).isoformat()
        == "2027-02-01"
    )
    # The unit is no longer offered for a new lease.
    assert str(site) not in team.get("/team/households/new").text


def _hotel(world, team):
    r = post(
        team,
        "/team/properties/new",
        "/team/properties",
        {
            "shortcode": "TSHO",
            "asset_class": "hospitality",
            "legal_name": "Test Inn LLC",
            "display_name": "Test Inn",
            "address_line1": "2 Lake Rd",
            "locality": "Traverse City",
            "jurisdiction": "US-MI",
            "postal_code": "49684",
            "time_zone": "America/Detroit",
        },
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    pid = q(world, "SELECT entity_id FROM entity.shortcode_assignment WHERE shortcode = 'TSHO'")
    team.cookies.set("upp_scope", str(pid))
    for code in ("101", "102"):
        r = post(
            team,
            "/team/sites/new",
            "/team/sites",
            {"space_type": "hotel_room", "code": code, "new_category_name": "King"}
            if code == "101"
            else {
                "space_type": "hotel_room",
                "code": code,
                "category_id": str(
                    q(
                        world,
                        "SELECT id FROM inventory.space_category WHERE property_id = :p",
                        p=pid,
                    )
                ),
            },
        )
        assert r.status_code == 303, text_of(r.text)[:1500]
    return pid


def test_a_stay_is_booked_moved_checked_in_and_out_and_another_cancelled(world):
    from datetime import date, timedelta

    team = client(world, PRINCIPAL)
    pid = _hotel(world, team)
    room = {
        c: q(
            world,
            "SELECT id FROM inventory.space WHERE property_id = :p AND code = :c",
            p=pid,
            c=c,
        )
        for c in ("101", "102")
    }
    assert team.get("/team/stays").status_code == 200
    # The property's own day, as the stay screens judge arrival: the server's UTC date runs
    # a day ahead of an Eastern hotel each evening.
    from datetime import datetime
    from zoneinfo import ZoneInfo

    zone = q(world, "SELECT time_zone FROM inventory.property_profile WHERE entity_id = :p", p=pid)
    today = datetime.now(ZoneInfo(zone)).date() if zone else date.today()
    stay = {
        "space_id": str(room["101"]),
        "arrive": today.isoformat(),
        "depart": (today + timedelta(days=2)).isoformat(),
        "rate": "189",
        "given": "Morgan",
        "family": "Testguest",
        "email": "morgan@example.test",
    }
    r = post(team, "/team/stays/new", "/team/stays", stay)
    assert r.status_code == 303, text_of(r.text)[:1500]
    sid = r.headers["location"].split("/")[3].split("?")[0]
    # The same room is refused for overlapping nights; the next guest may arrive as this one
    # leaves.
    r = post(team, "/team/stays/new", "/team/stays", {**stay, "given": "Other"})
    assert r.status_code == 422
    assert "taken" in r.text
    later = {
        **stay,
        "arrive": (today + timedelta(days=2)).isoformat(),
        "depart": (today + timedelta(days=3)).isoformat(),
        "given": "Casey",
    }
    r = post(team, "/team/stays/new", "/team/stays", later)
    assert r.status_code == 303, text_of(r.text)[:1500]
    later_id = r.headers["location"].split("/")[3].split("?")[0]

    # Move the first stay to room 102 at a new rate, then check in and out.
    r = post(
        team,
        f"/team/stays/{sid}",
        f"/team/stays/{sid}/edit",
        {**stay, "space_id": str(room["102"]), "rate": "199"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert (
        q(world, "SELECT space_id FROM agreement.agreement_space WHERE agreement_id = :a", a=sid)
        == room["102"]
    )
    r = post(team, f"/team/stays/{sid}", f"/team/stays/{sid}/check-in", {})
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT status::text FROM agreement.agreement WHERE id = :a", a=sid) == "active"
    assert "In House" in team.get("/team/stays?show=in_house").text
    r = post(team, f"/team/stays/{sid}", f"/team/stays/{sid}/check-out", {})
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT status::text FROM agreement.agreement WHERE id = :a", a=sid) == "ended"
    # Checked out on the day of arrival: one night, at the new rate, to Rooms revenue.
    assert str(
        q(world, "SELECT sum(amount) FROM ledger.charge WHERE agreement_id = :a", a=sid)
    ) == ("199.00")

    # The later stay is cancelled and its room freed.
    r = post(team, f"/team/stays/{later_id}", f"/team/stays/{later_id}/cancel", {})
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert (
        q(world, "SELECT status::text FROM agreement.agreement WHERE id = :a", a=later_id)
        == "cancelled"
    )
    r = post(team, "/team/stays/new", "/team/stays", {**later, "given": "Jamie"})
    assert r.status_code == 303, text_of(r.text)[:1500]


def test_a_prospect_is_added_worked_and_becomes_a_household(world):
    team = client(world, TEAM)
    assert team.get("/team/prospects").status_code == 200
    form = {
        "given": "Quinn",
        "family": "Testprospect",
        "phone": "555-0199",
        "interest": "lease",
        "source": "website",
        "budget": "700",
        "notes": "Asked about a double-wide site near the pond.",
    }
    # Words that steer by family status are held by the Fair Housing guard.
    r = post(team, "/team/prospects/new", "/team/prospects", {**form, "notes": "No kids allowed"})
    assert r.status_code == 422
    r = post(team, "/team/prospects/new", "/team/prospects", form)
    assert r.status_code == 303, text_of(r.text)[:1500]
    xid = r.headers["location"].split("/")[3].split("?")[0]
    page = team.get(f"/team/prospects/{xid}")
    assert page.status_code == 200 and "Quinn Testprospect" in page.text
    r = post(
        team,
        f"/team/prospects/{xid}",
        f"/team/prospects/{xid}/activity",
        {"kind": "tour", "body": "Toured sites 6 and 9."},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT stage::text FROM leasing.prospect WHERE id = :i", i=xid) == "touring"
    r = post(team, f"/team/prospects/{xid}", f"/team/prospects/{xid}/stage", {"stage": "applied"})
    assert r.status_code == 303, text_of(r.text)[:1500]

    # Draft their lease: the prospect becomes the lessee, one person on the register.
    site = _vacant_site(world)
    page = team.get(f"/team/households/new?prospect={xid}&space={site}")
    assert 'value="Quinn"' in page.text
    r = post(
        team,
        f"/team/households/new?prospect={xid}",
        "/team/households",
        {
            "prospect_id": xid,
            "space_id": str(site),
            "lease_type": "lot_lease",
            "lessee_0_kind": "person",
            "lessee_0_given": "Quinn",
            "lessee_0_family": "Testprospect",
            "lessee_0_phone": "555-0199",
            "starts_on": "2027-03-01",
            "term": "mtm",
            "rent": "650",
            "due_day": "1",
        },
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT stage::text FROM leasing.prospect WHERE id = :i", i=xid) == "leased"
    assert (
        q(
            world,
            "SELECT count(*) FROM agreement.agreement_party ap JOIN leasing.prospect x ON "
            "x.party_id = ap.party_id WHERE x.id = :i AND ap.role = 'lessee'",
            i=xid,
        )
        == 1
    )


def test_a_prospect_who_goes_elsewhere_is_marked_lost_with_why(world):
    team = client(world, TEAM)
    r = post(
        team,
        "/team/prospects/new",
        "/team/prospects",
        {"given": "Drew", "family": "Elsewhere", "email": "drew@example.test",
         "interest": "home_purchase", "source": "phone"},
    )  # fmt: skip
    xid = r.headers["location"].split("/")[3].split("?")[0]
    r = post(team, f"/team/prospects/{xid}", f"/team/prospects/{xid}/lost", {"reason": "Made up"})
    assert r.status_code == 422
    r = post(team, f"/team/prospects/{xid}", f"/team/prospects/{xid}/lost", {"reason": "Price"})
    assert r.status_code == 303
    assert q(world, "SELECT lost_reason FROM leasing.prospect WHERE id = :i", i=xid) == "Price"


def test_a_balanced_journal_entry_posts_and_is_reversed_never_edited(world):
    team = client(world, PRINCIPAL)
    page = team.get("/team/ledger/journal/new")
    assert page.status_code == 200, page.text[:500]
    acct = {
        name: q(
            world,
            "SELECT a.id FROM ledger.account a JOIN ledger.entity_book b ON b.ledger_entity_id "
            "= a.entity_id WHERE b.entity_id = :p AND lower(a.name) = lower(:n)",
            p=world["property"],
            n=name,
        )
        for name in ("Repairs and maintenance", "Utilities", "Operating bank")
    }
    lines = {
        "on": "2026-12-10",
        "narration": "Reclass November water bill",
        "line_0_account": str(acct["Utilities"]),
        "line_0_debit": "120.00",
        "line_1_account": str(acct["Repairs and maintenance"]),
        "line_1_debit": "30.00",
        "line_2_account": str(acct["Operating bank"]),
        "line_2_credit": "140.00",
    }
    r = post(team, "/team/ledger/journal/new", "/team/ledger/journal", lines)
    assert r.status_code == 422
    assert "differ by 10.00" in r.text, re.findall(r"role=\"alert\">([^<]*)", r.text)
    r = post(
        team, "/team/ledger/journal/new", "/team/ledger/journal", {**lines, "line_2_credit": "150"}
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    tid = int(r.headers["location"].split("/")[4].split("?")[0])
    entry = team.get(f"/team/ledger/entry/{tid}")
    assert entry.status_code == 200 and "Balanced" in entry.text
    assert "Reclass November water bill" in team.get("/team/ledger/journal").text
    r = post(team, f"/team/ledger/entry/{tid}", f"/team/ledger/journal/{tid}/reverse", {})
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert (
        q(
            world,
            "SELECT sum(signed_amount) FROM ledger.journal_line WHERE account_id = :a "
            "AND transaction_id >= :t",
            a=acct["Utilities"],
            t=tid,
        )
        == 0
    )
    # Twice is refused.
    r = post(team, f"/team/ledger/entry/{tid}", f"/team/ledger/journal/{tid}/reverse", {})
    assert r.status_code == 409


def test_the_chart_takes_a_new_account_and_keeps_standard_names(world):
    team = client(world, PRINCIPAL)
    r = post(
        team,
        "/team/ledger/accounts",
        "/team/ledger/accounts",
        {"name": "Snow removal", "type": "OPERATING_EXPENSE"},
    )
    assert r.status_code == 303, text_of(r.text)[:1500]
    snow = q(world, "SELECT id FROM ledger.account WHERE lower(name) = 'snow removal'")
    r = post(team, "/team/ledger/accounts", f"/team/ledger/accounts/{snow}/edit", {"name": "Snow"})
    assert r.status_code == 303
    lot = q(world, "SELECT id FROM ledger.account WHERE lower(name) = 'lot rent' LIMIT 1")
    r = post(team, "/team/ledger/accounts", f"/team/ledger/accounts/{lot}/edit", {"name": "X"})
    assert r.status_code == 422


def test_vendors_equipment_and_parts_have_edit_screens(world):
    team = client(world, PRINCIPAL)
    vendor = q(world, "SELECT id FROM service.vendor ORDER BY created_at LIMIT 1")
    page = team.get(f"/team/vendors/{vendor}/edit")
    assert page.status_code == 200, page.text[:300]
    r = post(
        team,
        f"/team/vendors/{vendor}/edit",
        f"/team/vendors/{vendor}/edit",
        {"name": "Renamed Plumbing Co", "trade": "plumbing", "phone": "555-0111",
         "w9_on_file": "yes"},
    )  # fmt: skip
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert "Renamed Plumbing Co" in team.get(f"/team/vendors/{vendor}").text

    piece = q(world, "SELECT id FROM inventory.equipment WHERE retired_at IS NULL LIMIT 1")
    page = team.get(f"/team/assets/equipment/{piece}/edit")
    assert page.status_code == 200
    r = post(
        team,
        f"/team/assets/equipment/{piece}/edit",
        f"/team/assets/equipment/{piece}/edit",
        {"kind": "water_heater", "owned_by": "community", "place": "Clubhouse",
         "make": "Rheem", "installed_on": "2020-05-01", "warranty_until": "2019-01-01"},
    )  # fmt: skip
    assert r.status_code == 422 and "warranty ends" in r.text
    r = post(
        team,
        f"/team/assets/equipment/{piece}/edit",
        f"/team/assets/equipment/{piece}/edit",
        {"kind": "water_heater", "owned_by": "community", "place": "Clubhouse",
         "make": "Rheem", "installed_on": "2020-05-01"},
    )  # fmt: skip
    assert r.status_code == 303, text_of(r.text)[:1500]
    assert q(world, "SELECT make FROM inventory.equipment WHERE id = :q", q=piece) == "Rheem"

    part = q(world, "SELECT id FROM supply.part WHERE retired_at IS NULL LIMIT 1")
    if part is not None:
        r = post(
            team,
            f"/team/maintenance/parts/{part}/edit",
            f"/team/maintenance/parts/{part}/edit",
            {"sku": "FLT-2020", "name": "Furnace filter 20x20", "category": "filters",
             "unit": "each"},
        )  # fmt: skip
        assert r.status_code == 303, text_of(r.text)[:1500]
