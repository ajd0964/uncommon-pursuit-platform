from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import run_deferred_checks
from upp.entity import EntityKind, create_entity, ownership_on, record_ownership


@pytest.fixture
def tree(session):
    def mk(code, kind=EntityKind.SPE):
        return create_entity(session, shortcode=code, legal_name=f"{code} LLC", kind=kind)

    return {
        "TIR": mk("TIR", EntityKind.ENTERPRISE),
        "F1": mk("F1", EntityKind.FUND),
        "JVP": mk("JVP", EntityKind.OTHER),
        "KE": mk("KE"),
        "KEP": mk("KEP", EntityKind.PROPERTY),
    }


def own(session, parent, child, pct, start=date(2024, 1, 1), end=None):
    return record_ownership(
        session, parent_id=parent.id, child_id=child.id, percentage=pct, start=start, end=end
    )


def test_tree_is_read_for_a_date(session, tree):
    own(session, tree["TIR"], tree["F1"], "100")
    own(session, tree["F1"], tree["KE"], "60")
    own(session, tree["JVP"], tree["KE"], "40")
    own(session, tree["KE"], tree["KEP"], "100")
    run_deferred_checks(session)

    holdings = ownership_on(session, tree["TIR"].id, date(2026, 12, 4))
    assert [(h.child_id, h.depth) for h in holdings] == [
        (tree["F1"].id, 1),
        (tree["KE"].id, 2),
        (tree["KEP"].id, 3),
    ]
    assert ownership_on(session, tree["TIR"].id, date(2023, 6, 1)) == []


def test_joint_venture_with_two_parents(session, tree):
    own(session, tree["F1"], tree["KE"], "50")
    own(session, tree["JVP"], tree["KE"], "50")
    run_deferred_checks(session)


def test_total_over_100_percent_is_refused(session, tree):
    own(session, tree["F1"], tree["KE"], "60")
    own(session, tree["JVP"], tree["KE"], "40.000001")
    with pytest.raises(DBAPIError, match="totals"):
        run_deferred_checks(session)


def test_total_is_checked_on_each_date_not_overall(session, tree):
    # F1 sells its 60% to TIR on 2026-07-01: 100% on every date, never 160%.
    own(session, tree["F1"], tree["KE"], "60", end=date(2026, 7, 1))
    own(session, tree["TIR"], tree["KE"], "60", start=date(2026, 7, 1))
    own(session, tree["JVP"], tree["KE"], "40")
    run_deferred_checks(session)


def test_same_pair_cannot_overlap(session, tree):
    own(session, tree["F1"], tree["KE"], "10", end=date(2026, 1, 1))
    with pytest.raises(IntegrityError):
        own(session, tree["F1"], tree["KE"], "10", start=date(2025, 6, 1))


def test_entity_cannot_own_itself(session, tree):
    with pytest.raises(IntegrityError):
        own(session, tree["KE"], tree["KE"], "100")


def test_cycle_through_others_is_refused(session, tree):
    own(session, tree["TIR"], tree["F1"], "100")
    own(session, tree["F1"], tree["KE"], "100")
    run_deferred_checks(session)
    own(session, tree["KE"], tree["TIR"], "10")
    with pytest.raises(DBAPIError, match="would own itself"):
        run_deferred_checks(session)


def test_open_start_and_empty_ranges_are_refused(session, tree):
    with pytest.raises(IntegrityError):
        session.execute(
            text(
                "INSERT INTO entity.ownership (parent_id, child_id, percentage, valid) "
                "VALUES (:p, :c, 10, daterange(NULL, '2026-01-01'))"
            ),
            {"p": tree["F1"].id, "c": tree["KE"].id},
        )


def test_ownership_rows_are_never_deleted(session, tree):
    row = own(session, tree["F1"], tree["KE"], "100")
    run_deferred_checks(session)
    with pytest.raises(DBAPIError, match="never deleted"):
        session.execute(text("DELETE FROM entity.ownership WHERE id = :id"), {"id": row.id})
