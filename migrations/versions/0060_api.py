"""The platform's own API (decision 0065): bearer tokens that carry the holder's role grants,
an append-only record of every call, per-token rate limits and idempotent writes.

1. Channels. identity.app_session gains `kind` ('browser' or 'api'). governance.actor_party()
   resolves a session only on its own channel, named by the transaction setting
   upp.channel (unset means browser). A token issued for the API therefore opens nothing
   at the cookie doors, and a stolen browser cookie opens nothing at the API. Every
   policy that reads actor_party() is unchanged, and the idle check of decision 0062
   stays (API sessions carry no idle limit).
2. Tokens. api.token is the API's view of an api-kind session: whose it is, its name, the
   rights it is limited to (scopes), when it ends and who revoked it. A token never holds
   more than its holder: the API grants the intersection of the token's scopes and the
   holder's role grants at the moment of the call, so a role change or a role ending
   (D24 §11: access ends on the last day) takes effect on the next call. Issuing and
   revoking run through functions that check the caller's own rights in the database.
3. The record. api.request_log keeps one row per call: who, which token, the route, the
   feature and right it needed, the outcome, the time taken and where it came from. No
   request or response body is kept (D24 §05 categories stay where they are recorded).
   Rows are append-only.
4. Limits. api.rate_window counts calls per key per minute (a token, a sign-in name, an
   address). api.idempotency keeps the outcome of a write under its Idempotency-Key so a
   retried write is applied once.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-09
"""

from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- 1. Channels --------------------------------------------------------------------------

    ALTER TABLE identity.app_session
        ADD COLUMN kind text NOT NULL DEFAULT 'browser' CHECK (kind IN ('browser', 'api'));
    COMMENT ON COLUMN identity.app_session.kind IS
        'The channel the session works on. actor_party() resolves it only when the '
        'transaction names the same channel in upp.channel (unset = browser).';

    CREATE OR REPLACE FUNCTION governance.actor_party() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT ua.party_id
          FROM identity.app_session s
          JOIN identity.user_account ua ON ua.id = s.user_account_id
          JOIN identity.party p ON p.id = ua.party_id
         WHERE s.token_hash = sha256(convert_to(
                   nullif(current_setting('upp.session', true), ''), 'UTF8'))
           AND s.kind = coalesce(nullif(current_setting('upp.channel', true), ''), 'browser')
           AND s.revoked_at IS NULL
           AND s.expires_at > now()
           AND (s.idle_limit IS NULL OR s.last_seen_at + s.idle_limit > now())
           AND ua.disabled_at IS NULL
           AND p.merged_into IS NULL
           AND EXISTS (SELECT 1 FROM identity.party_role r
                        WHERE r.party_id = ua.party_id AND r.valid @> now())
    $$;

    -- 2. Tokens ----------------------------------------------------------------------------

    CREATE SCHEMA api;
    COMMENT ON SCHEMA api IS 'The platform''s own API: tokens, the call record, limits.';

    CREATE TABLE api.token (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        session_id    uuid NOT NULL UNIQUE REFERENCES identity.app_session (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        kind          text NOT NULL CHECK (kind IN ('personal', 'app')),
        name          text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 80),
        -- {"feature.key": "VAED" subset}; {"*": "VAED"} means every right the holder has.
        scopes        jsonb NOT NULL CHECK (jsonb_typeof(scopes) = 'object'),
        hint          text NOT NULL CHECK (length(hint) = 4),
        rate_per_minute integer NOT NULL DEFAULT 600
                      CHECK (rate_per_minute BETWEEN 1 AND 3000),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at    timestamptz NOT NULL,
        last_used_at  timestamptz,
        revoked_at    timestamptz,
        revoked_by    uuid REFERENCES identity.party (id),
        revoked_why   text,
        CHECK (expires_at > created_at),
        CHECK (expires_at <= created_at + interval '90 days'),
        CHECK ((revoked_at IS NULL) = (revoked_why IS NULL))
    );
    CREATE INDEX token_party ON api.token (party_id);
    COMMENT ON TABLE api.token IS
        'An API credential. The secret is never stored: the session row keeps its SHA-256 '
        'digest. hint is the last four characters, to tell tokens apart on screen.';
    CREATE TRIGGER token_refuse_delete BEFORE DELETE ON api.token
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Revoke the token instead.');

    -- Issue a personal token for the caller. The caller's own browser session decides who
    -- they are; the token can never outlive 90 days.
    CREATE FUNCTION api.issue_token(p_secret text, p_name text, p_scopes jsonb,
                                    p_expires timestamptz, p_rate integer DEFAULT 600)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_party uuid := governance.actor_party();
        v_account uuid;
        v_session uuid;
        v_token uuid;
    BEGIN
        IF v_party IS NULL OR NOT access.can('admin.api', 'A') THEN
            RAISE EXCEPTION 'not permitted to issue API tokens'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF length(p_secret) < 40 THEN
            RAISE EXCEPTION 'token secret too short' USING ERRCODE = 'check_violation';
        END IF;
        SELECT id INTO v_account FROM identity.user_account
         WHERE party_id = v_party AND disabled_at IS NULL;
        INSERT INTO identity.app_session (user_account_id, token_hash, expires_at, kind,
                                          idle_limit)
             VALUES (v_account, sha256(convert_to(p_secret, 'UTF8')), p_expires, 'api', NULL)
          RETURNING id INTO v_session;
        INSERT INTO api.token (session_id, party_id, kind, name, scopes, hint, expires_at,
                               rate_per_minute)
             VALUES (v_session, v_party, 'personal', btrim(p_name), p_scopes,
                     right(p_secret, 4), p_expires, p_rate)
          RETURNING id INTO v_token;
        RETURN v_token;
    END $$;

    -- Revoke: the holder may always revoke their own; an administrator with Delete on API
    -- access may revoke anyone's (an incident does not wait for the holder).
    CREATE FUNCTION api.revoke_token(p_token uuid, p_why text) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_party uuid := governance.actor_party();
        v_row api.token;
    BEGIN
        SELECT * INTO v_row FROM api.token WHERE id = p_token FOR UPDATE;
        IF v_row.id IS NULL OR v_party IS NULL
           OR NOT (v_row.party_id = v_party OR access.can('admin.api', 'D')) THEN
            RAISE EXCEPTION 'not permitted to revoke this token'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF v_row.revoked_at IS NOT NULL THEN
            RETURN false;
        END IF;
        UPDATE api.token SET revoked_at = clock_timestamp(), revoked_by = v_party,
               revoked_why = coalesce(nullif(btrim(p_why), ''), 'Revoked')
         WHERE id = p_token;
        UPDATE identity.app_session SET revoked_at = clock_timestamp()
         WHERE id = v_row.session_id AND revoked_at IS NULL;
        RETURN true;
    END $$;

    -- The token behind the current API transaction (for /me and sign-out).
    CREATE FUNCTION api.current_token() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT t.id FROM api.token t JOIN identity.app_session s ON s.id = t.session_id
         WHERE s.token_hash = sha256(convert_to(
                   nullif(current_setting('upp.session', true), ''), 'UTF8'))
           AND s.kind = 'api'
    $$;

    -- 3. The record ------------------------------------------------------------------------

    CREATE TABLE api.request_log (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        at            timestamptz NOT NULL DEFAULT clock_timestamp(),
        request_id    text NOT NULL,
        token_id      uuid REFERENCES api.token (id),
        party_id      uuid REFERENCES identity.party (id),
        method        text NOT NULL,
        route         text NOT NULL,
        path          text NOT NULL,
        feature_key   text,
        needed        text,
        status        smallint NOT NULL,
        outcome       text NOT NULL,
        duration_ms   integer NOT NULL,
        client_ip     inet,
        user_agent    text CHECK (length(user_agent) <= 200),
        idempotency_key text
    );
    CREATE INDEX request_log_token ON api.request_log (token_id, at);
    CREATE INDEX request_log_party ON api.request_log (party_id, at);
    COMMENT ON TABLE api.request_log IS
        'One row per API call. Never a request or response body.';
    CREATE TRIGGER request_log_append_only BEFORE UPDATE OR DELETE ON api.request_log
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- 4. Limits ----------------------------------------------------------------------------

    CREATE TABLE api.rate_window (
        key           text NOT NULL,
        window_start  timestamptz NOT NULL,
        calls         integer NOT NULL DEFAULT 1,
        PRIMARY KEY (key, window_start)
    );

    CREATE TABLE api.idempotency (
        token_id      uuid NOT NULL REFERENCES api.token (id),
        key           text NOT NULL CHECK (length(key) BETWEEN 8 AND 200),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        method        text NOT NULL,
        route         text NOT NULL,
        body_digest   bytea NOT NULL,
        status        smallint,
        response      jsonb,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (token_id, key)
    );

    -- Grants and row-level security ------------------------------------------------------

    GRANT USAGE ON SCHEMA api TO upp_app, upp_auth;
    GRANT SELECT ON identity.app_session TO upp_auth;
    GRANT UPDATE (revoked_at) ON identity.app_session TO upp_auth;
    GRANT SELECT, INSERT ON api.token TO upp_auth;
    GRANT UPDATE (last_used_at, revoked_at, revoked_by, revoked_why) ON api.token TO upp_auth;
    GRANT INSERT ON api.request_log TO upp_auth;
    GRANT SELECT, INSERT, UPDATE, DELETE ON api.rate_window TO upp_auth;

    GRANT SELECT ON api.token, api.request_log TO upp_app;
    GRANT SELECT, INSERT, UPDATE (status, response) ON api.idempotency TO upp_app;
    GRANT EXECUTE ON FUNCTION api.issue_token(text, text, jsonb, timestamptz, integer),
        api.revoke_token(uuid, text), api.current_token() TO upp_app;
    REVOKE EXECUTE ON FUNCTION api.issue_token(text, text, jsonb, timestamptz, integer),
        api.revoke_token(uuid, text) FROM PUBLIC;

    ALTER TABLE api.token ENABLE ROW LEVEL SECURITY;
    CREATE POLICY token_read ON api.token FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party())
               OR (SELECT access.can('admin.api', 'V')));
    CREATE POLICY token_auth ON api.token FOR ALL TO upp_auth USING (true) WITH CHECK (true);

    ALTER TABLE api.request_log ENABLE ROW LEVEL SECURITY;
    CREATE POLICY request_log_read ON api.request_log FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party())
               OR (SELECT access.can('admin.api', 'V')));
    CREATE POLICY request_log_auth ON api.request_log FOR INSERT TO upp_auth
        WITH CHECK (true);

    ALTER TABLE api.idempotency ENABLE ROW LEVEL SECURITY;
    CREATE POLICY idempotency_own ON api.idempotency FOR ALL TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "admin.api")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
