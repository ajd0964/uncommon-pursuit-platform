"""Service domain (migration 0012): clocks from the canon, the Recovery Sequence, the
Authority Principle, keys after the punch list, incident clocks and the Daily Lineup."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.conftest import as_role, db_raises
from tests.test_agreement import _lease, _sign_all, _signable
from tests.test_agreement import ke as ke  # noqa: F401  (the Kingsbrook fixture)
from tests.test_privacy_controls import _second_property, _signed_in
from upp.agreement import activate, record_move_in
from upp.service import (
    acknowledge,
    act,
    apologize,
    complete_inspection,
    confirm_satisfaction,
    give_gesture,
    hold_lineup,
    leave_something_behind,
    lineup_brief,
    mark_recoveries_reviewed,
    open_recovery,
    plan_punch_list,
    report_incident,
    report_issue,
    resolve,
    respond,
    schedule_work_order,
)

DETROIT = ZoneInfo("America/Detroit")


def q(session, sql, **params):
    return session.execute(text(sql), params)


def _member(session, ke, login="morgan@example.com"):
    given = login.split("@")[0].title()
    party, _, token = _signed_in(session, given, "Hale", login, "team_member", ke["property"])
    return party, token


def test_routine_maintenance_clocks_come_from_d02(session, ke):
    at = datetime(2027, 3, 10, 9, 0, tzinfo=DETROIT)
    issue = report_issue(
        session,
        property_id=ke["property"],
        category="routine_maintenance",
        channel="phone",
        summary="Kitchen faucet drips",
        their_words="the faucet won't stop dripping",
        party_id=ke["avery"],
        space_id=ke["lot1"],
        reported_at=at,
    )
    assert issue.standard_code == "service.routine_maintenance"
    assert issue.response_due == at + timedelta(hours=4)
    assert issue.resolution_due == at + timedelta(hours=24)
    assert issue.resolution_share == Decimal("0.900")
    assert respond(session, issue.id, note="Acknowledged", at=at + timedelta(hours=3)) is True
    assert resolve(session, issue.id, note="Washer replaced", at=at + timedelta(hours=30)) is False
    with db_raises(session, DBAPIError, "clocks cannot be changed"):
        q(
            session,
            "UPDATE service.service_issue SET resolution_due = resolution_due + interval '1 day' "
            "WHERE id = :i",
            i=issue.id,
        )


def test_same_day_means_the_end_of_the_local_day(session, ke):
    at = datetime(2027, 3, 10, 22, 30, tzinfo=DETROIT)
    issue = report_issue(
        session,
        property_id=ke["property"],
        category="emergency_maintenance",
        channel="phone",
        summary="No heat",
        reported_at=at,
    )
    assert issue.response_due == at + timedelta(minutes=60)
    assert issue.resolution_due == datetime(2027, 3, 11, 0, 0, tzinfo=DETROIT)
    noise = report_issue(
        session,
        property_id=ke["property"],
        category="noise_neighbor",
        channel="text",
        summary="Loud music next door",
        reported_at=at,
    )
    assert noise.response_due == at + timedelta(minutes=30)
    assert noise.resolution_due == datetime(2027, 3, 11, 0, 0, tzinfo=DETROIT)
    other = report_issue(
        session, property_id=ke["property"], category="other", channel="email", summary="Hello"
    )
    assert (other.standard_code, other.response_due, other.resolution_due) == (None, None, None)


def test_an_unanswered_issue_shows_late_on_the_clock(session, ke):
    issue = report_issue(
        session,
        property_id=ke["property"],
        category="resident_inquiry",
        channel="email",
        summary="Question about trash day",
        reported_at=datetime.now(UTC) - timedelta(hours=5),
    )
    late = q(
        session,
        "SELECT response_late, resolution_late FROM service.issue_clock WHERE id = :i",
        i=issue.id,
    ).one()
    assert tuple(late) == (True, False)
    brief = lineup_brief(session, ke["property"], date.today())
    assert issue.id in brief.late_issues


def test_the_recovery_sequence_runs_in_order_and_closes_on_their_words(session, ke):
    gm, _ = _member(session, ke)
    issue = report_issue(
        session,
        property_id=ke["property"],
        category="routine_maintenance",
        channel="in_person",
        summary="Technician missed the appointment",
        party_id=ke["avery"],
    )
    case = open_recovery(session, issue.id)
    with db_raises(session, DBAPIError, "runs in order"):
        apologize(session, case, "We missed your 10 o'clock appointment on Tuesday.")
    acknowledge(session, case)
    with db_raises(session, DBAPIError, "recovery_apology_specific"):
        apologize(session, case, "Sorry.")
    apologize(session, case, "We missed your 10 o'clock appointment on Tuesday.")
    act(session, case, owner=gm, by=datetime.now(UTC) + timedelta(hours=4))
    with db_raises(session, DBAPIError, "runs in order"):
        confirm_satisfaction(session, case, "All fixed, thank you")
    with db_raises(session, DBAPIError, "reviewed at the Lineup after"):
        mark_recoveries_reviewed(session, [case], date.today())
    gesture = give_gesture(
        session,
        property_id=ke["property"],
        by_party=gm,
        authority_code="authority.general_manager",
        description="Dinner for two at the local restaurant",
        amount=Decimal("80.00"),
        for_party=ke["avery"],
        issue_id=issue.id,
    )
    leave_something_behind(session, case, gesture)
    with db_raises(session, DBAPIError, "recovery_confirmed_in_their_words"):
        confirm_satisfaction(session, case, " ")
    confirm_satisfaction(session, case, "All fixed, and thank you for the dinner")
    brief = lineup_brief(session, ke["property"], date.today())
    assert brief.recoveries_to_review == [case]
    mark_recoveries_reviewed(session, [case], date.today())
    assert lineup_brief(session, ke["property"], date.today()).recoveries_to_review == []


def test_a_gesture_over_the_guideline_is_never_refused_but_is_logged(session, ke):
    tech, _ = _member(session, ke)
    under = give_gesture(
        session,
        property_id=ke["property"],
        by_party=tech,
        authority_code="authority.maintenance_technician",
        description="Replaced a cracked porch light at no charge",
        amount=Decimal("250.00"),
    )
    assert (under.guideline, under.over_guideline, under.log_entry_id) == (
        Decimal("250.00"),
        False,
        None,
    )
    with db_raises(session, DBAPIError, "records the judgment"):
        give_gesture(
            session,
            property_id=ke["property"],
            by_party=tech,
            authority_code="authority.maintenance_technician",
            description="Hotel night during the water outage",
            amount=Decimal("310.00"),
        )
    over = give_gesture(
        session,
        property_id=ke["property"],
        by_party=tech,
        authority_code="authority.maintenance_technician",
        description="Hotel night during the water outage",
        amount=Decimal("310.00"),
        judgment="Family with an infant; no water until the main is repaired tomorrow.",
    )
    assert over.over_guideline is True
    kind, body = q(
        session,
        "SELECT kind, body FROM service.daily_log_entry WHERE id = :e",
        e=over.log_entry_id,
    ).one()
    assert kind == "authority_overage"
    assert "$310.00 against a $250.00 guideline" in body
    assert "infant" in body
    tomorrow = datetime.now(DETROIT).date() + timedelta(days=1)
    assert any(
        "infant" in b for b in lineup_brief(session, ke["property"], tomorrow).overages_since_last
    )


def test_keys_wait_for_a_complete_punch_list(session, ke):
    lease = _lease(session, ke)
    _signable(session, ke, lease)
    _sign_all(session, ke, lease)
    activate(session, lease)
    with db_raises(session, DBAPIError, "punch list is 100% complete"):
        record_move_in(session, lease, date(2027, 1, 1))
    punch, due = plan_punch_list(session, lease, move_in_on=date(2027, 1, 1), items_total=10)
    assert due == datetime(2026, 12, 30, 0, 0, tzinfo=DETROIT)
    assert complete_inspection(session, punch, items_complete=9) is False
    with db_raises(session, DBAPIError, "punch list is 100% complete"):
        record_move_in(session, lease, date(2027, 1, 1))
    assert complete_inspection(session, punch, items_complete=10) is True
    record_move_in(session, lease, date(2027, 1, 1))


@pytest.mark.parametrize(
    ("kind", "code", "hours"),
    [
        ("data_breach", "incident.data_breach_report", 2),
        ("threatening_interaction", "incident.threatening_interaction_notice", 2),
        ("major_emergency", "crisis.post_crisis_check_in", 48),
        ("injury", "incident.written_report", 24),
    ],
)
def test_incident_clocks_run_from_discovery(session, ke, kind, code, hours):
    found = datetime(2027, 5, 1, 14, 0, tzinfo=DETROIT)
    incident = report_incident(
        session, property_id=ke["property"], kind=kind, summary="Reported", discovered_at=found
    )
    assert incident.standard_code == code
    assert incident.report_due == found + timedelta(hours=hours)


def test_the_lineup_rotates_the_standards_and_logs_the_designee(session, ke):
    gm, _ = _member(session, ke)
    senior, _ = _member(session, ke, login="casey@example.com")
    numbers = []
    for day in range(8):
        hold_lineup(
            session,
            property_id=ke["property"],
            shift_date=date(2027, 4, 1) + timedelta(days=day),
            led_by=gm,
            recognition_round="Thanks to Casey for the snow clearing",
            story="A resident's daughter visited for the first time in a year",
            anticipation_check="Two move-ins this week",
            senior_designee=senior if day == 0 else None,
        )
        numbers.append(
            q(
                session,
                "SELECT standard_of_the_day FROM service.daily_lineup WHERE property_id = :p "
                "AND shift_date = :d",
                p=ke["property"],
                d=date(2027, 4, 1) + timedelta(days=day),
            ).scalar_one()
        )
    assert numbers == [1, 2, 3, 4, 5, 6, 7, 1]
    logged = q(
        session,
        "SELECT about_party, by_party FROM service.daily_log_entry "
        "WHERE kind = 'senior_designation' AND property_id = :p",
        p=ke["property"],
    ).all()
    assert [tuple(r) for r in logged] == [(senior, gm)]
    brief = lineup_brief(session, ke["property"], date(2027, 4, 9))
    assert (brief.standard_number, brief.standard_name) == (2, "Notice, Recognize, Respect")


def test_a_vendor_sees_a_work_order_only_within_a_bounded_window(session, ke):
    vendor, _ = _member(session, ke, login="vendor@example.com")
    issue = report_issue(
        session,
        property_id=ke["property"],
        category="routine_maintenance",
        channel="phone",
        summary="Skirting panel loose",
    )
    start = datetime(2027, 3, 16, 10, 0, tzinfo=DETROIT)
    with db_raises(session, DBAPIError, "work_order_vendor_access_bounded"):
        schedule_work_order(
            session,
            issue.id,
            assignee=vendor,
            assignee_kind="vendor",
            resident_summary="Your skirting panel, a technician Tuesday at 10",
        )
    schedule_work_order(
        session,
        issue.id,
        assignee=vendor,
        assignee_kind="vendor",
        resident_summary="Your skirting panel, a technician Tuesday at 10",
        scheduled=(start, start + timedelta(hours=2)),
        vendor_access=(start - timedelta(hours=1), start + timedelta(hours=4)),
    )


def test_issues_are_scoped_by_property_and_by_reporter(session, ke):
    kp = ke["property"]
    mp, _ = _second_property(session)
    _, ke_token = _member(session, ke)
    _, _, mp_token = _signed_in(session, "Riley", "Moss", "riley@example.com", "team_member", mp)
    resident, _, resident_token = _signed_in(
        session, "Quinn", "Park", "quinn@example.com", "resident", kp
    )
    report_issue(
        session, property_id=kp, category="resident_inquiry", channel="phone", summary="Gate code"
    )
    count = "SELECT count(*) FROM service.service_issue"
    with as_role(session, "upp_app", ke_token):
        assert q(session, count).scalar_one() == 1
    with as_role(session, "upp_app", mp_token):
        assert q(session, count).scalar_one() == 0
    with as_role(session, "upp_app", resident_token):
        assert q(session, count).scalar_one() == 0
        report_issue(
            session,
            property_id=kp,
            category="routine_maintenance",
            channel="app",
            summary="Porch step loose",
            party_id=resident,
        )
        assert q(session, count).scalar_one() == 1
        with db_raises(session, DBAPIError, "row-level security"):
            report_issue(
                session,
                property_id=kp,
                category="routine_maintenance",
                channel="phone",
                summary="Porch step loose",
                party_id=resident,
            )
        with db_raises(session, DBAPIError, "row-level security"):
            report_issue(
                session,
                property_id=kp,
                category="routine_maintenance",
                channel="app",
                summary="Porch step loose",
                party_id=resident,
                reported_at=datetime.now(UTC) - timedelta(days=2),
            )
