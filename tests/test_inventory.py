from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import db_raises
from upp.entity import EntityKind, create_entity

D = datetime(2026, 12, 4, tzinfo=UTC)


def q(session, sql, **params):
    return session.execute(text(sql), params)


def one(session, sql, **params):
    return q(session, sql, **params).scalar_one()


@pytest.fixture
def ke(session):
    return build_community(session)


def build_community(session):
    """A Kingsbrook-like community: lots, an RV site and a nightly cottage."""
    prop = create_entity(
        session, shortcode="KEP", legal_name="Kingsbrook Estates", kind=EntityKind.PROPERTY
    ).id
    q(
        session,
        "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, address_line1, "
        "locality, region, postal_code, jurisdiction, time_zone) VALUES (:e, "
        "'manufactured_housing', '1 Community Way', 'Anytown', 'MI', '48000', 'US-MI', "
        "'America/Detroit')",
        e=prop,
    )

    def category(code, name):
        return one(
            session,
            "INSERT INTO inventory.space_category (property_id, code, name) "
            "VALUES (:p, :c, :n) RETURNING id",
            p=prop,
            c=code,
            n=name,
        )

    def space(code, kind, cat=None, modes="{}", parent=None):
        return one(
            session,
            "INSERT INTO inventory.space (property_id, parent_id, space_type, code, "
            "category_id, occupancy_modes) VALUES (:p, :parent, :t, :c, :cat, :m) RETURNING id",
            p=prop,
            parent=parent,
            t=kind,
            c=code,
            cat=cat,
            m=modes,
        )

    lot_class = category("STD-LOT", "Standard lot")
    rv = category("RV", "RV site")
    cottage = category("COTTAGE", "Nightly cottage")
    section = space("SEC-A", "section")
    return {
        "property": prop,
        "lot_class": lot_class,
        "rv": rv,
        "cottage_cat": cottage,
        "section": section,
        "lot1": space("A-001", "lot", lot_class, "{lot_lease}", section),
        "lot2": space("A-002", "lot", lot_class, "{lot_lease}", section),
        "rv1": space("RV-01", "rv_site", rv, "{nightly,seasonal}", section),
        "cottage": space("C-01", "cottage", cottage, "{nightly,long_term_lease}", section),
        "space": space,
        "category": category,
    }


def claim(session, space_id, start, end, reason="reservation"):
    return one(
        session,
        "INSERT INTO inventory.occupancy_claim (space_id, during, reason) "
        "VALUES (:s, tstzrange(:a, :b, '[)'), :r) RETURNING id",
        s=space_id,
        a=start,
        b=end,
        r=reason,
    )


# Properties and the tree ------------------------------------------------------------


def test_profile_belongs_to_a_property_entity(session):
    spe = create_entity(session, shortcode="KE", legal_name="Owner LLC", kind=EntityKind.SPE).id
    with db_raises(session, DBAPIError, match="entity of kind property"):
        q(
            session,
            "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
            "address_line1, locality, region, postal_code, jurisdiction, time_zone) "
            "VALUES (:e, 'multifamily', 'x', 'x', 'x', 'x', 'x', 'UTC')",
            e=spe,
        )


def test_unknown_time_zone_is_refused(session):
    p = create_entity(session, shortcode="P1", legal_name="P", kind=EntityKind.PROPERTY).id
    with db_raises(session, DBAPIError, match="unknown time zone"):
        q(
            session,
            "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
            "address_line1, locality, region, postal_code, jurisdiction, time_zone) "
            "VALUES (:e, 'hospitality', 'x', 'x', 'x', 'x', 'x', 'Mars/Olympus')",
            e=p,
        )


def test_rentable_spaces_need_a_category_and_a_mode(session, ke):
    with db_raises(session, IntegrityError, match="rentable_has_category"):
        ke["space"]("A-003", "lot")
    with db_raises(session, IntegrityError, match="structure_not_sold"):
        ke["space"]("BLDG", "building", ke["lot_class"], "{lot_lease}")


def test_a_space_cannot_sit_inside_itself(session, ke):
    with db_raises(session, DBAPIError, match="inside itself"):
        q(
            session,
            "UPDATE inventory.space SET parent_id = :lot WHERE id = :sec",
            lot=ke["lot1"],
            sec=ke["section"],
        )


def test_parent_and_category_must_belong_to_the_same_property(session, ke):
    other = create_entity(session, shortcode="OP", legal_name="O", kind=EntityKind.PROPERTY).id
    q(
        session,
        "INSERT INTO inventory.property_profile (entity_id, primary_asset_class, "
        "address_line1, locality, region, postal_code, jurisdiction, time_zone) "
        "VALUES (:e, 'multifamily', 'x', 'x', 'x', 'x', 'x', 'UTC')",
        e=other,
    )
    with db_raises(session, IntegrityError):
        q(
            session,
            "INSERT INTO inventory.space (property_id, space_type, code, category_id, "
            "occupancy_modes) VALUES (:p, 'apartment', '101', :c, '{long_term_lease}')",
            p=other,
            c=ke["lot_class"],
        )


# Homes on lots ----------------------------------------------------------------------


def test_a_home_is_placed_on_one_lot_and_a_lot_holds_one_home(session, ke):
    h1 = one(
        session,
        "INSERT INTO inventory.home (serial_number, hud_labels, title_state) "
        "VALUES ('MI123A', '{PFS1234567}', 'MI') RETURNING id",
    )
    h2 = one(session, "INSERT INTO inventory.home (serial_number) VALUES ('MI999B') RETURNING id")
    place = (
        "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
        "VALUES (:h, :l, daterange(:a, :b))"
    )
    q(session, place, h=h1, l=ke["lot1"], a="2020-01-01", b="2026-06-01")
    q(session, place, h=h1, l=ke["lot2"], a="2026-06-01", b=None)  # moved
    with db_raises(session, IntegrityError, match="home_in_one_place"):
        q(session, place, h=h1, l=ke["lot1"], a="2026-07-01", b=None)
    with db_raises(session, IntegrityError, match="lot_holds_one_home"):
        q(session, place, h=h2, l=ke["lot2"], a="2026-08-01", b=None)
    q(session, place, h=h2, l=ke["lot1"], a="2026-08-01", b=None)


def test_a_home_goes_on_a_lot_only(session, ke):
    h = one(session, "INSERT INTO inventory.home (serial_number) VALUES ('X1') RETURNING id")
    with db_raises(session, DBAPIError, match="placed on a lot"):
        q(
            session,
            "INSERT INTO inventory.home_placement (home_id, lot_id, valid) "
            "VALUES (:h, :l, daterange('2026-01-01', NULL))",
            h=h,
            l=ke["rv1"],
        )


def test_a_home_has_at_most_one_owner(session, ke):
    p = one(
        session, "INSERT INTO identity.party (kind, given_name) VALUES ('person', 'R') RETURNING id"
    )
    with db_raises(session, IntegrityError, match="home_one_owner"):
        q(
            session,
            "INSERT INTO inventory.home (serial_number, owner_party_id, owner_entity_id) "
            "VALUES ('X2', :p, :e)",
            p=p,
            e=ke["property"],
        )


# One availability calendar ----------------------------------------------------------


def test_two_live_claims_on_one_space_can_never_overlap(session, ke):
    claim(session, ke["cottage"], D, D + timedelta(days=3))
    with db_raises(session, IntegrityError, match="no_double_booking"):
        claim(session, ke["cottage"], D + timedelta(days=2), D + timedelta(days=5))


def test_a_lease_and_a_hotel_stay_meet_on_the_same_calendar(session, ke):
    claim(session, ke["cottage"], D, D + timedelta(days=3), reason="reservation")
    with db_raises(session, IntegrityError, match="no_double_booking"):
        claim(session, ke["cottage"], D + timedelta(days=1), None, reason="lease")


def test_checkout_and_checkin_on_the_same_day_do_not_collide(session, ke):
    checkout = D.replace(hour=16)  # 11:00 Detroit
    claim(session, ke["rv1"], D - timedelta(days=2), checkout)
    claim(session, ke["rv1"], checkout, D + timedelta(days=2))


def test_a_released_claim_frees_the_space(session, ke):
    c = claim(session, ke["cottage"], D, D + timedelta(days=3))
    q(session, "UPDATE inventory.occupancy_claim SET released_at = now() WHERE id = :c", c=c)
    claim(session, ke["cottage"], D, D + timedelta(days=3))


def test_a_claim_needs_a_mode_the_space_permits(session, ke):
    with db_raises(session, DBAPIError, match="does not permit reservation"):
        claim(session, ke["lot1"], D, D + timedelta(days=1), reason="reservation")
    claim(session, ke["lot1"], D, None, reason="lot_lease")


def test_out_of_order_fits_any_rentable_space(session, ke):
    claim(session, ke["lot2"], D, D + timedelta(days=1), reason="out_of_order")


def test_structure_cannot_be_claimed(session, ke):
    with db_raises(session, DBAPIError, match="not rentable"):
        claim(session, ke["section"], D, D + timedelta(days=1), reason="hold")


def test_claims_are_released_not_deleted(session, ke):
    c = claim(session, ke["cottage"], D, D + timedelta(days=1))
    with db_raises(session, DBAPIError, match="never deleted"):
        q(session, "DELETE FROM inventory.occupancy_claim WHERE id = :c", c=c)


def test_availability_by_category(session, ke):
    claim(session, ke["lot1"], D, None, reason="lot_lease")
    free = q(
        session,
        "SELECT code FROM inventory.available_spaces(:c, tstzrange(:a, :b))",
        c=ke["lot_class"],
        a=D + timedelta(days=30),
        b=D + timedelta(days=60),
    )
    assert free.scalars().all() == ["A-002"]


def test_two_simultaneous_bookings_of_the_same_space_cannot_both_succeed(ledger_url):
    """The calendar holds under concurrency: the second writer waits for the first and
    then fails, rather than both committing."""
    import threading

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(ledger_url)
    with Session(engine) as s:
        spaces = build_community(s)
        s.commit()
        cottage = spaces["cottage"]

    results: dict[str, str] = {}
    first_inserted = threading.Event()

    def book(name, hold_open):
        with engine.connect() as c:
            try:
                c.execute(
                    text(
                        "INSERT INTO inventory.occupancy_claim (space_id, during, reason) "
                        "VALUES (:s, tstzrange(:a, :b), 'reservation')"
                    ),
                    {"s": cottage, "a": D, "b": D + timedelta(days=2)},
                )
                if hold_open:
                    first_inserted.set()
                    threading.Event().wait(0.5)
                c.commit()
                results[name] = "booked"
            except IntegrityError:
                results[name] = "refused"

    t1 = threading.Thread(target=book, args=("first", True))
    t1.start()
    first_inserted.wait(5)
    t2 = threading.Thread(target=book, args=("second", False))
    t2.start()
    t1.join()
    t2.join()
    engine.dispose()
    assert results == {"first": "booked", "second": "refused"}
