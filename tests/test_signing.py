"""Lease signing through the doors (migration 0015, decision 0011): the team sends the lease,
each lessee signs the exact document they were shown, and the last signature activates it."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from tests.conftest import as_role, db_raises
from tests.test_inventory import build_community
from tests.test_privacy_controls import _signed_in
from upp.agreement import Charge, create_lot_lease
from upp.agreement.signing import (
    SigningRefused,
    record_welcome_moment,
    send_lease,
    sign_lease,
    signing_packet,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def q(session, sql, **params):
    return session.execute(text(sql), params)


@pytest.fixture
def world(session):
    ke = build_community(session)
    kp = ke["property"]
    member, _, team = _signed_in(
        session, "Jordan", "Blake", "jordan@example.com", "team_member", kp
    )
    avery, _, avery_token = _signed_in(
        session, "Avery", "Stone", "avery@example.com", "resident", kp
    )
    sam, _, sam_token = _signed_in(session, "Sam", "Stone", "sam@example.com", "resident", kp)
    neighbour, _, neighbour_token = _signed_in(
        session, "Riley", "Moss", "riley@example.com", "resident", kp
    )
    lease = create_lot_lease(
        session,
        property_id=kp,
        issuing_entity_id=kp,
        reference="KE-A-001",
        lot_id=ke["lot1"],
        lessees=[avery, sam],
        starts_on=date(2020, 5, 1),
        ends_on=None,
        charges=[
            Charge("lot_rent", "Lot rent", Decimal("625.00"), "Lot rent"),
            Charge("trash", "Trash removal", Decimal("11.00"), "Lot rent"),
        ],
    )
    return dict(
        kp=kp,
        lease=lease,
        team=team,
        avery=avery,
        avery_token=avery_token,
        sam_token=sam_token,
        neighbour_token=neighbour_token,
    )


def _send(session, w):
    with as_role(session, "upp_app", w["team"]):
        return send_lease(session, w["lease"])


def _sign(session, token, lease, name, **kw):
    with as_role(session, "upp_app", token):
        packet = signing_packet(session, lease)
        return sign_lease(
            session,
            lease,
            typed_name=name,
            shown_sha256=kw.pop("sha", packet["sha256"].hex() if packet else ""),
            agreed_to_electronic_records=kw.pop("agree", True),
            device={"ip": "203.0.113.7", "user_agent": "test"},
        )


def test_sending_files_the_terms_and_the_lessees_can_read_exactly_that(session, world):
    doc = _send(session, world)
    status = q(session, "SELECT status FROM agreement.agreement WHERE id = :a", a=world["lease"])
    assert status.scalar_one() == "pending_signature"
    with as_role(session, "upp_app", world["avery_token"]):
        packet = signing_packet(session, world["lease"])
    assert packet["document_id"] == doc
    body = packet["content"].decode()
    assert "Avery Stone and Sam Stone" in body
    assert "$636.00" in body and "Specimen" in body
    # A neighbour cannot read someone else's lease.
    with as_role(session, "upp_app", world["neighbour_token"]):
        assert signing_packet(session, world["lease"]) is None


def test_sending_again_with_the_same_terms_returns_the_same_document(session, world):
    assert _send(session, world) == _send(session, world)


def test_the_lease_activates_on_the_last_signature(session, world):
    _send(session, world)
    first = _sign(session, world["avery_token"], world["lease"], "avery stone")
    assert not first.activated
    second = _sign(session, world["sam_token"], world["lease"], "Sam Stone")
    assert second.activated
    status = q(session, "SELECT status FROM agreement.agreement WHERE id = :a", a=world["lease"])
    assert status.scalar_one() == "active"
    evidence = q(
        session, "SELECT evidence FROM agreement.signature WHERE id = :s", s=first.signature_id
    ).scalar_one()
    assert evidence["typed_name"] == "avery stone"
    assert evidence["device"]["ip"] == "203.0.113.7"


def test_a_signature_is_refused_on_a_changed_document_a_wrong_name_or_no_consent(session, world):
    _send(session, world)
    with pytest.raises(SigningRefused, match="changed"):
        _sign(session, world["avery_token"], world["lease"], "Avery Stone", sha="00" * 32)
    with pytest.raises(SigningRefused, match="Avery Stone"):
        _sign(session, world["avery_token"], world["lease"], "Someone Else")
    with pytest.raises(SigningRefused, match="electronically"):
        _sign(session, world["avery_token"], world["lease"], "Avery Stone", agree=False)
    with pytest.raises(SigningRefused, match="no lease"):
        _sign(session, world["neighbour_token"], world["lease"], "Riley Moss")


def test_a_lessee_signs_once(session, world):
    _send(session, world)
    _sign(session, world["avery_token"], world["lease"], "Avery Stone")
    with pytest.raises(SigningRefused, match="already"):
        _sign(session, world["avery_token"], world["lease"], "Avery Stone")


def test_a_signed_version_cannot_be_resent(session, world):
    _send(session, world)
    _sign(session, world["avery_token"], world["lease"], "Avery Stone")
    with pytest.raises(SigningRefused, match="already signed"):
        _send(session, world)


def test_only_a_party_or_the_team_may_activate(session, world):
    _send(session, world)
    with (
        as_role(session, "upp_app", world["neighbour_token"]),
        db_raises(session, Exception, "not a party"),
    ):
        q(session, "SELECT agreement.activate_when_signed(:a)", a=world["lease"])


def test_the_resident_sees_their_home_and_what_waits_for_them(session, world):
    _send(session, world)
    with as_role(session, "upp_app", world["avery_token"]):
        home = q(session, "SELECT * FROM agreement.my_homes()").mappings().one()
    assert home["home_site"]
    assert home["monthly_total"] == Decimal("636.00")
    assert home["awaiting_my_signature"] is True
    assert home["balance"] == 0


def test_the_team_records_the_lease_execution_call_once(session, world):
    with as_role(session, "upp_app", world["team"]):
        a = record_welcome_moment(session, world["lease"], "lease_execution_call")
        assert record_welcome_moment(session, world["lease"], "lease_execution_call") == a
    with as_role(session, "upp_app", world["avery_token"]):
        seen = q(session, "SELECT count(*) FROM agreement.welcome_moment").scalar_one()
    assert seen == 0  # the team's working record, not the resident's
