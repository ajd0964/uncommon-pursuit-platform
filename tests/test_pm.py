"""Preventive maintenance (decision 0040, migration 0036): templates by time, meter and
season; plans on one piece or a class; generation into service requests and work orders;
the checklist; completion, corrective requests, skipping; compliance and the replacement
forecast. Synthetic communities only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.conftest import db_raises
from tests.test_agreement import ke as ke  # noqa: F401  (the Kingsbrook fixture)
from upp.service import pm


def q(session, sql, **params):
    return session.execute(text(sql), params)


def _piece(session, ke, kind="furnace", place="Clubhouse", **extra):
    cols = {"property_id": ke["property"], "place": place, "owned_by": "community"} | extra
    names = ", ".join(cols) + ", kind"
    binds = ", ".join(f":{k}" for k in cols) + f", CAST('{kind}' AS inventory.equipment_kind)"
    return q(
        session,
        f"INSERT INTO inventory.equipment ({names}) VALUES ({binds}) RETURNING id",
        **cols,
    ).scalar_one()


def _library(session, name, kind):
    return q(
        session,
        "SELECT id FROM service.pm_template WHERE property_id IS NULL AND name = :n AND kind = :k",
        n=name,
        k=kind,
    ).scalar_one()


def _quarterly(session, ke, kind="water_heater", **kw):
    return pm.create_template(
        session,
        property_id=ke["property"],
        name="Flush and Inspect",
        kind=kind,
        trigger="time",
        every="3 months",
        source="Manufacturer manual, maintenance section",
        steps=[pm.Step("Flush the tank"), pm.Step("Test the relief valve", needs_photo=True)],
        **kw,
    )


def test_the_library_carries_the_canon_seasons_with_sources(session):
    rows = q(
        session,
        "SELECT name, kind, season, source FROM service.pm_template WHERE property_id IS NULL",
    ).all()
    assert {(r.name, r.kind, r.season) for r in rows} >= {
        ("Heating Pre-Season Service", "furnace", "fall"),
        ("Cooling Transition", "air_conditioner", "spring"),
        ("Emergency Generator Test", "generator", "winter"),
    }
    assert all("D17 v94 S-09" in r.source for r in rows)
    life = q(
        session, "SELECT planning_years FROM inventory.equipment_life WHERE kind = 'furnace'"
    ).scalar_one()
    assert life == Decimal("20.0")


def test_a_season_plan_comes_due_inside_its_lead_window_and_generates_once(session, ke):
    furnace = _piece(session, ke)
    t = _library(session, "Heating Pre-Season Service", "furnace")
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        equipment_id=furnace,
        starts_on=date(2027, 1, 1),
        assignee=ke["avery"],
        assignee_kind="team_member",
    )
    early = pm.schedule(session, [ke["property"]], date(2027, 8, 1))
    assert early[0]["state"] == "upcoming" and early[0]["due_on"] == date(2027, 9, 1)
    assert pm.generate(session, [ke["property"]], date(2027, 8, 1)) == []
    made = pm.generate(session, [ke["property"]], date(2027, 8, 20))
    assert len(made) == 1
    issue = q(
        session,
        "SELECT i.category, i.channel::text AS channel, i.summary, i.equipment_id, "
        "i.assigned_to, i.response_due, w.assignee FROM service.pm_occurrence o "
        "JOIN service.service_issue i ON i.id = o.issue_id "
        "JOIN service.work_order w ON w.id = o.work_order_id WHERE o.id = :o",
        o=made[0],
    ).one()
    assert issue.category == "preventive_maintenance" and issue.channel == "scheduled"
    assert issue.summary.startswith("Heating Pre-Season Service · Furnace")
    assert issue.equipment_id == furnace and issue.assigned_to == ke["avery"]
    assert issue.response_due is None  # its clock is the due date
    # Run again: nothing stacks up behind open work.
    assert pm.generate(session, [ke["property"]], date(2027, 8, 25)) == []
    late = pm.schedule(session, [ke["property"]], date(2027, 9, 3))
    assert late[0]["state"] == "overdue"


def test_a_class_plan_covers_every_piece_of_the_kind_and_its_maker(session, ke):
    a = _piece(session, ke, "water_heater", place="Clubhouse", make="Rheem")
    _piece(session, ke, "water_heater", place="Office", make="Bradford White")
    t = _quarterly(session, ke, make="rheem")
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        kind="water_heater",
        starts_on=date(2027, 1, 10),
    )
    rows = pm.schedule(session, [ke["property"]], date(2027, 1, 5))
    assert [r["equipment_id"] for r in rows] == [a]
    made = pm.generate(session, [ke["property"]], date(2027, 1, 5))
    assert len(made) == 1
    wo = q(
        session, "SELECT work_order_id FROM service.pm_occurrence WHERE id = :o", o=made[0]
    ).scalar_one()
    assert wo is None  # no one named: it waits unassigned in the Service queue


def test_time_plans_run_on_the_calendar_not_from_completion(session, ke):
    heater = _piece(session, ke, "water_heater")
    t = _quarterly(session, ke)
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        equipment_id=heater,
        starts_on=date(2027, 1, 10),
    )
    [occ] = pm.generate(session, [ke["property"]], date(2027, 1, 10))
    photo = q(
        session,
        "INSERT INTO service.issue_photo (issue_id, stage, media_type, content) SELECT "
        "issue_id, 'after', 'image/png', '\\x89'::bytea FROM service.pm_occurrence WHERE id = :o "
        "RETURNING id",
        o=occ,
    ).scalar_one()
    with pytest.raises(pm.ChecklistOpen):
        pm.complete(session, occ, by_party=ke["avery"])
    pm.mark(session, occ, 1, "ok", by_party=ke["avery"])
    with pytest.raises(ValueError, match="photo"):
        pm.mark(session, occ, 2, "ok", by_party=ke["avery"])
    pm.mark(session, occ, 2, "ok", by_party=ke["avery"], photo_id=photo)
    assert pm.complete(session, occ, by_party=ke["avery"], minutes=40) == []
    status = q(
        session,
        "SELECT i.status::text FROM service.service_issue i JOIN service.pm_occurrence o "
        "ON o.issue_id = i.id WHERE o.id = :o",
        o=occ,
    ).scalar_one()
    assert status == "resolved"
    nxt = pm.schedule(session, [ke["property"]], date(2027, 2, 20))[0]
    assert nxt["due_on"] == date(2027, 4, 10) and nxt["state"] == "upcoming"
    with db_raises(session, DBAPIError, "finished preventive work"):
        q(session, "UPDATE service.pm_occurrence SET minutes = 5 WHERE id = :o", o=occ)


def test_a_failed_step_opens_a_corrective_request_that_points_back(session, ke):
    gen = _piece(session, ke, "generator", place="Well house", meter_unit="hours")
    t = _library(session, "Emergency Generator Test", "generator")
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        equipment_id=gen,
        starts_on=date(2027, 11, 1),
    )
    [occ] = pm.generate(session, [ke["property"]], date(2027, 11, 20))
    steps = pm.checklist(session, occ)
    assert [s["needs_reading"] for s in steps][-1] == "hours"
    with db_raises(session, DBAPIError, "pm_check_says_why"):
        pm.mark(session, occ, 1, "failed", by_party=None)
    pm.mark(session, occ, 1, "failed", by_party=None, note="Battery reads 9 volts")
    pm.mark(session, occ, 2, "attention", by_party=None, note="Slow to start")
    pm.mark(session, occ, 3, "ok", by_party=None)
    with pytest.raises(ValueError, match="reading"):
        pm.mark(session, occ, 4, "ok", by_party=None)
    photo = q(
        session,
        "INSERT INTO service.issue_photo (issue_id, stage, media_type, content) SELECT "
        "issue_id, 'after', 'image/png', '\\x89'::bytea FROM service.pm_occurrence WHERE id = :o "
        "RETURNING id",
        o=occ,
    ).scalar_one()
    pm.mark(session, occ, 4, "ok", by_party=None, reading=Decimal("412"), photo_id=photo)
    [found] = pm.complete(session, occ, by_party=None)
    row = q(
        session,
        "SELECT category, summary, their_words, equipment_id, found_on_pm "
        "FROM service.service_issue WHERE id = :i",
        i=found,
    ).one()
    assert row.category == "routine_maintenance" and row.equipment_id == gen
    assert row.found_on_pm == occ and row.their_words == "Battery reads 9 volts"


def test_a_meter_plan_waits_for_readings_and_comes_due_on_the_figure(session, ke):
    pump = _piece(session, ke, "well_pump", place="Well 2", meter_unit="hours")
    t = pm.create_template(
        session,
        property_id=ke["property"],
        name="Pump Service",
        kind="well_pump",
        trigger="meter",
        every_meter=Decimal("500"),
        source="Manufacturer manual, service intervals",
        steps=[pm.Step("Check the pressure switch", needs_reading="psi")],
    )
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        equipment_id=pump,
        starts_on=date(2027, 1, 1),
    )
    assert pm.schedule(session, [ke["property"]], date(2027, 1, 2))[0]["state"] == "no_reading"
    pm.record_reading(session, pump, Decimal("1200"))
    assert pm.schedule(session, [ke["property"]], date(2027, 1, 2))[0]["next_meter"] == 1700
    with db_raises(session, DBAPIError, "never lower"):
        pm.record_reading(session, pump, Decimal("1100"))
    pm.record_reading(session, pump, Decimal("1710"))
    [occ] = pm.generate(session, [ke["property"]], date(2027, 3, 1))
    due = q(
        session, "SELECT due_meter FROM service.pm_occurrence WHERE id = :o", o=occ
    ).scalar_one()
    assert due == Decimal("1710")
    heater = _piece(session, ke, "water_heater")
    with db_raises(session, DBAPIError, "no meter"):
        pm.record_reading(session, heater, Decimal("1"))


def test_plans_refuse_the_wrong_kind_or_maker_and_skips_cancel_with_a_reason(session, ke):
    heater = _piece(session, ke, "water_heater", make="Rheem")
    t = _library(session, "Heating Pre-Season Service", "furnace")
    with db_raises(session, DBAPIError, "another kind"):
        pm.add_plan(
            session,
            property_id=ke["property"],
            template_id=t,
            equipment_id=heater,
            starts_on=date(2027, 1, 1),
        )
    ao = _quarterly(session, ke, make="A. O. Smith")
    with db_raises(session, DBAPIError, "another manufacturer"):
        pm.add_plan(
            session,
            property_id=ke["property"],
            template_id=ao,
            equipment_id=heater,
            starts_on=date(2027, 1, 1),
        )
    mine = _quarterly(session, ke)
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=mine,
        equipment_id=heater,
        starts_on=date(2027, 1, 1),
    )
    [occ] = pm.generate(session, [ke["property"]], date(2027, 1, 1))
    with pytest.raises(ValueError):
        pm.skip(session, occ, "")
    pm.skip(session, occ, "Heater out of service for replacement")
    status = q(
        session,
        "SELECT i.status::text FROM service.service_issue i JOIN service.pm_occurrence o "
        "ON o.issue_id = i.id WHERE o.id = :o",
        o=occ,
    ).scalar_one()
    assert status == "cancelled"
    c = pm.compliance(session, [ke["property"]], date(2027, 1, 20))
    assert c["due"] == 1 and c["skipped"] == 1 and c["rate"] is None


def test_compliance_counts_on_time_late_and_overdue(session, ke):
    heater = _piece(session, ke, "water_heater")
    t = pm.create_template(
        session,
        property_id=ke["property"],
        name="Look Over",
        kind="water_heater",
        trigger="time",
        every="1 month",
        lead_days=0,
        source="Property supplement S-04",
        steps=[pm.Step("Look for leaks")],
    )
    pm.add_plan(
        session,
        property_id=ke["property"],
        template_id=t,
        equipment_id=heater,
        starts_on=date(2027, 1, 1),
    )
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/Detroit")
    [jan] = pm.generate(session, [ke["property"]], date(2027, 1, 1))
    pm.mark(session, jan, 1, "ok", by_party=None)
    pm.complete(session, jan, by_party=None, at=datetime(2027, 1, 1, 15, tzinfo=tz))
    [feb] = pm.generate(session, [ke["property"]], date(2027, 2, 1))
    pm.mark(session, feb, 1, "ok", by_party=None)
    pm.complete(session, feb, by_party=None, at=datetime(2027, 2, 4, 9, tzinfo=tz))
    pm.generate(session, [ke["property"]], date(2027, 3, 1))
    c = pm.compliance(session, [ke["property"]], date(2027, 3, 10))
    assert (c["due"], c["on_time"], c["late"], c["overdue"]) == (3, 1, 1, 1)
    assert c["rate"] == 33


def test_the_forecast_places_community_equipment_by_the_end_of_its_life(session, ke):
    _piece(session, ke, "furnace", installed_on=date(2010, 5, 1), replacement_cost=4200)
    _piece(
        session,
        ke,
        "water_heater",
        place="Office",
        installed_on=date(2020, 3, 1),
        expected_life_years=Decimal("8"),
    )
    _piece(session, ke, "water_heater", place="Shop")  # no install date
    _piece(session, ke, "washer", place="Home", owned_by="resident", installed_on=date(2015, 1, 1))
    f = pm.forecast(session, [ke["property"]], date(2027, 6, 1), years=5)
    y2027, y2028 = f["years"][0], f["years"][1]
    assert y2027["count"] == 0
    assert y2028["count"] == 1 and y2028["uncosted"] == 1  # 2020 + 8 years, no cost on file
    furnace_year = next(b for b in f["years"] if b["count"] and b["cost"] == 4200)
    assert furnace_year["year"] == 2030  # 2010 + 20 (midpoint of 15 to 25)
    assert len(f["undated"]) == 1 and f["total"] == 4200
