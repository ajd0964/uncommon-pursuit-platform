"""Two-factor sign-in on every door: enrolment, recovery codes, a person's own sign-in
history, and a team reset for a lost device (decision 0063).

1. identity.recovery_code: single-use codes, kept only as PBKDF2 hashes, readable and
   writable only by the sign-in role.
2. identity.auth_event gains the kinds 'enrolled', 'recovery_code_used',
   'recovery_codes_issued' and 'second_factor_reset'.
3. identity.my_sign_ins(): the signed-in person's own recent sign-in events.
4. identity.reset_second_factor(): a team member retires the authenticators and recovery
   codes of a person in their scope, so the person sets up again at the next sign-in. Logged.
5. identity.end_my_other_sessions(): a person ends every session but the one in use.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-09
"""

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE identity.recovery_code (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        user_account_id  uuid NOT NULL REFERENCES identity.user_account (id),
        code_hash        text NOT NULL CHECK (code_hash LIKE '$pbkdf2-sha256$%'),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        used_at          timestamptz,
        retired_at       timestamptz
    );
    CREATE INDEX recovery_code_account ON identity.recovery_code (user_account_id)
        WHERE used_at IS NULL AND retired_at IS NULL;
    COMMENT ON TABLE identity.recovery_code IS
        'Single-use codes that stand in for the second factor when a device is lost '
        '(decision 0063). Only a PBKDF2 hash of each code is kept.';
    CREATE TRIGGER recovery_code_refuse_delete
        BEFORE DELETE ON identity.recovery_code
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set retired_at instead.');

    ALTER TABLE identity.recovery_code ENABLE ROW LEVEL SECURITY;
    REVOKE ALL ON identity.recovery_code FROM upp_app;
    GRANT SELECT, INSERT, UPDATE (used_at, retired_at) ON identity.recovery_code TO upp_auth;
    CREATE POLICY recovery_code_auth ON identity.recovery_code TO upp_auth
        USING (true) WITH CHECK (true);

    ALTER TABLE identity.auth_event DROP CONSTRAINT auth_event_kind_check;
    ALTER TABLE identity.auth_event ADD CONSTRAINT auth_event_kind_check CHECK (kind IN (
        'signed_in', 'denied_password', 'denied_code', 'denied_role', 'denied_locked',
        'locked', 'lock_released', 'needs_code', 'needs_enrolment', 'signed_out',
        'session_capped', 'password_rehashed', 'password_changed', 'api_denied',
        'enrolled', 'recovery_code_used', 'recovery_codes_issued', 'second_factor_reset'));

    -- The signed-in person's own recent sign-in events (the Security screen).
    CREATE FUNCTION identity.my_sign_ins(p_limit integer DEFAULT 20)
    RETURNS TABLE (at timestamptz, kind text, source_ip inet, user_agent text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT e.at, e.kind, e.source_ip, e.user_agent
          FROM identity.auth_event e
          JOIN identity.user_account ua ON ua.id = e.user_account_id
         WHERE ua.party_id = governance.actor_party()
           AND e.kind NOT IN ('needs_code', 'password_rehashed')
         ORDER BY e.at DESC
         LIMIT least(p_limit, 100)
    $$;
    REVOKE ALL ON FUNCTION identity.my_sign_ins(integer) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.my_sign_ins(integer) TO upp_app;

    -- The second factor the signed-in person has, and how many recovery codes remain.
    CREATE FUNCTION identity.my_second_factor()
    RETURNS TABLE (has_authenticator boolean, confirmed_at timestamptz, codes_left integer,
                   mfa_required boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM identity.authenticator a
                        WHERE a.user_account_id = ua.id AND a.confirmed_at IS NOT NULL
                          AND a.retired_at IS NULL),
               (SELECT max(a.confirmed_at) FROM identity.authenticator a
                 WHERE a.user_account_id = ua.id AND a.retired_at IS NULL),
               (SELECT count(*)::integer FROM identity.recovery_code c
                 WHERE c.user_account_id = ua.id AND c.used_at IS NULL
                   AND c.retired_at IS NULL),
               ua.mfa_required
          FROM identity.user_account ua
         WHERE ua.party_id = governance.actor_party()
    $$;
    REVOKE ALL ON FUNCTION identity.my_second_factor() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.my_second_factor() TO upp_app;

    -- A person ends every session of theirs except the one in use.
    CREATE FUNCTION identity.end_my_other_sessions() RETURNS integer
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_count integer;
        v_account uuid;
    BEGIN
        SELECT id INTO v_account FROM identity.user_account
         WHERE party_id = governance.actor_party();
        IF v_account IS NULL THEN
            RAISE EXCEPTION 'sign in first' USING ERRCODE = 'insufficient_privilege';
        END IF;
        UPDATE identity.app_session SET revoked_at = clock_timestamp()
         WHERE user_account_id = v_account AND revoked_at IS NULL
           AND token_hash <> sha256(convert_to(current_setting('upp.session', true), 'UTF8'));
        GET DIAGNOSTICS v_count = ROW_COUNT;
        IF v_count > 0 THEN
            PERFORM identity.log_auth_event('session_capped', v_account, NULL,
                                            clock_timestamp(), NULL, NULL,
                                            v_count || ' ended by the person');
        END IF;
        RETURN v_count;
    END $$;
    REVOKE ALL ON FUNCTION identity.end_my_other_sessions() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.end_my_other_sessions() TO upp_app;

    -- A team member resets the second factor of a person in their scope (a lost phone).
    -- The person's sessions end and the next sign-in asks them to set up again.
    CREATE FUNCTION identity.reset_second_factor(p_account uuid) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_party uuid;
        v_actor uuid := governance.actor_party();
    BEGIN
        SELECT party_id INTO v_party FROM identity.user_account WHERE id = p_account;
        IF v_party IS NULL
           OR NOT identity.party_in_scope(v_party, governance.team_entities()) THEN
            RAISE EXCEPTION 'that account is not in your scope'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF v_party = v_actor THEN
            RAISE EXCEPTION 'another team member resets your own second step'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        UPDATE identity.authenticator SET retired_at = clock_timestamp()
         WHERE user_account_id = p_account AND retired_at IS NULL;
        UPDATE identity.recovery_code SET retired_at = clock_timestamp()
         WHERE user_account_id = p_account AND retired_at IS NULL AND used_at IS NULL;
        UPDATE identity.app_session SET revoked_at = clock_timestamp()
         WHERE user_account_id = p_account AND revoked_at IS NULL;
        PERFORM identity.log_auth_event('second_factor_reset', p_account, NULL,
                                        clock_timestamp(), NULL, NULL,
                                        'by ' || v_actor::text);
    END $$;
    REVOKE ALL ON FUNCTION identity.reset_second_factor(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.reset_second_factor(uuid) TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
