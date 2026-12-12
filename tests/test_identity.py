from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import db_raises
from upp.entity import EntityKind, create_entity
from upp.identity import secrets
from upp.identity.service import (
    SignIn,
    close_of_day,
    confirm_totp,
    create_account,
    create_organization,
    create_person,
    end_role,
    enroll_totp,
    grant_role,
    has_consent,
    merge_parties,
    record_consent,
    sign_in,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
FAST = 2**4  # password hashing cost for tests only


@pytest.fixture
def ke(session):
    return create_entity(
        session,
        shortcode="KE",
        legal_name="Kingsbrook Estates MHC - Michigan, LLC",
        kind=EntityKind.SPE,
    ).id


def q(session, sql, **params):
    return session.execute(text(sql), params)


# Parties -------------------------------------------------------------------------------


def test_a_person_needs_a_name_and_an_organization_its_name(session):
    with db_raises(session, IntegrityError):
        q(session, "INSERT INTO identity.party (kind) VALUES ('person')")
    with db_raises(session, IntegrityError):
        q(session, "INSERT INTO identity.party (kind, given_name) VALUES ('organization', 'X')")


def test_merge_points_every_reference_at_the_survivor(session):
    a = create_person(session, "Dana", "Reyes")
    b = create_person(session, "Dana", "Reyes")
    c = create_person(session, "D.", "Reyes")
    merge_parties(session, c, b, reason="Same resident, typo", actor="ops")
    merge_parties(session, b, a, reason="Duplicate from guest stay", actor="ops")
    for p in (a, b, c):
        assert q(session, "SELECT identity.resolve_party(:p)", p=p).scalar_one() == a
    assert (
        q(
            session, "SELECT merged_by FROM identity.party_merge WHERE merged_id = :b", b=b
        ).scalar_one()
        == "ops"
    )


def test_cannot_merge_into_a_party_that_was_itself_merged(session):
    a = create_person(session, "A", "One")
    b = create_person(session, "B", "Two")
    c = create_person(session, "C", "Three")
    merge_parties(session, b, a, reason="dup", actor="ops")
    with db_raises(session, DBAPIError, match="merge into the survivor"):
        merge_parties(session, c, b, reason="dup", actor="ops")


def test_parties_are_never_deleted(session):
    a = create_person(session, "A", "One")
    with db_raises(session, DBAPIError, match="never deleted"):
        q(session, "DELETE FROM identity.party WHERE id = :a", a=a)


# Roles ---------------------------------------------------------------------------------


def test_one_person_holds_several_roles_at_once(session, ke):
    p = create_person(session, "Sam", "Okafor")
    grant_role(session, p, "resident", ke, start=T0)
    grant_role(session, p, "investor", ke, start=T0)
    roles = (
        q(
            session,
            "SELECT role FROM identity.roles_at(:p, :t) ORDER BY role",
            p=p,
            t=T0 + timedelta(days=1),
        )
        .scalars()
        .all()
    )
    assert roles == ["resident", "investor"]


def test_the_same_role_cannot_overlap_itself(session, ke):
    p = create_person(session, "Sam", "Okafor")
    grant_role(session, p, "resident", ke, start=T0, end=T0 + timedelta(days=30))
    with db_raises(session, IntegrityError):
        grant_role(session, p, "resident", ke, start=T0 + timedelta(days=10))


def test_role_ends_at_the_close_of_the_last_day_in_the_property_time_zone():
    end = close_of_day(date(2026, 3, 31), "America/Detroit")
    assert end.isoformat() == "2026-04-01T00:00:00-04:00"


# Consent -------------------------------------------------------------------------------


def test_latest_consent_wins_and_a_channel_less_withdrawal_covers_every_channel(session):
    p = create_person(session, "Lee", "Park")
    assert not has_consent(session, p, "marketing", "email")
    record_consent(session, p, "marketing", granted=True, channel="email", evidence="web form")
    assert has_consent(session, p, "marketing", "email")
    assert not has_consent(session, p, "marketing", "sms")
    record_consent(session, p, "marketing", granted=False, evidence="phone call: stop all")
    assert not has_consent(session, p, "marketing", "email")
    # Every sender asks comms.may_reach; it reads the stop-all row the same way (O3).
    for channel in ("email", "sms", "voice"):
        assert not q(
            session, "SELECT comms.may_reach(:p, 'marketing', :c)", p=p, c=channel
        ).scalar()
    assert q(session, "SELECT comms.may_reach(:p, 'account', 'email')", p=p).scalar()
    record_consent(session, p, "marketing", granted=True, channel="sms", evidence="texted START")
    assert q(session, "SELECT comms.may_reach(:p, 'marketing', 'sms')", p=p).scalar()
    assert not q(session, "SELECT comms.may_reach(:p, 'marketing', 'email')", p=p).scalar()


def test_consent_is_append_only(session):
    p = create_person(session, "Lee", "Park")
    c = record_consent(session, p, "marketing", granted=True, evidence="web form")
    with db_raises(session, DBAPIError, match="append-only"):
        q(session, "UPDATE identity.consent SET granted = false WHERE id = :c", c=c)
    with db_raises(session, DBAPIError, match="append-only"):
        q(session, "DELETE FROM identity.consent WHERE id = :c", c=c)


# Dossier -------------------------------------------------------------------------------


def _entry(session, party, category, purpose=None, consent=None):
    q(
        session,
        "INSERT INTO identity.dossier_entry (party_id, audience, category, body, purpose, "
        "consent_id, source, retention_class) VALUES (:p, 'resident', :c, 'Prefers mornings', "
        ":u, :k, 'front desk', 'resident-standard')",
        p=party,
        c=category,
        u=purpose,
        k=consent,
    )


def test_operational_entries_save(session):
    _entry(session, create_person(session, "A", "One"), "operational")


def test_an_inappropriate_entry_cannot_be_saved(session):
    with db_raises(session, IntegrityError, match="dossier_never_inappropriate"):
        _entry(session, create_person(session, "A", "One"), "inappropriate")


def test_a_discretionary_entry_needs_a_purpose_and_a_consent(session):
    p = create_person(session, "A", "One")
    with db_raises(session, IntegrityError, match="needs_purpose_and_consent"):
        _entry(session, p, "discretionary", purpose="Anniversary gesture")
    c = record_consent(session, p, "gestures", granted=True, evidence="told the manager")
    _entry(session, p, "discretionary", purpose="Anniversary gesture", consent=c)


def test_the_consent_must_be_a_grant_by_the_same_person(session):
    p = create_person(session, "A", "One")
    other = create_person(session, "B", "Two")
    theirs = record_consent(session, other, "gestures", granted=True, evidence="x")
    with db_raises(session, DBAPIError, match="not a grant by this party"):
        _entry(session, p, "discretionary", purpose="x", consent=theirs)
    withdrawn = record_consent(session, p, "gestures", granted=False, evidence="y")
    with db_raises(session, DBAPIError, match="not a grant by this party"):
        _entry(session, p, "discretionary", purpose="x", consent=withdrawn)


# Sign-in --------------------------------------------------------------------------------


def test_rfc_6238_reference_values():
    secret = b"12345678901234567890"
    assert secrets.totp(secret, 59 // 30, digits=8) == "94287082"
    assert secrets.totp(secret, 1111111109 // 30, digits=8) == "07081804"
    assert secrets.totp(secret, 2000000000 // 30, digits=8) == "69279037"


def test_passwords_are_stored_hashed_and_verify():
    h = secrets.hash_password("correct horse", n=FAST)
    assert h.startswith("$pbkdf2-sha256$") and "correct horse" not in h
    assert secrets.verify_password("correct horse", h)
    assert not secrets.verify_password("wrong", h)


def test_database_refuses_a_plaintext_password(session):
    p = create_person(session, "A", "One")
    with db_raises(session, IntegrityError, match="password_is_hashed"):
        q(
            session,
            "INSERT INTO identity.user_account (party_id, login, password_hash) "
            "VALUES (:p, 'a@x.com', 'hunter2')",
            p=p,
        )


def test_organizations_have_no_sign_in(session):
    org = create_organization(session, "Acme Plumbing")
    with db_raises(session, DBAPIError, match="belongs to a person"):
        create_account(session, org, "acme@x.com", "a long pass phrase", n=FAST)


def test_one_account_per_person_and_logins_are_unique(session):
    a = create_person(session, "A", "One")
    b = create_person(session, "B", "Two")
    create_account(session, a, "Sam@Example.com ", "a long pass phrase", n=FAST)
    assert (
        q(session, "SELECT login FROM identity.user_account WHERE party_id = :a", a=a).scalar_one()
        == "sam@example.com"
    )
    with db_raises(session, IntegrityError):
        create_account(session, b, "sam@example.com", "a long pass phrase", n=FAST)


@pytest.fixture
def member(session, ke):
    p = create_person(session, "Jordan", "Blake")
    role = grant_role(session, p, "team_member", ke, start=T0)
    acct = create_account(session, p, "jordan@example.com", "a s3cret pass phrase", n=FAST)
    return p, role, acct


def test_full_sign_in_with_two_factor(session, member):
    _, _, acct = member
    now = T0 + timedelta(days=5)
    assert sign_in(session, "jordan@example.com", "a s3cret pass phrase", now=now).outcome == (
        SignIn.NEEDS_ENROLMENT
    )
    auth, secret = enroll_totp(session, acct)
    assert confirm_totp(
        session, auth, secrets.totp(secret, secrets.totp_step(now.timestamp())), at=now.timestamp()
    )
    later = now + timedelta(minutes=5)
    assert sign_in(session, "jordan@example.com", "a s3cret pass phrase", now=later).outcome == (
        SignIn.NEEDS_CODE
    )
    code = secrets.totp(secret, secrets.totp_step(later.timestamp()))
    assert sign_in(
        session, "jordan@example.com", "a s3cret pass phrase", code, now=later
    ).outcome == (SignIn.OK)
    # The same code is never accepted twice.
    assert sign_in(
        session, "jordan@example.com", "a s3cret pass phrase", code, now=later
    ).outcome == (SignIn.DENIED)


def test_wrong_password_and_unknown_login_look_the_same(session, member):
    now = T0 + timedelta(days=5)
    assert sign_in(session, "jordan@example.com", "nope", now=now).outcome == SignIn.DENIED
    assert sign_in(session, "nobody@example.com", "nope", now=now).outcome == SignIn.DENIED


def test_access_ends_when_the_last_role_ends(session, member):
    _, role, acct = member
    last_day_close = close_of_day(date(2026, 3, 31), "America/Detroit")
    end_role(session, role, at=last_day_close)
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=acct)
    just_before = last_day_close - timedelta(seconds=1)
    assert sign_in(
        session, "jordan@example.com", "a s3cret pass phrase", now=just_before
    ).outcome == (SignIn.OK)
    assert sign_in(
        session, "jordan@example.com", "a s3cret pass phrase", now=last_day_close
    ).outcome == (SignIn.DENIED)


def test_a_merged_person_cannot_sign_in_with_the_old_account(session, member, ke):
    p, _, acct = member
    survivor = create_person(session, "Jordan", "Blake")
    grant_role(session, survivor, "team_member", ke, start=T0)
    merge_parties(session, p, survivor, reason="duplicate", actor="ops")
    assert not q(
        session, "SELECT identity.may_sign_in(:a, :t)", a=acct, t=T0 + timedelta(days=1)
    ).scalar_one()
