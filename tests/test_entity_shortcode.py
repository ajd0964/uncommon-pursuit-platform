from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from upp.entity import (
    EntityKind,
    InvalidShortcode,
    ShortcodeAssignment,
    ShortcodeUnavailable,
    change_shortcode,
    create_entity,
    normalise_shortcode,
    shortcode_at,
)
from upp.entity.service import find_by_shortcode


def make(session, code="KE", name="Kingsbrook Estates MHC - Michigan, LLC", kind=EntityKind.SPE):
    return create_entity(session, shortcode=code, legal_name=name, kind=kind, actor="test")


# Form -------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["K", "KE", "KE1", "TIRE", "A1B2", " ke ", "tir"])
def test_valid_codes_are_accepted_and_stored_upper_case(code):
    assert normalise_shortcode(code) == code.strip().upper()


@pytest.mark.parametrize("code", ["", "1KE", "KEABC", "K-E", "K E", "É", "KE_"])
def test_invalid_codes_are_refused_by_the_application(code):
    with pytest.raises(InvalidShortcode):
        normalise_shortcode(code)


@pytest.mark.parametrize("code", ["ke", "1KE", "KEABC", "K-E", ""])
def test_invalid_codes_are_refused_by_the_database(session, code):
    with pytest.raises(IntegrityError):
        session.execute(
            text(
                "INSERT INTO entity.entity (shortcode, legal_name, kind) "
                "VALUES (:c, 'Direct write', 'other')"
            ),
            {"c": code},
        )


# Assignment and history -------------------------------------------------------


def test_creation_records_the_initial_assignment(session):
    e = make(session)
    a = session.get(ShortcodeAssignment, "KE")
    assert a.entity_id == e.id
    assert a.reason == "initial assignment"
    assert a.assigned_by == "test"
    assert a.retired_at is None


def test_two_entities_cannot_hold_the_same_code(session):
    make(session)
    with pytest.raises(ShortcodeUnavailable):
        make(session, name="Another LLC")


def test_change_keeps_the_old_code_in_history(session):
    e = make(session)
    before = session.execute(text("SELECT clock_timestamp()")).scalar_one()
    change_shortcode(session, e.id, "KBE", reason="Rebrand", actor="ara")
    after = session.execute(text("SELECT clock_timestamp()")).scalar_one()

    old = session.get(ShortcodeAssignment, "KE")
    new = session.get(ShortcodeAssignment, "KBE")
    assert old.retired_at is not None and old.retired_by == "ara"
    assert new.retired_at is None and new.reason == "Rebrand" and new.assigned_by == "ara"
    assert shortcode_at(session, e.id, before) == "KE"
    assert shortcode_at(session, e.id, after) == "KBE"
    assert find_by_shortcode(session, "kbe").id == e.id
    assert find_by_shortcode(session, "KE") is None


def test_no_code_in_force_before_the_entity_existed(session):
    e = make(session)
    assert shortcode_at(session, e.id, datetime(2000, 1, 1, tzinfo=UTC)) is None


def test_a_retired_code_is_never_reused_by_another_entity(session):
    e = make(session)
    change_shortcode(session, e.id, "KBE", reason="Rebrand")
    with pytest.raises(ShortcodeUnavailable):
        make(session, code="KE", name="Kensington Estates LLC")


def test_a_retired_code_is_never_reclaimed_by_its_own_entity(session):
    e = make(session)
    change_shortcode(session, e.id, "KBE", reason="Rebrand")
    with pytest.raises(ShortcodeUnavailable):
        change_shortcode(session, e.id, "KE", reason="Change back")


def test_dissolution_does_not_free_the_code(session):
    e = make(session)
    e.dissolved_on = datetime(2026, 12, 31).date()
    session.flush()
    with pytest.raises(ShortcodeUnavailable):
        make(session, name="Successor LLC")


def test_database_refuses_reuse_even_from_a_direct_write(session):
    e = make(session)
    session.execute(text("SELECT set_config('upp.change_reason', 'Rebrand', true)"))
    session.execute(text("UPDATE entity.entity SET shortcode = 'KBE' WHERE id = :id"), {"id": e.id})
    with pytest.raises(IntegrityError, match="can never be reused"):
        session.execute(
            text(
                "INSERT INTO entity.entity (shortcode, legal_name, kind) "
                "VALUES ('KE', 'Direct write', 'other')"
            )
        )


def test_change_without_a_reason_is_refused(session):
    e = make(session)
    with pytest.raises(ValueError):
        change_shortcode(session, e.id, "KBE", reason="  ")
    with pytest.raises(IntegrityError, match="requires a reason"):
        session.execute(
            text("UPDATE entity.entity SET shortcode = 'KBE' WHERE id = :id"), {"id": e.id}
        )


def test_changing_to_the_same_code_is_a_no_op(session):
    e = make(session)
    change_shortcode(session, e.id, "ke", reason="Retyped")
    assert session.get(ShortcodeAssignment, "KE").retired_at is None


# Permanence -------------------------------------------------------------------


def test_entities_are_never_deleted(session):
    e = make(session)
    with pytest.raises(DBAPIError, match="never deleted"):
        session.execute(text("DELETE FROM entity.entity WHERE id = :id"), {"id": e.id})


def test_shortcode_history_is_never_deleted(session):
    make(session)
    with pytest.raises(DBAPIError, match="never deleted"):
        session.execute(text("DELETE FROM entity.shortcode_assignment WHERE shortcode = 'KE'"))


def test_shortcode_history_cannot_be_rewritten(session):
    make(session)
    with pytest.raises(DBAPIError, match="cannot be altered"):
        session.execute(
            text("UPDATE entity.shortcode_assignment SET reason = 'edited' WHERE shortcode = 'KE'")
        )


def test_a_retired_assignment_cannot_be_reopened(session):
    e = make(session)
    change_shortcode(session, e.id, "KBE", reason="Rebrand")
    with pytest.raises(DBAPIError, match="cannot be altered"):
        session.execute(
            text("UPDATE entity.shortcode_assignment SET retired_at = NULL WHERE shortcode = 'KE'")
        )
