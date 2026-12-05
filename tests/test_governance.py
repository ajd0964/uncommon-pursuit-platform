"""Governance (migration 0009, decision 0005): canon standards as data, retention, audit,
documents under shortcodes, legal holds."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import as_role, db_raises, run_deferred_checks
from tests.test_inventory import build_community
from tests.test_privacy_controls import _signed_in
from upp.entity import change_shortcode
from upp.governance import (
    DocumentUnderHold,
    StandardMissing,
    change_document_status,
    file_document,
    open_legal_hold,
    release_legal_hold,
    standard_at,
)
from upp.identity.service import create_person, grant_role

T0 = date(2026, 1, 1)


def q(session, sql, **params):
    return session.execute(text(sql), params)


# Canon standards ---------------------------------------------------------------------------


def test_the_d02_response_clocks_are_loaded_with_their_citation(session):
    s = standard_at(session, "service.emergency_maintenance")
    assert s.response_target == timedelta(minutes=60)
    assert s.response_act == "on_site"
    assert s.resolution_rule == "same_day"
    assert s.citation == "D02 v157 §06 Response Time Standards"
    routine = standard_at(session, "service.routine_maintenance")
    assert routine.response_target == timedelta(hours=4)
    assert routine.resolution_target == timedelta(hours=24)
    assert routine.resolution_share == Decimal("0.900")
    codes = {r[0] for r in q(session, "SELECT code FROM governance.standard")}
    assert {c for c in codes if c.startswith("service.")} == {
        "service.emergency_maintenance",
        "service.routine_maintenance",
        "service.resident_inquiry",
        "service.package_notification",
        "service.noise_neighbor",
        "service.move_in_punch_list",
        "service.online_review",
        "service.renewal_outreach",
        "service.tour_request",
    }


def test_the_authority_guidelines_match_d02(session):
    amounts = {
        code: standard_at(session, code).amount
        for code in (
            "authority.front_desk",
            "authority.maintenance_technician",
            "authority.general_manager",
            "authority.on_call_emergency",
        )
    }
    assert amounts == {
        "authority.front_desk": Decimal("100.00"),
        "authority.maintenance_technician": Decimal("250.00"),
        "authority.general_manager": Decimal("500.00"),
        "authority.on_call_emergency": Decimal("1000.00"),
    }


def test_a_standard_is_changed_by_closing_it_not_editing_it(session):
    with db_raises(session, DBAPIError, "closing it"):
        q(
            session,
            "UPDATE governance.standard SET response_target = '2 hours' "
            "WHERE code = 'service.emergency_maintenance'",
        )
    q(
        session,
        "UPDATE governance.standard SET effective = daterange(lower(effective), '2027-01-01') "
        "WHERE code = 'service.emergency_maintenance'",
    )
    q(
        session,
        "INSERT INTO governance.standard (code, name, domain, response_target, response_act, "
        "resolution_rule, canon_document, canon_version, canon_section, canon_text, effective) "
        "VALUES ('service.emergency_maintenance', 'Emergency maintenance', 'service_response', "
        "'45 minutes', 'on_site', 'same_day', 'D02', 'v158', '§06', 'On-site within 45 min', "
        "'[2027-01-01,)')",
    )
    assert standard_at(
        session, "service.emergency_maintenance", date(2026, 12, 31)
    ).response_target == timedelta(minutes=60)  # noqa: E501
    assert standard_at(
        session, "service.emergency_maintenance", date(2027, 1, 1)
    ).response_target == timedelta(minutes=45)  # noqa: E501
    with db_raises(session, IntegrityError, "standard_one_in_force"):
        q(
            session,
            "INSERT INTO governance.standard (code, name, domain, canon_document, "
            "canon_version, canon_section, canon_text, effective) VALUES "
            "('service.emergency_maintenance', 'x', 'service_response', 'D02', 'v158', "
            "'§06', 'x', '[2027-06-01,)')",
        )


def test_a_missing_standard_is_an_error_not_a_default(session):
    with pytest.raises(StandardMissing):
        standard_at(session, "service.emergency_maintenance", date(2020, 1, 1))


def test_the_retention_schedule_matches_d17(session):
    rows = {
        r.code: r
        for r in q(
            session, "SELECT code, period, permanent, starts_at FROM governance.retention_class"
        )
    }
    assert len(rows) == 15
    assert q(
        session,
        "SELECT period = interval '7 years' FROM governance.retention_class "
        "WHERE code = 'lease_agreement'",
    ).scalar_one()
    assert rows["financial_statement"].permanent
    assert rows["incident_report"].starts_at == "creation"


# Documents and legal holds -------------------------------------------------------------------


@pytest.fixture
def ke(session):
    return build_community(session)


def test_documents_are_filed_under_the_live_shortcode_and_keep_it(session, ke):
    prop = ke["property"]
    doc = file_document(
        session,
        prop,
        title="Lot lease A-001",
        media_type="application/pdf",
        content=b"%PDF lease",
        retention_class="lease_agreement",
    )
    key, code = q(
        session, "SELECT storage_key, shortcode FROM governance.document WHERE id = :d", d=doc
    ).one()
    assert code == "KEP" and key.startswith("KEP/lease_agreement/")
    change_shortcode(session, prop, "KEE", reason="rename", actor="ops")
    assert (
        q(session, "SELECT shortcode FROM governance.document WHERE id = :d", d=doc).scalar_one()
        == "KEP"
    )
    later = file_document(
        session,
        prop,
        title="Lot lease A-002",
        media_type="application/pdf",
        content=b"%PDF lease 2",
        retention_class="lease_agreement",
    )
    assert (
        q(session, "SELECT shortcode FROM governance.document WHERE id = :d", d=later).scalar_one()
        == "KEE"
    )
    with db_raises(session, DBAPIError, "fixed"):
        q(session, "UPDATE governance.document SET storage_key = 'x/y' WHERE id = :d", d=doc)
    with db_raises(session, DBAPIError, "never deleted"):
        q(session, "DELETE FROM governance.document WHERE id = :d", d=doc)


def test_a_status_change_needs_its_logged_approval(session, ke):
    doc = file_document(
        session,
        ke["property"],
        title="Old report",
        media_type="text/plain",
        content=b"x",
        retention_class="service_record",
    )
    with db_raises(session, DBAPIError, "record the status change"):
        q(session, "UPDATE governance.document SET status = 'inactive' WHERE id = :d", d=doc)
        run_deferred_checks(session)
    change_document_status(
        session, doc, "inactive", reason="retention period ended", approved_by="Principal"
    )
    run_deferred_checks(session)
    assert (
        q(session, "SELECT status FROM governance.document WHERE id = :d", d=doc).scalar_one()
        == "inactive"
    )


def test_a_legal_hold_blocks_erasure_until_released(session, ke):
    resident = create_person(session, "Avery", "Stone")
    grant_role(session, resident, "resident", ke["property"], start=_t0())
    doc = file_document(
        session,
        ke["property"],
        title="Move-out report",
        media_type="application/pdf",
        content=b"%PDF",
        retention_class="condition_report",
        links=[("identity.party", resident)],
    )
    hold = open_legal_hold(
        session,
        "Stone v. Kingsbrook",
        "anticipated_litigation",
        opened_by="counsel",
        scope=[("party", resident)],
    )
    with pytest.raises(DocumentUnderHold):
        change_document_status(
            session, doc, "erased", reason="erasure request", approved_by="Principal"
        )
    entry = q(
        session,
        "INSERT INTO identity.dossier_entry (party_id, audience, category, body, source, "
        "retention_class) VALUES (:p, 'resident', 'operational', 'x', 'office', 'r') "
        "RETURNING id",
        p=resident,
    ).scalar_one()
    with db_raises(session, DBAPIError, "legal hold"):
        q(session, "DELETE FROM identity.dossier_entry WHERE id = :e", e=entry)

    release_legal_hold(session, hold, released_by="counsel", reason="matter closed")
    change_document_status(
        session, doc, "erased", reason="erasure request", approved_by="Principal"
    )
    run_deferred_checks(session)
    with db_raises(session, DBAPIError, "cannot be restored"):
        q(session, "UPDATE governance.document SET status = 'active' WHERE id = :d", d=doc)


def test_an_entity_wide_hold_covers_every_document_of_the_entity(session, ke):
    doc = file_document(
        session,
        ke["property"],
        title="Incident",
        media_type="text/plain",
        content=b"i",
        retention_class="incident_report",
    )
    open_legal_hold(
        session,
        "Regulator inquiry",
        "regulatory_inquiry",
        opened_by="counsel",
        scope=[("entity", ke["property"])],
    )
    with pytest.raises(DocumentUnderHold):
        change_document_status(session, doc, "erased", reason="x", approved_by="Principal")


# The audit trail ---------------------------------------------------------------------------------


def test_changes_are_audited_by_column_without_values(session, ke):
    p = create_person(session, "Riley", "Moss")
    q(session, "SELECT set_config('upp.change_reason', 'resident asked', true)")
    q(session, "UPDATE identity.party SET preferred_name = 'Ri' WHERE id = :p", p=p)
    rows = q(
        session,
        "SELECT action, columns, reason FROM governance.audit_event "
        "WHERE table_name = 'identity.party' AND record_id = :p ORDER BY occurred_at",
        p=p,
    ).all()
    assert [r.action for r in rows] == ["insert", "update"]
    assert "preferred_name" in rows[1].columns
    assert rows[1].reason == "resident asked"
    dump = q(
        session, "SELECT string_agg(to_jsonb(a)::text, ' ') FROM governance.audit_event a"
    ).scalar_one()
    assert '"Ri"' not in dump  # the new value is not copied into the trail


def test_the_audit_trail_is_append_only(session, ke):
    create_person(session, "Riley", "Moss")
    with db_raises(session, DBAPIError, "append-only"):
        q(session, "DELETE FROM governance.audit_event")
    with db_raises(session, DBAPIError, "append-only"):
        q(session, "UPDATE governance.audit_event SET actor = 'x'")


def test_a_dossier_read_through_the_doors_is_logged_with_its_purpose(session, ke):
    kp = ke["property"]
    resident = create_person(session, "Avery", "Stone", registered_at=kp)
    grant_role(session, resident, "resident", kp, start=_t0())
    q(
        session,
        "INSERT INTO identity.dossier_entry (party_id, audience, category, body, source, "
        "retention_class) VALUES (:p, 'resident', 'operational', 'Prefers mornings', 'office', "
        "'resident_dossier')",
        p=resident,
    )
    member, _, token = _signed_in(session, "Jordan", "Blake", "j@example.com", "team_member", kp)
    with as_role(session, "upp_app", token):
        rows = q(
            session, "SELECT body FROM identity.read_dossier(:p, 'schedule a repair')", p=resident
        ).all()
        assert [r.body for r in rows] == ["Prefers mornings"]
        with db_raises(session, DBAPIError, "stated purpose"):
            q(session, "SELECT * FROM identity.read_dossier(:p, '')", p=resident)
    view = q(
        session,
        "SELECT actor_party, purpose FROM governance.audit_event WHERE action = 'view'",
    ).one()
    assert view.actor_party == member and view.purpose == "schedule a repair"


def test_the_doors_cannot_see_legal_holds_or_the_audit_trail(session, ke):
    kp = ke["property"]
    _, _, token = _signed_in(session, "Jordan", "Blake", "j@example.com", "team_member", kp)
    with as_role(session, "upp_app", token):
        with db_raises(session, DBAPIError, "permission denied"):
            q(session, "SELECT * FROM governance.legal_hold")
        with db_raises(session, DBAPIError, "permission denied"):
            q(session, "SELECT * FROM governance.audit_event")
        assert q(session, "SELECT count(*) FROM governance.standard").scalar_one() > 0


def _t0():
    from datetime import UTC, datetime

    return datetime(2026, 1, 1, tzinfo=UTC)
