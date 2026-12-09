"""Agreement domain (migration 0010): the Kingsbrook lot lease from draft to move-out."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import as_role, db_raises
from tests.test_inventory import build_community
from tests.test_privacy_controls import _second_property, _signed_in
from upp.agreement import (
    Charge,
    activate,
    attach_document,
    change_charge,
    create_lot_lease,
    give_notice,
    record_move_in,
    record_move_out,
    renew,
    schedule_renewal,
    send_for_signature,
    sign,
)
from upp.governance import file_document
from upp.identity.service import (
    create_account,
    create_person,
    grant_role,
    record_consent,
    sign_in,
)
from upp.service import complete_inspection, plan_punch_list

T0 = datetime(2026, 1, 1, tzinfo=UTC)
LEASE_PDF = b"%PDF-1.7 Kingsbrook lot lease A-001"
LOT_RENT = Charge("lot_rent", "Lot rent", Decimal("625.00"), "Lot rent")


def q(session, sql, **params):
    return session.execute(text(sql), params)


@pytest.fixture
def ke(session):
    c = build_community(session)
    c["avery"] = create_person(session, "Avery", "Stone", registered_at=c["property"])
    c["sam"] = create_person(session, "Sam", "Stone", registered_at=c["property"])
    return c


def _lease(
    session,
    ke,
    ref="KE-A-001",
    lot="lot1",
    start=date(2027, 1, 1),
    end=date(2028, 1, 1),
    lessees=None,
):
    return create_lot_lease(
        session,
        property_id=ke["property"],
        issuing_entity_id=ke["property"],
        reference=ref,
        lot_id=ke[lot],
        lessees=lessees or [ke["avery"], ke["sam"]],
        starts_on=start,
        ends_on=end,
        charges=[LOT_RENT],
    )


def _signable(session, ke, lease):
    doc = file_document(
        session,
        ke["property"],
        title="Lot lease A-001",
        media_type="application/pdf",
        content=LEASE_PDF,
        retention_class="lease_agreement",
        links=[("agreement.agreement", lease)],
    )
    attach_document(session, lease, doc)
    send_for_signature(session, lease)


def _consent(session, party):
    return record_consent(
        session, party, "electronic_records", granted=True, evidence="checkbox at signing"
    )


def _sign_all(session, ke, lease):
    digest = hashlib.sha256(LEASE_PDF).digest()
    for p in (ke["avery"], ke["sam"]):
        sign(session, lease, p, document_sha256=digest, electronic_consent=_consent(session, p))


def test_a_lease_activates_only_when_every_lessee_has_signed(session, ke):
    lease = _lease(session, ke)
    _signable(session, ke, lease)
    digest = hashlib.sha256(LEASE_PDF).digest()
    sign(
        session,
        lease,
        ke["avery"],
        document_sha256=digest,
        electronic_consent=_consent(session, ke["avery"]),
    )
    with db_raises(session, DBAPIError, "not signed by every lessee"):
        activate(session, lease)
    sign(
        session,
        lease,
        ke["sam"],
        document_sha256=digest,
        electronic_consent=_consent(session, ke["sam"]),
    )
    activate(session, lease)
    assert (
        q(session, "SELECT status FROM agreement.agreement WHERE id = :a", a=lease).scalar_one()
        == "active"
    )


def test_a_signature_is_over_the_filed_document_with_consent_to_electronic_records(session, ke):
    lease = _lease(session, ke)
    _signable(session, ke, lease)
    with db_raises(session, DBAPIError, "filed document"):
        sign(
            session,
            lease,
            ke["avery"],
            document_sha256=hashlib.sha256(b"other").digest(),
            electronic_consent=_consent(session, ke["avery"]),
        )
    with db_raises(session, IntegrityError, "signature_electronic_needs_consent"):
        sign(session, lease, ke["avery"], document_sha256=hashlib.sha256(LEASE_PDF).digest())
    with db_raises(session, DBAPIError, "own grant"):
        sign(
            session,
            lease,
            ke["avery"],
            document_sha256=hashlib.sha256(LEASE_PDF).digest(),
            electronic_consent=_consent(session, ke["sam"]),
        )
    sign(
        session,
        lease,
        ke["avery"],
        document_sha256=hashlib.sha256(LEASE_PDF).digest(),
        method="wet_ink",
    )


def test_a_signed_version_cannot_change(session, ke):
    lease = _lease(session, ke)
    _signable(session, ke, lease)
    _sign_all(session, ke, lease)
    with db_raises(session, DBAPIError, "add a new version"):
        q(
            session,
            "UPDATE agreement.term_version SET notice_days = 10 WHERE agreement_id = :a",
            a=lease,
        )
    with db_raises(session, DBAPIError, "append-only"):
        q(session, "UPDATE agreement.signature SET method = 'wet_ink'")


def test_the_lifecycle_refuses_skipped_steps(session, ke):
    lease = _lease(session, ke)
    with db_raises(session, DBAPIError, "cannot move from draft to active"):
        activate(session, lease)
    with db_raises(session, DBAPIError, "never deleted"):
        q(session, "DELETE FROM agreement.agreement WHERE id = :a", a=lease)


def test_a_lot_cannot_be_leased_twice_for_the_same_days(session, ke):
    _lease(session, ke)
    with db_raises(session, IntegrityError, "occupancy_claim_no_double_booking"):
        _lease(session, ke, ref="KE-A-001-B", lessees=[ke["sam"]])


def test_a_rate_change_closes_the_old_line(session, ke):
    lease = _lease(session, ke)
    change_charge(
        session,
        lease,
        "lot_rent",
        Decimal("650.00"),
        from_date=date(2027, 7, 1),
        reason="annual increase",
    )
    rows = q(
        session,
        "SELECT amount, lower(effective) AS f, upper(effective) AS u "
        "FROM agreement.charge_schedule WHERE agreement_id = :a ORDER BY lower(effective)",
        a=lease,
    ).all()
    assert [(r.amount, r.f, r.u) for r in rows] == [
        (Decimal("625.00"), date(2027, 1, 1), date(2027, 7, 1)),
        (Decimal("650.00"), date(2027, 7, 1), None),
    ]


def test_renewal_outreach_follows_the_d02_clock(session, ke):
    lease = _lease(session, ke)
    offer = schedule_renewal(session, lease)
    row = q(
        session,
        "SELECT outreach_due, decision_due FROM agreement.renewal_offer WHERE id = :o",
        o=offer,
    ).one()
    assert row.outreach_due == date(2028, 1, 1) - timedelta(days=90)
    assert row.decision_due == date(2028, 1, 1) - timedelta(days=60)
    v2 = renew(session, lease, new_ends_on=date(2029, 1, 1))
    term = q(
        session,
        "SELECT lower(term), upper(term), kind FROM agreement.term_version WHERE id = :v",
        v=v2,
    ).one()
    assert tuple(term) == (date(2028, 1, 1), date(2029, 1, 1), "renewal")


def test_notice_and_move_out_end_the_lease_and_free_the_lot(session, ke):
    lease = _lease(session, ke)
    _signable(session, ke, lease)
    _sign_all(session, ke, lease)
    activate(session, lease)
    punch, _ = plan_punch_list(session, lease, move_in_on=date(2027, 1, 1), items_total=12)
    complete_inspection(session, punch, items_complete=12)
    record_move_in(session, lease, date(2027, 1, 1))
    guide_due = give_notice(
        session,
        lease,
        move_out_on=date(2027, 9, 1),
        departure_type="voluntary",
        given_by=ke["avery"],
    )
    now = q(session, "SELECT clock_timestamp()").scalar_one()
    assert timedelta(hours=23, minutes=59) < guide_due - now <= timedelta(hours=24)
    record_move_out(session, lease, on=date(2027, 9, 1), departure_type="voluntary")
    status, ended = q(
        session, "SELECT status, ended_on FROM agreement.agreement WHERE id = :a", a=lease
    ).one()
    assert (status, ended) == ("ended", date(2027, 9, 1))
    assert (
        q(
            session,
            "SELECT count(*) FROM agreement.charge_schedule WHERE agreement_id = :a "
            "AND upper(effective) = '2027-09-01'",
            a=lease,
        ).scalar_one()
        == 1
    )
    # The lot is free from move-out day.
    _lease(session, ke, ref="KE-A-001-2", start=date(2027, 9, 1), end=None, lessees=[ke["sam"]])


def _account_and_session(session, party, prop, login):
    grant_role(session, party, "resident", prop, start=T0)
    acct = create_account(session, party, login, "a long pass phrase", n=2**4)
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=acct)
    with as_role(session, "upp_auth"):
        return sign_in(session, login, "a long pass phrase").session_token


def test_a_team_sees_its_agreements_and_a_resident_sees_only_their_own(session, ke):
    lease = _lease(session, ke)
    mp, _ = _second_property(session)
    _, _, team_token = _signed_in(
        session, "Jordan", "Blake", "j@example.com", "team_member", ke["property"]
    )
    other = create_person(session, "Lee", "Park", registered_at=ke["property"])
    grant_role(session, ke["avery"], "resident", ke["property"], start=T0)
    q(
        session,
        "INSERT INTO identity.user_account (party_id, login, password_hash, mfa_required) "
        "VALUES (:p, 'avery@example.com', '$scrypt$16$x$y', false)",
        p=ke["avery"],
    )
    from upp.identity.service import sign_in

    q(
        session,
        "UPDATE identity.user_account SET password_hash = :h WHERE party_id = :p",
        h=__import__("upp.identity.secrets", fromlist=["x"]).hash_password("pw", n=2**4),
        p=ke["avery"],
    )
    with as_role(session, "upp_auth"):
        avery_token = sign_in(session, "avery@example.com", "pw").session_token
    _lease(session, ke, ref="KE-A-002", lot="lot2", lessees=[other])
    with as_role(session, "upp_app", team_token):
        assert q(session, "SELECT count(*) FROM agreement.agreement").scalar_one() == 2
        assert q(session, "SELECT count(*) FROM agreement.charge_schedule").scalar_one() == 2
        with db_raises(session, DBAPIError, "row-level security"):
            q(
                session,
                "INSERT INTO agreement.agreement (type, issuing_entity_id, property_id, "
                "jurisdiction, reference) VALUES ('lot_lease', :p, :p, 'US-MI', 'X')",
                p=mp,
            )
    with as_role(session, "upp_app", avery_token):
        assert [r[0] for r in q(session, "SELECT id FROM agreement.agreement")] == [lease]
        assert q(session, "SELECT count(*) FROM agreement.charge_schedule").scalar_one() == 1
