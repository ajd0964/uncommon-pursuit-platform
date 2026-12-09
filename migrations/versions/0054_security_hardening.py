"""Security hardening, part 1: FIPS-approved password hashes, account lockout, the sign-in
audit trail, session idle limits and a cap on concurrent sessions (decision 0059).

1. Password hashes. identity.user_account.password_hash accepts PBKDF2-HMAC-SHA256
   ($pbkdf2-sha256$...) beside the scrypt hashes written before this migration; scrypt hashes
   are re-hashed at the next successful sign-in.
2. Lockout (NIST SP 800-53 AC-7). failed_attempts, last_failed_at and locked_until on the
   account. identity.release_lockout() lets a team member release an account in their scope.
3. Sign-in audit trail (AU-2, AU-3, AU-12). identity.auth_event, append-only, written only
   through identity.log_auth_event(); neither door role can read or change it.
4. Session idle limit (AC-12; NIST SP 800-171 3.1.11). app_session.last_seen_at and
   idle_limit; governance.actor_party() refuses a session idle longer than its limit, and
   identity.touch_session() records activity.
5. Concurrent sessions (AC-10). The sign-in role may end a session (revoked_at only), so a
   new sign-in can end the oldest beyond the cap.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-09
"""

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- 1. Password hashes -------------------------------------------------------------------

    ALTER TABLE identity.user_account DROP CONSTRAINT user_account_password_is_hashed;
    ALTER TABLE identity.user_account ADD CONSTRAINT user_account_password_is_hashed
        CHECK (password_hash IS NULL
               OR password_hash LIKE '$pbkdf2-sha256$%'
               OR password_hash LIKE '$scrypt$%');

    -- 2. Lockout ---------------------------------------------------------------------------

    ALTER TABLE identity.user_account
        ADD COLUMN failed_attempts integer NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
        ADD COLUMN last_failed_at  timestamptz,
        ADD COLUMN locked_until    timestamptz;
    COMMENT ON COLUMN identity.user_account.locked_until IS
        'Sign-in is refused until this moment after repeated failures (decision 0059). '
        'Released early only through identity.release_lockout().';

    GRANT SELECT (locked_until) ON identity.user_account TO upp_app;

    -- 3. Sign-in audit trail -----------------------------------------------------------------

    CREATE TABLE identity.auth_event (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        at               timestamptz NOT NULL DEFAULT clock_timestamp(),
        kind             text NOT NULL CHECK (kind IN (
                             'signed_in', 'denied_password', 'denied_code', 'denied_role',
                             'denied_locked', 'locked', 'lock_released', 'needs_code',
                             'needs_enrolment', 'signed_out', 'session_capped',
                             'password_rehashed', 'password_changed', 'api_denied')),
        user_account_id  uuid REFERENCES identity.user_account (id),
        -- For a login that names no account: its SHA-256 digest, so password spraying can be
        -- counted without keeping what was typed.
        login_digest     bytea CHECK (login_digest IS NULL OR length(login_digest) = 32),
        source_ip        inet,
        user_agent       text CHECK (user_agent IS NULL OR length(user_agent) <= 200),
        detail           text CHECK (detail IS NULL OR length(detail) <= 200),
        CHECK (user_account_id IS NOT NULL OR login_digest IS NOT NULL)
    );
    CREATE INDEX auth_event_account ON identity.auth_event (user_account_id, at);
    CREATE INDEX auth_event_at ON identity.auth_event (at);
    COMMENT ON TABLE identity.auth_event IS
        'Every sign-in, refusal, lockout and sign-out (decision 0059). Append-only; holds no '
        'password, code or token. Written only through identity.log_auth_event().';

    CREATE TRIGGER auth_event_append_only
        BEFORE UPDATE OR DELETE ON identity.auth_event
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    ALTER TABLE identity.auth_event ENABLE ROW LEVEL SECURITY;
    REVOKE ALL ON identity.auth_event FROM upp_app, upp_auth;

    CREATE FUNCTION identity.log_auth_event(
        p_kind text, p_account uuid, p_login text, p_at timestamptz,
        p_ip text DEFAULT NULL, p_agent text DEFAULT NULL, p_detail text DEFAULT NULL
    ) RETURNS void
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        INSERT INTO identity.auth_event
            (kind, at, user_account_id, login_digest, source_ip, user_agent, detail)
        VALUES (
            p_kind,
            coalesce(p_at, clock_timestamp()),
            p_account,
            CASE WHEN p_account IS NULL
                 THEN sha256(convert_to(lower(btrim(coalesce(p_login, ''))), 'UTF8')) END,
            CASE WHEN p_ip ~ '^[0-9a-fA-F:.]+$' THEN p_ip::inet END,
            left(p_agent, 200),
            left(p_detail, 200)
        )
    $$;
    REVOKE ALL ON FUNCTION identity.log_auth_event(text, uuid, text, timestamptz, text, text, text)
        FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION
        identity.log_auth_event(text, uuid, text, timestamptz, text, text, text)
        TO upp_auth, upp_app;

    -- 4. Session idle limit --------------------------------------------------------------------

    ALTER TABLE identity.app_session
        ADD COLUMN last_seen_at timestamptz,
        ADD COLUMN idle_limit   interval CHECK (idle_limit IS NULL OR idle_limit > interval '0');
    UPDATE identity.app_session SET last_seen_at = created_at;
    ALTER TABLE identity.app_session
        ALTER COLUMN last_seen_at SET NOT NULL,
        ALTER COLUMN last_seen_at SET DEFAULT clock_timestamp();
    COMMENT ON COLUMN identity.app_session.idle_limit IS
        'A session unused for longer than this no longer signs anyone in (decision 0059). '
        'NULL means no idle limit (sessions opened before the limit existed, API tokens).';

    CREATE OR REPLACE FUNCTION governance.actor_party() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT ua.party_id
          FROM identity.app_session s
          JOIN identity.user_account ua ON ua.id = s.user_account_id
          JOIN identity.party p ON p.id = ua.party_id
         WHERE s.token_hash = sha256(convert_to(
                   nullif(current_setting('upp.session', true), ''), 'UTF8'))
           AND s.revoked_at IS NULL
           AND s.expires_at > now()
           AND (s.idle_limit IS NULL OR s.last_seen_at + s.idle_limit > now())
           AND ua.disabled_at IS NULL
           AND p.merged_into IS NULL
           AND EXISTS (SELECT 1 FROM identity.party_role r
                        WHERE r.party_id = ua.party_id AND r.valid @> now())
    $$;

    -- Records that the current session was used. Writes at most once a minute per session,
    -- so a busy page does not turn every read into a write.
    CREATE FUNCTION identity.touch_session() RETURNS void
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        UPDATE identity.app_session SET last_seen_at = now()
         WHERE token_hash = sha256(convert_to(
                   nullif(current_setting('upp.session', true), ''), 'UTF8'))
           AND revoked_at IS NULL
           AND last_seen_at < now() - interval '1 minute'
    $$;
    REVOKE ALL ON FUNCTION identity.touch_session() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.touch_session() TO upp_app;

    -- Whether an account belongs to a team member (sets the shorter idle limit at sign-in).
    CREATE FUNCTION identity.account_is_team(p_account uuid, p_at timestamptz)
    RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM identity.user_account ua
                         JOIN identity.party_role r ON r.party_id = ua.party_id
                        WHERE ua.id = p_account AND r.role = 'team_member'
                          AND r.valid @> p_at)
    $$;
    REVOKE ALL ON FUNCTION identity.account_is_team(uuid, timestamptz) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.account_is_team(uuid, timestamptz) TO upp_auth;

    -- 5. Concurrent sessions --------------------------------------------------------------------

    GRANT UPDATE (revoked_at) ON identity.app_session TO upp_auth;
    GRANT UPDATE (password_hash, failed_attempts, last_failed_at, locked_until)
        ON identity.user_account TO upp_auth;

    -- A team member releases a locked account of a person in their scope; logged.
    CREATE FUNCTION identity.release_lockout(p_account uuid) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_party uuid;
    BEGIN
        SELECT party_id INTO v_party FROM identity.user_account WHERE id = p_account;
        IF v_party IS NULL
           OR NOT identity.party_in_scope(v_party, governance.team_entities()) THEN
            RAISE EXCEPTION 'that account is not in your scope'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        UPDATE identity.user_account
           SET locked_until = NULL, failed_attempts = 0, last_failed_at = NULL
         WHERE id = p_account AND locked_until IS NOT NULL;
        IF NOT FOUND THEN
            RETURN false;
        END IF;
        PERFORM identity.log_auth_event('lock_released', p_account, NULL, clock_timestamp(),
                                        NULL, NULL, 'by ' || governance.actor_party()::text);
        RETURN true;
    END $$;
    REVOKE ALL ON FUNCTION identity.release_lockout(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.release_lockout(uuid) TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
