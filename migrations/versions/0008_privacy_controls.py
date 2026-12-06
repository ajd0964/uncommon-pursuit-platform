"""Privacy controls: sessions that carry identity into the database, row-level security by
property, a sign-in role, and sealed second-factor secrets.

D16 (Digital Experience Standard) §08 requires that resident data be "accessible only to
team members who need it to serve the resident" and that system access be role-based and
end with the team member's last day. The D16 §03 evaluation (stage 1, 2026-12-05) names
row-level security (enabler E01) and encrypted second-factor secrets (E02) as conditions
of launch. Decision 0004 records the design.

1. Sessions. A successful sign-in writes identity.app_session with the SHA-256 digest of a
   random token. governance.actor_party() reads the token from the transaction setting
   upp.session and returns the person only if the session is live, the account enabled and
   the person still holds a role. A caller that sets nothing, or a forged token, sees
   nothing.
2. Scope. governance.team_entities() is the set of entities (properties) at which the
   acting person holds a team_member role in force. A team sees the people, spaces, homes
   and ledger records of those entities and no others.
3. Roles. upp_app (the doors) is subject to every policy. upp_auth (sign-in) alone reads
   password hashes and second-factor secrets. upp_ledger_writer keeps its Phase 0 rights.
4. Sealed secrets. identity.authenticator.secret must carry the b'UPE1' marker of a value
   sealed by upp.crypto, so plaintext cannot be stored.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# Ledger tables the library scopes by its integer entity_id.
LEDGER_ENTITY_TABLES = (
    "account",
    "assignment",
    "balance",
    "category",
    "currency",
    "ledger",
    "line_item",
    "recycled",
    "reporting_period",
    "tax",
    "transaction",
    "user",
)


def upgrade() -> None:
    op.execute(
        r"""
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'upp_auth') THEN
            CREATE ROLE upp_auth NOLOGIN;
        END IF;
    END $$;

    -- 1. Sessions -------------------------------------------------------------------------

    CREATE TABLE identity.app_session (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        user_account_id  uuid NOT NULL REFERENCES identity.user_account (id),
        token_hash       bytea NOT NULL UNIQUE CHECK (length(token_hash) = 32),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at       timestamptz NOT NULL,
        revoked_at       timestamptz,
        CHECK (expires_at > created_at)
    );
    CREATE INDEX app_session_account ON identity.app_session (user_account_id);

    COMMENT ON TABLE identity.app_session IS
        'One row per sign-in. Only the SHA-256 digest of the token is kept. Row-level '
        'security derives the acting person from the token in upp.session.';

    CREATE TRIGGER app_session_refuse_delete
        BEFORE DELETE ON identity.app_session
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set revoked_at instead.');

    -- The person behind the current transaction's session token, or NULL.
    CREATE FUNCTION governance.actor_party() RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT ua.party_id
          FROM identity.app_session s
          JOIN identity.user_account ua ON ua.id = s.user_account_id
          JOIN identity.party p ON p.id = ua.party_id
         WHERE s.token_hash = sha256(convert_to(
                   nullif(current_setting('upp.session', true), ''), 'UTF8'))
           AND s.revoked_at IS NULL
           AND s.expires_at > now()
           AND ua.disabled_at IS NULL
           AND p.merged_into IS NULL
           AND EXISTS (SELECT 1 FROM identity.party_role r
                        WHERE r.party_id = ua.party_id AND r.valid @> now())
    $$;

    -- Entities at which the acting person holds a team_member role in force.
    CREATE FUNCTION governance.team_entities() RETURNS uuid[]
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce(array_agg(DISTINCT r.entity_id), '{}')
          FROM identity.party_role r
         WHERE r.party_id = governance.actor_party()
           AND r.role = 'team_member'
           AND r.valid @> now()
    $$;

    CREATE FUNCTION identity.end_session(p_token text) RETURNS void
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        UPDATE identity.app_session SET revoked_at = clock_timestamp()
         WHERE token_hash = sha256(convert_to(p_token, 'UTF8')) AND revoked_at IS NULL
    $$;

    -- Sign-in checks run as upp_auth, which cannot read roles directly.
    ALTER FUNCTION identity.may_sign_in(uuid, timestamptz)
        SECURITY DEFINER SET search_path = pg_catalog, pg_temp;

    -- 2. Where a record was first registered --------------------------------------------

    ALTER TABLE identity.party ADD COLUMN registered_entity_id uuid REFERENCES entity.entity (id);
    ALTER TABLE inventory.home ADD COLUMN registered_entity_id uuid REFERENCES entity.entity (id);
    COMMENT ON COLUMN identity.party.registered_entity_id IS
        'The entity whose team first recorded this party. Gives that team sight of the record '
        'before any role exists, e.g. a prospect at intake.';

    -- True if the party holds, or held, any role at an entity in scope, or was registered
    -- there. Past residents stay visible to their property for deposits and alumni care.
    CREATE FUNCTION identity.party_in_scope(p_party uuid, p_scope uuid[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM identity.party_role r
                        WHERE r.party_id = p_party AND r.entity_id = ANY (p_scope))
            OR EXISTS (SELECT 1 FROM identity.party p
                        WHERE p.id = p_party AND p.registered_entity_id = ANY (p_scope))
    $$;

    -- A person sees their own record; a team sees the people of its properties.
    CREATE FUNCTION identity.party_visible(p_party uuid) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        SELECT p_party = governance.actor_party()
            OR identity.party_in_scope(p_party, governance.team_entities())
    $$;

    CREATE FUNCTION inventory.space_in_scope(p_space uuid, p_scope uuid[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM inventory.space s
                        WHERE s.id = p_space AND s.property_id = ANY (p_scope))
    $$;

    CREATE FUNCTION inventory.home_in_scope(p_home uuid, p_scope uuid[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM inventory.home_placement hp
                         JOIN inventory.space s ON s.id = hp.lot_id
                        WHERE hp.home_id = p_home AND s.property_id = ANY (p_scope))
    $$;

    -- 3. Grants -----------------------------------------------------------------------------

    GRANT USAGE ON SCHEMA identity, governance TO upp_auth;
    GRANT SELECT, UPDATE ON identity.user_account TO upp_auth;
    GRANT SELECT, INSERT, UPDATE ON identity.authenticator TO upp_auth;
    GRANT SELECT, INSERT ON identity.app_session TO upp_auth;

    -- The doors never read password hashes or second-factor secrets.
    REVOKE ALL ON identity.authenticator, identity.app_session FROM upp_app;
    REVOKE SELECT ON identity.user_account FROM upp_app;
    GRANT SELECT (id, party_id, login, mfa_required, disabled_at, created_at, last_sign_in_at)
        ON identity.user_account TO upp_app;
    -- A team may open an account and disable one; it may not change a password or turn
    -- off the second factor. Those run through the sign-in role.
    REVOKE INSERT, UPDATE ON identity.user_account FROM upp_app;
    GRANT INSERT (party_id, login, password_hash) ON identity.user_account TO upp_app;
    GRANT UPDATE (disabled_at) ON identity.user_account TO upp_app;
    -- Names may be corrected; where a record was registered, and merges, are not the
    -- doors' to change (a merge is a logged team-lead action on the system role for now).
    REVOKE UPDATE ON identity.party FROM upp_app;
    GRANT UPDATE (given_name, family_name, preferred_name, organization_name)
        ON identity.party TO upp_app;

    GRANT USAGE ON SCHEMA inventory TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA inventory TO upp_app;

    -- 4. Row-level security ---------------------------------------------------------------
    -- Policies name upp_app (the doors) and upp_auth (sign-in). The table owner, which
    -- runs migrations and system jobs, is not subject to them.

    ALTER TABLE identity.party ENABLE ROW LEVEL SECURITY;
    CREATE POLICY party_read ON identity.party FOR SELECT TO upp_app
        USING (id = (SELECT governance.actor_party())
               OR registered_entity_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR identity.party_in_scope(id, (SELECT governance.team_entities())));
    CREATE POLICY party_insert ON identity.party FOR INSERT TO upp_app
        WITH CHECK (registered_entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY party_update ON identity.party FOR UPDATE TO upp_app
        USING (id = (SELECT governance.actor_party())
               OR identity.party_in_scope(id, (SELECT governance.team_entities())));

    ALTER TABLE identity.party_role ENABLE ROW LEVEL SECURITY;
    CREATE POLICY party_role_read ON identity.party_role FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party())
               OR entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY party_role_write ON identity.party_role FOR INSERT TO upp_app
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY party_role_update ON identity.party_role FOR UPDATE TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));

    ALTER TABLE identity.party_relationship ENABLE ROW LEVEL SECURITY;
    CREATE POLICY party_relationship_all ON identity.party_relationship TO upp_app
        USING (identity.party_visible(from_party) AND identity.party_visible(to_party))
        WITH CHECK (identity.party_visible(from_party) AND identity.party_visible(to_party));

    ALTER TABLE identity.contact_point ENABLE ROW LEVEL SECURITY;
    CREATE POLICY contact_point_all ON identity.contact_point TO upp_app
        USING (identity.party_visible(party_id)) WITH CHECK (identity.party_visible(party_id));

    ALTER TABLE identity.consent ENABLE ROW LEVEL SECURITY;
    CREATE POLICY consent_all ON identity.consent TO upp_app
        USING (identity.party_visible(party_id)) WITH CHECK (identity.party_visible(party_id));

    -- The dossier is the team's, not the person's own view: a person's access to what is
    -- held about them runs through the data-rights workflow (F02.08), not a direct read.
    ALTER TABLE identity.dossier_entry ENABLE ROW LEVEL SECURITY;
    CREATE POLICY dossier_entry_team ON identity.dossier_entry TO upp_app
        USING (identity.party_in_scope(party_id, (SELECT governance.team_entities())))
        WITH CHECK (identity.party_in_scope(party_id, (SELECT governance.team_entities())));

    ALTER TABLE identity.user_account ENABLE ROW LEVEL SECURITY;
    CREATE POLICY user_account_app ON identity.user_account TO upp_app
        USING (party_id = (SELECT governance.actor_party())
               OR identity.party_in_scope(party_id, (SELECT governance.team_entities())))
        WITH CHECK (identity.party_in_scope(party_id, (SELECT governance.team_entities())));
    CREATE POLICY user_account_auth ON identity.user_account TO upp_auth
        USING (true) WITH CHECK (true);

    ALTER TABLE identity.authenticator ENABLE ROW LEVEL SECURITY;
    CREATE POLICY authenticator_auth ON identity.authenticator TO upp_auth
        USING (true) WITH CHECK (true);

    ALTER TABLE identity.app_session ENABLE ROW LEVEL SECURITY;
    CREATE POLICY app_session_auth ON identity.app_session TO upp_auth
        USING (true) WITH CHECK (true);

    ALTER TABLE inventory.property_profile ENABLE ROW LEVEL SECURITY;
    CREATE POLICY property_profile_team ON inventory.property_profile TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));

    ALTER TABLE inventory.space_category ENABLE ROW LEVEL SECURITY;
    CREATE POLICY space_category_team ON inventory.space_category TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));

    ALTER TABLE inventory.space ENABLE ROW LEVEL SECURITY;
    CREATE POLICY space_team ON inventory.space TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));

    ALTER TABLE inventory.occupancy_claim ENABLE ROW LEVEL SECURITY;
    CREATE POLICY occupancy_claim_team ON inventory.occupancy_claim TO upp_app
        USING (inventory.space_in_scope(space_id, (SELECT governance.team_entities())))
        WITH CHECK (inventory.space_in_scope(space_id, (SELECT governance.team_entities())));

    ALTER TABLE inventory.home_placement ENABLE ROW LEVEL SECURITY;
    CREATE POLICY home_placement_team ON inventory.home_placement TO upp_app
        USING (inventory.space_in_scope(lot_id, (SELECT governance.team_entities())))
        WITH CHECK (inventory.space_in_scope(lot_id, (SELECT governance.team_entities())));

    ALTER TABLE inventory.home ENABLE ROW LEVEL SECURITY;
    CREATE POLICY home_read ON inventory.home FOR SELECT TO upp_app
        USING (registered_entity_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR owner_entity_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR inventory.home_in_scope(id, (SELECT governance.team_entities())));
    CREATE POLICY home_insert ON inventory.home FOR INSERT TO upp_app
        WITH CHECK (registered_entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY home_update ON inventory.home FOR UPDATE TO upp_app
        USING (registered_entity_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR inventory.home_in_scope(id, (SELECT governance.team_entities())));

    -- Ledger: an entity's books are visible to the teams of that entity. The ledger writer
    -- keeps unrestricted access for posting; the chain is not row-scoped, and its verifier
    -- runs with the definer's rights so a scoped caller cannot get a false alarm.

    CREATE FUNCTION ledger.team_ledger_entities() RETURNS integer[]
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce(array_agg(b.ledger_entity_id), '{}')
          FROM ledger.entity_book b
         WHERE b.entity_id = ANY (governance.team_entities())
    $$;

    ALTER TABLE ledger.entity ENABLE ROW LEVEL SECURITY;
    CREATE POLICY entity_team ON ledger.entity FOR SELECT TO upp_app
        USING (id = ANY ((SELECT ledger.team_ledger_entities())::integer[]));
    CREATE POLICY entity_writer ON ledger.entity TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE ledger.posting_context ENABLE ROW LEVEL SECURITY;
    CREATE POLICY posting_context_team ON ledger.posting_context FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY posting_context_writer ON ledger.posting_context TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER VIEW ledger.journal_line SET (security_invoker = true);

    ALTER FUNCTION ledger.verify_chain()
        SECURITY DEFINER SET search_path = pg_catalog, pg_temp;

    -- 5. Sealed second-factor secrets ------------------------------------------------------

    ALTER TABLE identity.authenticator ADD CONSTRAINT authenticator_secret_sealed
        CHECK (substring(secret FROM 1 FOR 4) = '\x55504531'::bytea);
    COMMENT ON COLUMN identity.authenticator.secret IS
        'TOTP secret sealed by upp.crypto (AES-256-GCM, bound to the account). Plaintext is '
        'refused by authenticator_secret_sealed.';
    """
    )
    for table in LEDGER_ENTITY_TABLES:
        op.execute(
            f"""
        ALTER TABLE ledger."{table}" ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_team ON ledger."{table}" FOR SELECT TO upp_app
            USING (entity_id = ANY ((SELECT ledger.team_ledger_entities())::integer[]));
        CREATE POLICY {table}_writer ON ledger."{table}" TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
