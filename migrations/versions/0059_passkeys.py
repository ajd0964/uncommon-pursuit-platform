"""Passkeys (WebAuthn) as a sign-in on every door (decision 0064).

1. identity.passkey: a person's registered passkeys (credential id, public key, signature
   counter), readable and writable only by the sign-in role. Retired, never deleted.
2. identity.webauthn_challenge: single-use challenges, five minutes long, so a signed
   response cannot be replayed.
3. identity.my_passkeys() and identity.retire_my_passkey() for the Security screen.
4. auth_event kinds 'passkey_added', 'passkey_removed', 'denied_passkey'.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-09
"""

from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE identity.passkey (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        user_account_id  uuid NOT NULL REFERENCES identity.user_account (id),
        credential_id    bytea NOT NULL UNIQUE CHECK (length(credential_id) BETWEEN 16 AND 1023),
        public_key       bytea NOT NULL,
        sign_count       bigint NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
        name             text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
        backed_up        boolean NOT NULL DEFAULT false,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        last_used_at     timestamptz,
        retired_at       timestamptz
    );
    CREATE INDEX passkey_account ON identity.passkey (user_account_id) WHERE retired_at IS NULL;
    COMMENT ON TABLE identity.passkey IS
        'Passkeys a person registered (decision 0064). Only the public key is kept; the '
        'private key never leaves the person''s device.';
    CREATE TRIGGER passkey_refuse_delete
        BEFORE DELETE ON identity.passkey
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set retired_at instead.');
    ALTER TABLE identity.passkey ENABLE ROW LEVEL SECURITY;
    REVOKE ALL ON identity.passkey FROM upp_app;
    GRANT SELECT, INSERT, UPDATE (sign_count, last_used_at, retired_at, backed_up)
        ON identity.passkey TO upp_auth;
    CREATE POLICY passkey_auth ON identity.passkey TO upp_auth USING (true) WITH CHECK (true);

    CREATE TABLE identity.webauthn_challenge (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        purpose          text NOT NULL CHECK (purpose IN ('register', 'sign_in')),
        user_account_id  uuid REFERENCES identity.user_account (id),
        challenge        bytea NOT NULL UNIQUE CHECK (length(challenge) >= 32),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at       timestamptz NOT NULL DEFAULT clock_timestamp() + interval '5 minutes',
        used_at          timestamptz,
        CHECK (purpose = 'sign_in' OR user_account_id IS NOT NULL)
    );
    ALTER TABLE identity.webauthn_challenge ENABLE ROW LEVEL SECURITY;
    REVOKE ALL ON identity.webauthn_challenge FROM upp_app;
    GRANT SELECT, INSERT, UPDATE (used_at) ON identity.webauthn_challenge TO upp_auth;
    CREATE POLICY webauthn_challenge_auth ON identity.webauthn_challenge TO upp_auth
        USING (true) WITH CHECK (true);

    ALTER TABLE identity.auth_event DROP CONSTRAINT auth_event_kind_check;
    ALTER TABLE identity.auth_event ADD CONSTRAINT auth_event_kind_check CHECK (kind IN (
        'signed_in', 'denied_password', 'denied_code', 'denied_role', 'denied_locked',
        'locked', 'lock_released', 'needs_code', 'needs_enrolment', 'signed_out',
        'session_capped', 'password_rehashed', 'password_changed', 'api_denied',
        'enrolled', 'recovery_code_used', 'recovery_codes_issued', 'second_factor_reset',
        'passkey_added', 'passkey_removed', 'denied_passkey', 'signed_in_passkey'));

    CREATE FUNCTION identity.my_passkeys()
    RETURNS TABLE (id uuid, name text, created_at timestamptz, last_used_at timestamptz,
                   backed_up boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT k.id, k.name, k.created_at, k.last_used_at, k.backed_up
          FROM identity.passkey k
          JOIN identity.user_account ua ON ua.id = k.user_account_id
         WHERE ua.party_id = governance.actor_party() AND k.retired_at IS NULL
         ORDER BY k.created_at
    $$;
    REVOKE ALL ON FUNCTION identity.my_passkeys() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.my_passkeys() TO upp_app;

    CREATE FUNCTION identity.retire_my_passkey(p_passkey uuid) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_account uuid;
    BEGIN
        UPDATE identity.passkey k SET retired_at = clock_timestamp()
          FROM identity.user_account ua
         WHERE k.id = p_passkey AND ua.id = k.user_account_id
           AND ua.party_id = governance.actor_party() AND k.retired_at IS NULL
        RETURNING k.user_account_id INTO v_account;
        IF v_account IS NULL THEN
            RETURN false;
        END IF;
        PERFORM identity.log_auth_event('passkey_removed', v_account, NULL, clock_timestamp());
        RETURN true;
    END $$;
    REVOKE ALL ON FUNCTION identity.retire_my_passkey(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION identity.retire_my_passkey(uuid) TO upp_app;

    -- The office's reset (decision 0063) also retires passkeys: a lost phone may hold one.
    CREATE OR REPLACE FUNCTION identity.reset_second_factor(p_account uuid) RETURNS void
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
        UPDATE identity.passkey SET retired_at = clock_timestamp()
         WHERE user_account_id = p_account AND retired_at IS NULL;
        UPDATE identity.app_session SET revoked_at = clock_timestamp()
         WHERE user_account_id = p_account AND revoked_at IS NULL;
        PERFORM identity.log_auth_event('second_factor_reset', p_account, NULL,
                                        clock_timestamp(), NULL, NULL,
                                        'by ' || v_actor::text);
    END $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
