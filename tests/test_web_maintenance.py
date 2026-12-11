"""Maintenance screens (decision 0043): the preventive schedule, templates, the equipment
page's plans, meter and lifecycle, the console request's checklist and skip, and the field
phone's checklist through to completion. Synthetic communities only."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import TEMPLATE, _recreate
from upp.ledger import ledger_engine
from upp.web.app import create_app
from upp.web.demo import PASSWORD, build

DB = "upp_test_maintenance"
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


def piece(world, label):
    return q(world, "SELECT id FROM inventory.equipment WHERE label = :l", l=label)


def test_the_schedule_shows_overdue_open_and_upcoming_work_and_the_forecast(world):
    c = client(world)
    page = c.get("/team/maintenance").text
    assert '<h1 class="serif">Maintenance</h1>' in page
    assert 'href="/team/maintenance"' in c.get("/team").text  # on the rail
    assert "Emergency Generator Test" in page and "Overdue" in page and "Casey Lund" in page
    assert "Dryer Vent and Lint Check" in page and "Cooling Transition" in page
    assert "At 2,020 hours" in page  # the well pump's meter plan
    assert "Replacement Forecast" in page and "$9,800" in page  # the rooftop unit, 2027
    overdue = c.get("/team/maintenance?show=overdue").text
    table = overdue.split("<h2>Preventive Schedule")[1].split("</table>")[0]
    assert "Emergency Generator Test" in table and "Cooling Transition" not in table
    # Opening due work again changes nothing: open work does not stack up.
    before = q(world, "SELECT count(*) FROM service.pm_occurrence")
    r = c.post(
        "/team/maintenance/generate",
        data={"csrf": csrf(c, "/team/maintenance")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert q(world, "SELECT count(*) FROM service.pm_occurrence") == before


def test_a_template_is_written_from_its_manual_and_applied_to_a_piece(world):
    c = client(world)
    t = csrf(c, "/team/maintenance/templates")
    lib = c.get("/team/maintenance/templates").text
    assert "Heating Pre-Season Service" in lib and "D17 v94 S-09" in lib
    r = c.post(
        "/team/maintenance/templates",
        data={
            "csrf": t,
            "name": "Annual Flush",
            "kind": "water_heater",
            "make": "Heatwell",
            "trigger": "time",
            "every": "1 year",
            "lead_days": "10",
            "source": "Heatwell owner's manual, maintenance",
            "steps": "Drain and flush the tank\nTest the relief valve (photo)\n"
            "Record the outlet temperature (reading: °F)",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "pm_template_added" in r.headers["location"]
    steps = q(
        world,
        "SELECT string_agg(coalesce(s.needs_reading, '-') || '/' || s.needs_photo, ',' "
        "ORDER BY s.position) FROM service.pm_step s JOIN service.pm_template t "
        "ON t.id = s.template_id WHERE t.name = 'Annual Flush'",
    )
    assert steps == "-/false,-/true,°F/false"
    bad = c.post(
        "/team/maintenance/templates",
        data={
            "csrf": t,
            "name": "No source",
            "kind": "washer",
            "trigger": "time",
            "every": "1 year",
            "source": "",
            "steps": "Look",
        },
        follow_redirects=False,
    )
    assert "problem=template" in bad.headers["location"]
    heater = q(
        world,
        "SELECT id FROM inventory.equipment WHERE kind = 'water_heater' AND make = 'Heatwell' "
        "ORDER BY id LIMIT 1",
    )
    page = c.get(f"/team/assets/equipment/{heater}").text
    assert "Annual Flush" in page and "Preventive Maintenance" in page
    template = q(world, "SELECT id FROM service.pm_template WHERE name = 'Annual Flush'")
    r = c.post(
        f"/team/assets/equipment/{heater}/plans",
        data={
            "csrf": t,
            "template_id": str(template),
            "scope": "piece",
            "assignee": "",
            "starts_on": "2027-05-01",
        },
        follow_redirects=False,
    )
    assert "pm_plan_added" in r.headers["location"]
    again = c.post(
        f"/team/assets/equipment/{heater}/plans",
        data={
            "csrf": t,
            "template_id": str(template),
            "scope": "piece",
            "assignee": "",
            "starts_on": "2027-05-01",
        },
        follow_redirects=False,
    )
    assert "plan_exists" in again.headers["location"]
    page = c.get(f"/team/assets/equipment/{heater}").text
    assert "Upcoming" in page and "Annual" in page


def test_the_equipment_page_carries_lifecycle_meter_and_the_vendor_to_call(world):
    c = client(world)
    gen = piece(world, "Standby generator")
    t = csrf(c, f"/team/assets/equipment/{gen}")
    page = c.get(f"/team/assets/equipment/{gen}").text
    assert "Lifecycle" in page and "$14,500" in page and "well house east wall" in page
    assert "12 years (InterNACHI)" in page
    low = c.post(
        f"/team/assets/equipment/{gen}/reading",
        data={"csrf": t, "reading": "10"},
        follow_redirects=False,
    )
    assert "problem=reading" in low.headers["location"]
    ok = c.post(
        f"/team/assets/equipment/{gen}/reading",
        data={"csrf": t, "reading": "401.5"},
        follow_redirects=False,
    )
    assert "reading_saved" in ok.headers["location"]
    vendor = q(world, "SELECT id FROM service.vendor ORDER BY id LIMIT 1")
    r = c.post(
        f"/team/assets/equipment/{gen}/lifecycle",
        data={
            "csrf": t,
            "shut_off_location": "Transfer switch",
            "preferred_vendor_id": str(vendor),
            "expected_life_years": "15",
            "replacement_cost": "15,000",
            "meter_unit": "hours",
        },
        follow_redirects=False,
    )
    assert "equipment_updated" in r.headers["location"]
    page = c.get(f"/team/assets/equipment/{gen}").text
    assert (
        "Preferred Vendor" in page
        and 'href="/team/calls/dial?to=' in page
        and 'href="/team/texts?to=v:' in page
    )
    assert "/team/inbox/new?to=" in page and "$15,000" in page and "15 years" in page


def test_a_checklist_is_worked_on_the_phone_and_completes_the_work(world):
    c = client(world)
    issue = q(
        world,
        "SELECT o.issue_id FROM service.pm_occurrence o JOIN service.pm_plan pl "
        "ON pl.id = o.plan_id JOIN service.pm_template t ON t.id = pl.template_id "
        "WHERE t.name = 'Emergency Generator Test' AND o.completed_at IS NULL",
    )
    page = c.get(f"/field/requests/{issue}").text
    assert "Checklist · Emergency Generator Test" in page and "Reading in hours" in page
    assert "Complete preventive work" in page
    assert "the resident" not in page.split("Checklist")[1]  # plant, not a home: no sign-off
    t = csrf(c, f"/field/requests/{issue}")
    c.post(f"/field/requests/{issue}/arrive", data={"csrf": t})
    # Resolving before the checklist is done is refused.
    r = c.post(f"/field/requests/{issue}/resolve", data={"csrf": t}, follow_redirects=False)
    assert "steps_missing" in r.headers["location"]
    console = c.post(
        f"/team/requests/{issue}/resolve",
        data={"csrf": t, "note": "Done"},
        follow_redirects=False,
    )
    assert "problem=checklist" in console.headers["location"]
    no_words = c.post(
        f"/field/requests/{issue}/check/1",
        data={"csrf": t, "result": "failed"},
        follow_redirects=False,
    )
    assert "check_refused" in no_words.headers["location"]
    c.post(
        f"/field/requests/{issue}/check/1",
        data={"csrf": t, "result": "failed", "note": "Battery reads 9 volts"},
    )
    c.post(f"/field/requests/{issue}/check/2", data={"csrf": t, "result": "ok"})
    c.post(f"/field/requests/{issue}/check/3", data={"csrf": t, "result": "ok"})
    r = c.post(
        f"/field/requests/{issue}/check/4",
        data={"csrf": t, "result": "ok", "reading": "402"},
        files={"photo": ("run.png", b"\x89PNG\r\n\x1a\n0000", "image/png")},
        follow_redirects=False,
    )
    assert "pm_checked" in r.headers["location"]
    r = c.post(f"/field/requests/{issue}/resolve", data={"csrf": t}, follow_redirects=False)
    assert r.headers["location"].startswith("/field") and "resolved" in r.headers["location"]
    assert q(world, "SELECT status::text FROM service.service_issue WHERE id = :i", i=issue) == (
        "resolved"
    )
    corrective = q(
        world,
        "SELECT i.id FROM service.service_issue i JOIN service.pm_occurrence o "
        "ON o.id = i.found_on_pm WHERE o.issue_id = :i",
        i=issue,
    )
    page = c.get(f"/team/requests/{corrective}").text
    assert "Found on preventive work" in page and "Battery reads 9 volts" in page
    done = c.get(f"/team/requests/{issue}").text
    assert "Preventive Checklist" in done and "Failed · Battery reads 9 volts" in done


def test_preventive_work_is_skipped_from_the_console_with_a_reason(world):
    c = client(world)
    issue = q(
        world,
        "SELECT o.issue_id FROM service.pm_occurrence o JOIN service.pm_plan pl "
        "ON pl.id = o.plan_id JOIN service.pm_template t ON t.id = pl.template_id "
        "WHERE t.name = 'Dryer Vent and Lint Check' AND o.completed_at IS NULL "
        "ORDER BY o.id LIMIT 1",
    )
    t = csrf(c, f"/team/requests/{issue}")
    page = c.get(f"/team/requests/{issue}").text
    assert "Work It In Field Mode" in page and "Skip this time" in page
    r = c.post(
        f"/team/requests/{issue}/pm-skip", data={"csrf": t, "why": ""}, follow_redirects=False
    )
    assert "problem=skip" in r.headers["location"]
    r = c.post(
        f"/team/requests/{issue}/pm-skip",
        data={"csrf": t, "why": "Dryer out of service"},
        follow_redirects=False,
    )
    assert "pm_skipped" in r.headers["location"]
    assert q(world, "SELECT status::text FROM service.service_issue WHERE id = :i", i=issue) == (
        "cancelled"
    )
