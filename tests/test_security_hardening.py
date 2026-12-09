"""Security hardening, part 1 (decision 0059): FIPS-approved password hashes, the password
policy, lockout, the sign-in audit trail, session idle limits, the session cap, and the
fail-closed FIPS and database-TLS checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.conftest import as_role, db_raises
from upp import config
from upp.config import FipsRequired, SecretMissing
from upp.entity import EntityKind, create_entity
from upp.identity import secrets
from upp.identity.service import (
    LOCK_AFTER,
    LOCK_FOR,
    MAX_SESSIONS,
    PasswordRefused,
    SignIn,
    create_account,
    create_person,
    grant_role,
    release_lockout,
    sign_in,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
FAST = 2**4
PASSWORD = "a long pass phrase for tests"


def q(session, sql, **params):
    return session.execute(text(sql), params)


@pytest.fixture
def ke(session):
    return create_entity(
        session, shortcode="KE", legal_name="Kingsbrook Estates", kind=EntityKind.SPE
    ).id


def _account(session, ke, login, role="team_member", *, n=FAST):
    p = create_person(session, "Jordan", "Blake", registered_at=ke)
    grant_role(session, p, role, ke, start=T0)
    acct = create_account(session, p, login, PASSWORD, n=n)
    q(session, "UPDATE identity.user_account SET mfa_required = false WHERE id = :a", a=acct)
    return p, acct


def _events(session, acct):
    return [
        r.kind
        for r in q(
            session,
            "SELECT kind FROM identity.auth_event WHERE user_account_id = :a ORDER BY at, id",
            a=acct,
        )
    ]


# Password hashing ---------------------------------------------------------------------------


def test_new_hashes_are_pbkdf2_sha256_and_old_scrypt_hashes_still_verify():
    stored = secrets.hash_password(PASSWORD, n=FAST)
    assert stored.startswith("$pbkdf2-sha256$16$")
    assert secrets.verify_password(PASSWORD, stored)
    assert not secrets.verify_password(PASSWORD + "x", stored)
    assert secrets.needs_rehash(stored)  # below the production work factor
    assert not secrets.needs_rehash(secrets.hash_password(PASSWORD))

    import base64
    import hashlib

    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=16, r=8, p=1, dklen=32)
    legacy = f"$scrypt$16${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
    assert secrets.verify_password(PASSWORD, legacy)
    assert secrets.needs_rehash(legacy)
    assert not secrets.verify_password(PASSWORD, "$md5$1$AAAA$AAAA")


def test_a_successful_sign_in_rehashes_a_legacy_scrypt_hash(session, ke):
    _, acct = _account(session, ke, "legacy@example.com")
    import base64
    import hashlib

    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=16, r=8, p=1, dklen=32)
    legacy = f"$scrypt$16${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
    q(
        session,
        "UPDATE identity.user_account SET password_hash = :h WHERE id = :a",
        h=legacy,
        a=acct,
    )
    with as_role(session, "upp_auth"):
        assert sign_in(session, "legacy@example.com", PASSWORD).outcome is SignIn.OK
    stored = q(
        session, "SELECT password_hash FROM identity.user_account WHERE id = :a", a=acct
    ).scalar_one()
    assert stored.startswith(f"$pbkdf2-sha256${secrets.PBKDF2_ITERATIONS}$")
    assert "password_rehashed" in _events(session, acct)


def test_the_database_refuses_an_unhashed_password(session, ke):
    _, acct = _account(session, ke, "plain@example.com")
    with db_raises(session, DBAPIError, match="password_is_hashed"):
        q(
            session,
            "UPDATE identity.user_account SET password_hash = 'hunter2' WHERE id = :a",
            a=acct,
        )


# Password policy ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "password",
    [
        "short one",  # under 15
        "passwordpassword",  # on the blocklist
        "Password Password",  # blocklist, case and spaces ignored
        "aaaaaaaaaaaaaaaaaaaa",  # a repeated character
        "abcabcabcabcabcabc",  # a repeated pattern
        "123456789012345",  # a counting run
        "jordan.blake.home",  # the sign-in name
        "The Uncommon Pursuit",  # the service name
    ],
)
def test_policy_refuses_short_common_and_contextual_passwords(password):
    assert secrets.password_problems(password, login="jordan.blake.home@example.com")


def test_policy_accepts_a_long_passphrase_with_no_composition_rules():
    assert secrets.password_problems("the porch light is on at six", login="a@b.com") == []
    assert secrets.password_problems("x" * 14 + "y", login="a@b.com") == []


def test_create_account_enforces_the_policy(session, ke):
    p = create_person(session, "Sam", "Reyes", registered_at=ke)
    with pytest.raises(PasswordRefused, match="at least 15"):
        create_account(session, p, "sam@example.com", "too short", n=FAST)


# Lockout ------------------------------------------------------------------------------------


def test_three_failures_lock_the_account_even_against_the_right_password(session, ke):
    _, acct = _account(session, ke, "lock@example.com")
    now = datetime.now(UTC)
    with as_role(session, "upp_auth"):
        for i in range(LOCK_AFTER):
            r = sign_in(session, "lock@example.com", "wrong guess", now=now + timedelta(seconds=i))
            assert r.outcome is SignIn.DENIED
        # Locked: the right password is refused, and the answer looks the same.
        r = sign_in(session, "lock@example.com", PASSWORD, now=now + timedelta(minutes=1))
        assert r.outcome is SignIn.DENIED
        # After the lock runs out, the right password works and the count resets.
        later = now + LOCK_FOR + timedelta(minutes=1)
        assert sign_in(session, "lock@example.com", PASSWORD, now=later).outcome is SignIn.OK
    kinds = _events(session, acct)
    assert kinds.count("denied_password") == LOCK_AFTER
    assert kinds[LOCK_AFTER] == "locked"
    assert "denied_locked" in kinds and kinds[-1] == "signed_in"
    row = q(
        session,
        "SELECT failed_attempts, locked_until FROM identity.user_account WHERE id = :a",
        a=acct,
    ).one()
    assert row.failed_attempts == 0 and row.locked_until is None


def test_failures_spread_beyond_the_window_do_not_lock(session, ke):
    _, acct = _account(session, ke, "slow@example.com")
    now = datetime.now(UTC)
    with as_role(session, "upp_auth"):
        for i in range(LOCK_AFTER + 1):
            sign_in(session, "slow@example.com", "wrong guess", now=now + timedelta(minutes=20 * i))
        later = now + timedelta(minutes=20 * (LOCK_AFTER + 1))
        assert sign_in(session, "slow@example.com", PASSWORD, now=later).outcome is SignIn.OK
    assert "locked" not in _events(session, acct)


def test_a_team_member_in_scope_releases_a_lock_and_it_is_logged(session, ke):
    _, locked = _account(session, ke, "resident@example.com", role="resident")
    q(
        session,
        "UPDATE identity.user_account SET locked_until = now() + interval '1 hour' WHERE id = :a",
        a=locked,
    )
    _, _ = _account(session, ke, "gm@example.com")
    with as_role(session, "upp_auth"):
        token = sign_in(session, "gm@example.com", PASSWORD).session_token
    with as_role(session, "upp_app", token):
        assert release_lockout(session, locked) is True
        assert release_lockout(session, locked) is False  # nothing left to release
    assert "lock_released" in _events(session, locked)

    other = create_entity(session, shortcode="MP", legal_name="Maple", kind=EntityKind.SPE).id
    _, far = _account(session, other, "far@example.com", role="resident")
    with as_role(session, "upp_app", token), db_raises(session, DBAPIError, match="scope"):
        release_lockout(session, far)


# The audit trail ---------------------------------------------------------------------------


def test_unknown_logins_are_logged_by_digest_not_by_what_was_typed(session, ke):
    with as_role(session, "upp_auth"):
        assert sign_in(session, "Nobody@Example.com ", "anything at all").outcome is SignIn.DENIED
    row = q(
        session,
        "SELECT kind, user_account_id, login_digest = sha256('nobody@example.com'::bytea) AS ok "
        "FROM identity.auth_event ORDER BY at DESC LIMIT 1",
    ).one()
    assert row.kind == "denied_password" and row.user_account_id is None and row.ok


def test_the_audit_trail_is_append_only_and_hidden_from_the_doors(session, ke):
    _, acct = _account(session, ke, "trail@example.com")
    with as_role(session, "upp_auth"):
        token = sign_in(session, "trail@example.com", PASSWORD).session_token
    with db_raises(session, DBAPIError, match="append-only"):
        q(
            session,
            "UPDATE identity.auth_event SET kind = 'signed_out' WHERE user_account_id = :a",
            a=acct,
        )
    with db_raises(session, DBAPIError, match="append-only"):
        q(session, "DELETE FROM identity.auth_event WHERE user_account_id = :a", a=acct)
    for role, tok in (("upp_app", token), ("upp_auth", None)):
        with as_role(session, role, tok), db_raises(session, ProgrammingError, match="permission"):
            q(session, "SELECT * FROM identity.auth_event")


# Sessions -----------------------------------------------------------------------------------


def _actor(session, token):
    with as_role(session, "upp_app", token):
        return q(session, "SELECT governance.actor_party()").scalar()


def test_team_sessions_end_after_fifteen_idle_minutes(session, ke):
    party, acct = _account(session, ke, "idle@example.com")
    with as_role(session, "upp_auth"):
        token = sign_in(session, "idle@example.com", PASSWORD).session_token
    limit = q(
        session, "SELECT idle_limit FROM identity.app_session WHERE user_account_id = :a", a=acct
    ).scalar_one()
    assert limit == timedelta(minutes=15)
    assert _actor(session, token) == party
    q(
        session,
        "UPDATE identity.app_session SET last_seen_at = now() - interval '10 minutes' "
        "WHERE user_account_id = :a",
        a=acct,
    )
    assert _actor(session, token) == party
    q(
        session,
        "UPDATE identity.app_session SET last_seen_at = now() - interval '16 minutes' "
        "WHERE user_account_id = :a",
        a=acct,
    )
    assert _actor(session, token) is None


def test_resident_sessions_have_a_thirty_minute_idle_limit(session, ke):
    _, acct = _account(session, ke, "home@example.com", role="resident")
    with as_role(session, "upp_auth"):
        sign_in(session, "home@example.com", PASSWORD)
    limit = q(
        session, "SELECT idle_limit FROM identity.app_session WHERE user_account_id = :a", a=acct
    ).scalar_one()
    assert limit == timedelta(minutes=30)


def test_touching_a_session_keeps_it_alive(session, ke):
    party, acct = _account(session, ke, "touch@example.com")
    with as_role(session, "upp_auth"):
        token = sign_in(session, "touch@example.com", PASSWORD).session_token
    q(
        session,
        "UPDATE identity.app_session SET last_seen_at = now() - interval '5 minutes' "
        "WHERE user_account_id = :a",
        a=acct,
    )
    with as_role(session, "upp_app", token):
        q(session, "SELECT identity.touch_session()")
    seen = q(
        session,
        "SELECT now() - last_seen_at FROM identity.app_session WHERE user_account_id = :a",
        a=acct,
    ).scalar_one()
    assert seen < timedelta(seconds=1)


def test_a_new_sign_in_ends_the_oldest_session_beyond_the_cap(session, ke):
    party, acct = _account(session, ke, "cap@example.com")
    now = datetime.now(UTC)
    tokens = []
    with as_role(session, "upp_auth"):
        for i in range(MAX_SESSIONS + 1):
            r = sign_in(session, "cap@example.com", PASSWORD, now=now + timedelta(seconds=i))
            tokens.append(r.session_token)
    assert _actor(session, tokens[0]) is None
    assert all(_actor(session, t) == party for t in tokens[1:])
    assert "session_capped" in _events(session, acct)


# Fail-closed start-up checks ------------------------------------------------------------------


def test_production_refuses_to_start_without_fips_mode(monkeypatch):
    monkeypatch.setenv("UPP_ENV", "production")
    monkeypatch.delenv("UPP_FIPS", raising=False)
    monkeypatch.setattr(config, "fips_enabled", lambda: False)
    with pytest.raises(FipsRequired):
        config.check_fips()
    monkeypatch.setattr(config, "fips_enabled", lambda: True)
    config.check_fips()
    monkeypatch.setattr(config, "fips_enabled", lambda: False)
    monkeypatch.setenv("UPP_FIPS", "off")  # an explicit, non-federal deployment
    config.check_fips()
    monkeypatch.setenv("UPP_ENV", "test")
    monkeypatch.setenv("UPP_FIPS", "on")
    with pytest.raises(FipsRequired):
        config.check_fips()


def test_production_database_connections_must_verify_tls(monkeypatch):
    monkeypatch.setenv("UPP_ENV", "production")
    with pytest.raises(SecretMissing, match="verify-full"):
        config.check_database_tls("postgresql+psycopg://u:p@db.internal:5432/upp")
    with pytest.raises(SecretMissing, match="verify-full"):
        config.check_database_tls("postgresql+psycopg://u:p@db.internal/upp?sslmode=require")
    config.check_database_tls("postgresql+psycopg://u:p@db.internal/upp?sslmode=verify-full")
    config.check_database_tls("postgresql+psycopg://u:p@/upp?host=/var/run/postgresql")
    monkeypatch.setenv("UPP_ENV", "test")
    config.check_database_tls("postgresql+psycopg://u:p@localhost/upp")
