"""Identity: one record per person or organization, roles not records, households,
contact points, an append-only consent ledger, the dossier with its categories enforced,
and one sign-in per person with two-factor authentication.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-04
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Parties -------------------------------------------------------------------------

    CREATE TYPE identity.party_kind AS ENUM ('person', 'organization');

    CREATE TABLE identity.party (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        kind               identity.party_kind NOT NULL,
        -- person
        given_name         text,
        family_name        text,
        preferred_name     text,
        -- organization
        organization_name  text,
        merged_into        uuid REFERENCES identity.party (id),
        merged_at          timestamptz,
        created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT party_person_named CHECK (
            kind <> 'person' OR coalesce(btrim(given_name), btrim(family_name), '') <> ''),
        CONSTRAINT party_organization_named CHECK (
            kind <> 'organization' OR coalesce(btrim(organization_name), '') <> ''),
        CONSTRAINT party_merge_complete CHECK ((merged_into IS NULL) = (merged_at IS NULL)),
        CONSTRAINT party_not_merged_into_self CHECK (merged_into IS DISTINCT FROM id)
    );

    COMMENT ON TABLE identity.party IS
        'Every person and organization, once. A duplicate is merged, never deleted: '
        'merged_into points to the survivor so no reference breaks.';

    CREATE TRIGGER party_touch_updated_at
        BEFORE UPDATE ON identity.party
        FOR EACH ROW EXECUTE FUNCTION governance.touch_updated_at();
    CREATE TRIGGER party_refuse_delete
        BEFORE DELETE ON identity.party
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Merge the party instead.');

    CREATE TABLE identity.party_merge (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        merged_id    uuid NOT NULL UNIQUE REFERENCES identity.party (id),
        survivor_id  uuid NOT NULL REFERENCES identity.party (id),
        reason       text NOT NULL CHECK (btrim(reason) <> ''),
        merged_by    text DEFAULT governance.current_actor(),
        merged_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (merged_id <> survivor_id)
    );

    CREATE FUNCTION identity.merge_party(p_merged uuid, p_survivor uuid, p_reason text)
    RETURNS void LANGUAGE plpgsql AS $$
    DECLARE
        survivor_merged uuid;
    BEGIN
        SELECT merged_into INTO survivor_merged FROM identity.party WHERE id = p_survivor;
        IF survivor_merged IS NOT NULL THEN
            RAISE EXCEPTION 'party % was itself merged into %; merge into the survivor',
                p_survivor, survivor_merged USING ERRCODE = 'check_violation';
        END IF;
        INSERT INTO identity.party_merge (merged_id, survivor_id, reason)
        VALUES (p_merged, p_survivor, p_reason);
        UPDATE identity.party SET merged_into = p_survivor, merged_at = clock_timestamp()
         WHERE id = p_merged;
        -- Anything previously merged into the merged party now points at the survivor.
        UPDATE identity.party SET merged_into = p_survivor WHERE merged_into = p_merged;
    END $$;

    CREATE FUNCTION identity.resolve_party(p uuid) RETURNS uuid
    LANGUAGE sql STABLE AS $$
        SELECT coalesce(merged_into, id) FROM identity.party WHERE id = p
    $$;

    -- Roles ---------------------------------------------------------------------------

    CREATE TYPE identity.role_kind AS ENUM (
        'prospect', 'applicant', 'resident', 'occupant', 'guest',
        'commercial_tenant_contact', 'owner', 'investor', 'vendor_contact',
        'team_member', 'lender_contact', 'guarantor'
    );

    CREATE TABLE identity.party_role (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        role        identity.role_kind NOT NULL,
        entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        valid       tstzrange NOT NULL CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor(),
        CONSTRAINT party_role_no_overlap
            EXCLUDE USING gist (party_id WITH =, role WITH =, entity_id WITH =, valid WITH &&)
    );
    CREATE INDEX party_role_party ON identity.party_role USING gist (party_id, valid);

    COMMENT ON TABLE identity.party_role IS
        'What a party is to the enterprise, scoped to an entity or property, effective-dated. '
        'A person may hold several at once. Ended by closing the range, never deleted.';

    CREATE TRIGGER party_role_refuse_delete
        BEFORE DELETE ON identity.party_role
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');

    CREATE FUNCTION identity.roles_at(p_party uuid, p_at timestamptz)
    RETURNS SETOF identity.party_role LANGUAGE sql STABLE AS $$
        SELECT * FROM identity.party_role WHERE party_id = p_party AND valid @> p_at
    $$;

    -- Relationships and households ---------------------------------------------------

    CREATE TYPE identity.relationship_kind AS ENUM (
        'household_member', 'emergency_contact', 'authorized_signer', 'employer',
        'technician_of', 'guardian'
    );

    CREATE TABLE identity.party_relationship (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        from_party    uuid NOT NULL REFERENCES identity.party (id),
        to_party      uuid NOT NULL REFERENCES identity.party (id),
        relationship  identity.relationship_kind NOT NULL,
        valid         tstzrange NOT NULL CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        CHECK (from_party <> to_party),
        EXCLUDE USING gist (from_party WITH =, to_party WITH =, relationship WITH =,
                            valid WITH &&)
    );

    -- Contact points and consent ---------------------------------------------------------

    CREATE TYPE identity.channel AS ENUM ('email', 'sms', 'voice', 'postal', 'push');

    CREATE TABLE identity.contact_point (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        channel      identity.channel NOT NULL,
        value        text NOT NULL CHECK (btrim(value) <> ''),
        verified_at  timestamptz,
        retired_at   timestamptz,
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT contact_point_email_form
            CHECK (channel <> 'email' OR value ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$')
    );
    CREATE UNIQUE INDEX contact_point_live_unique
        ON identity.contact_point (party_id, channel, lower(value)) WHERE retired_at IS NULL;

    CREATE TABLE identity.consent (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        purpose     text NOT NULL CHECK (btrim(purpose) <> ''),
        channel     identity.channel,
        granted     boolean NOT NULL,
        evidence    text NOT NULL CHECK (btrim(evidence) <> ''),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor()
    );
    CREATE INDEX consent_lookup ON identity.consent (party_id, purpose, channel, recorded_at DESC);

    COMMENT ON TABLE identity.consent IS
        'Append-only ledger of consent grants and withdrawals by purpose and channel, with '
        'evidence. The latest row for a party, purpose and channel is in force.';

    CREATE FUNCTION identity.refuse_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END $$;

    CREATE TRIGGER consent_append_only
        BEFORE UPDATE OR DELETE ON identity.consent
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- A NULL channel grant or withdrawal applies to every channel; the latest
    -- applicable row wins.
    CREATE FUNCTION identity.has_consent(
        p_party uuid, p_purpose text, p_channel identity.channel,
        p_at timestamptz DEFAULT clock_timestamp()
    ) RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT coalesce((
            SELECT granted FROM identity.consent
             WHERE party_id = p_party AND purpose = p_purpose
               AND (channel = p_channel OR channel IS NULL)
               AND recorded_at <= p_at
             ORDER BY recorded_at DESC, id DESC
             LIMIT 1), false)
    $$;

    -- The dossier ------------------------------------------------------------------------

    CREATE TYPE identity.dossier_audience AS ENUM (
        'resident', 'guest', 'investor', 'vendor', 'team_member'
    );
    CREATE TYPE identity.information_category AS ENUM (
        'operational', 'discretionary', 'inappropriate'
    );

    CREATE TABLE identity.dossier_entry (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id          uuid NOT NULL REFERENCES identity.party (id),
        audience          identity.dossier_audience NOT NULL,
        category          identity.information_category NOT NULL,
        body              text NOT NULL CHECK (btrim(body) <> ''),
        purpose           text,
        consent_id        uuid REFERENCES identity.consent (id),
        source            text NOT NULL CHECK (btrim(source) <> ''),
        retention_class   text NOT NULL CHECK (btrim(retention_class) <> ''),
        recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by       text DEFAULT governance.current_actor(),
        inactivated_at    timestamptz,
        CONSTRAINT dossier_never_inappropriate CHECK (category <> 'inappropriate'),
        CONSTRAINT dossier_discretionary_needs_purpose_and_consent CHECK (
            category <> 'discretionary'
            OR (coalesce(btrim(purpose), '') <> '' AND consent_id IS NOT NULL))
    );
    CREATE INDEX dossier_entry_party ON identity.dossier_entry (party_id, audience);

    COMMENT ON TABLE identity.dossier_entry IS
        'What the enterprise knows about a person, by audience dossier. An entry classed '
        'inappropriate cannot be saved; a discretionary entry needs a purpose and a consent. '
        'Categories and retention classes are configuration pending counsel on D25 items.';

    -- The consent cited must belong to the same party and be a grant.
    CREATE FUNCTION identity.check_dossier_consent() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        c identity.consent%ROWTYPE;
    BEGIN
        IF NEW.consent_id IS NULL THEN
            RETURN NEW;
        END IF;
        SELECT * INTO c FROM identity.consent WHERE id = NEW.consent_id;
        IF c.party_id <> NEW.party_id OR NOT c.granted THEN
            RAISE EXCEPTION 'consent % is not a grant by this party', NEW.consent_id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER dossier_entry_consent
        BEFORE INSERT OR UPDATE OF consent_id, party_id ON identity.dossier_entry
        FOR EACH ROW EXECUTE FUNCTION identity.check_dossier_consent();

    -- Sign-in ------------------------------------------------------------------------------

    CREATE TABLE identity.user_account (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id         uuid NOT NULL UNIQUE REFERENCES identity.party (id),
        login            text NOT NULL,
        password_hash    text,
        mfa_required     boolean NOT NULL DEFAULT true,
        disabled_at      timestamptz,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        last_sign_in_at  timestamptz,
        CONSTRAINT user_account_login_lower CHECK (login = lower(btrim(login)) AND login <> ''),
        CONSTRAINT user_account_password_is_hashed
            CHECK (password_hash IS NULL OR password_hash LIKE '$scrypt$%')
    );
    CREATE UNIQUE INDEX user_account_login_unique ON identity.user_account (login);

    -- A sign-in belongs to a person, never to an organization.
    CREATE FUNCTION identity.check_account_party() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (SELECT kind FROM identity.party WHERE id = NEW.party_id) <> 'person' THEN
            RAISE EXCEPTION 'a user account belongs to a person'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER user_account_person
        BEFORE INSERT OR UPDATE OF party_id ON identity.user_account
        FOR EACH ROW EXECUTE FUNCTION identity.check_account_party();

    CREATE TABLE identity.authenticator (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        user_account_id  uuid NOT NULL REFERENCES identity.user_account (id),
        kind             text NOT NULL CHECK (kind IN ('totp')),
        secret           bytea NOT NULL,
        confirmed_at     timestamptz,
        last_used_step   bigint,
        retired_at       timestamptz,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp()
    );

    -- A team member's access ends with their roles. True if the account is enabled and the
    -- person holds at least one role in force at the moment.
    CREATE FUNCTION identity.may_sign_in(p_account uuid, p_at timestamptz DEFAULT clock_timestamp())
    RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT ua.disabled_at IS NULL
           AND p.merged_into IS NULL
           AND EXISTS (SELECT 1 FROM identity.party_role r
                        WHERE r.party_id = ua.party_id AND r.valid @> p_at)
          FROM identity.user_account ua JOIN identity.party p ON p.id = ua.party_id
         WHERE ua.id = p_account
    $$;

    GRANT USAGE ON SCHEMA identity TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA identity TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
