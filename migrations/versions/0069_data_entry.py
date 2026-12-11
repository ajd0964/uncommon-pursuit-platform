"""Data entry for every record (decision 0076).

- `entity.open_property`: a team member whose role may add properties opens a new property:
  its entity and shortcode, its profile, and the opener's team membership and roles at it.
  Row-level security lets a team write only at properties it already belongs to, so the
  first membership at a new property is written here, with the definer's rights, after
  checking the caller may add properties.
- `leasing.prospect` and `leasing.prospect_activity`: the people who have asked about a home,
  an apartment, a suite or a stay, where each stands, and every contact with them. No
  column records a protected characteristic or a stand-in for one (D04; decision 0053).
- A reservation moves from booked (draft) to in house (active) at check-in. A stay is not
  signed like a lease, so the signature rule that guards leases does not apply to it.
- The fair housing wording log gains the surface `prospect`: notes on a prospect are read
  before they are kept.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-10
"""

from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Opening a property --------------------------------------------------------------------

    CREATE FUNCTION entity.open_property(
        p_shortcode text, p_legal_name text, p_display_name text,
        p_asset_class inventory.asset_class,
        p_address_line1 text, p_address_line2 text, p_locality text, p_region text,
        p_postal_code text, p_country text, p_jurisdiction text, p_time_zone text,
        p_formed_on date
    ) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        me   uuid := governance.actor_party();
        new  uuid;
    BEGIN
        IF me IS NULL OR NOT access.can('portfolio.properties', 'A') THEN
            RAISE EXCEPTION 'your role does not include adding a property'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        INSERT INTO entity.entity (shortcode, legal_name, display_name, kind, formed_on)
        VALUES (p_shortcode, p_legal_name, nullif(btrim(p_display_name), ''), 'property',
                p_formed_on)
        RETURNING id INTO new;
        INSERT INTO inventory.property_profile (entity_id, primary_asset_class, address_line1,
            address_line2, locality, region, postal_code, country, jurisdiction, time_zone)
        VALUES (new, p_asset_class, p_address_line1, nullif(btrim(p_address_line2), ''),
                p_locality, p_region, p_postal_code, p_country, p_jurisdiction, p_time_zone);
        INSERT INTO identity.party_role (party_id, role, entity_id, valid)
        VALUES (me, 'team_member', new, tstzrange(clock_timestamp(), NULL));
        -- The opener holds at the new property the roles they hold today, so the property
        -- opens to them the way their other properties do.
        -- One row per role, however many properties the opener holds it at.
        INSERT INTO access.assignment (party_id, role_id, entity_id, valid)
        SELECT me, held.role_id, new, tstzrange(clock_timestamp(), NULL)
          FROM (SELECT DISTINCT a.role_id
                  FROM access.assignment a JOIN access.role r ON r.id = a.role_id
                 WHERE a.party_id = me AND a.valid @> clock_timestamp()
                   AND r.retired_at IS NULL AND r.door = 'team') held;
        RETURN new;
    END $$;
    REVOKE ALL ON FUNCTION entity.open_property(text, text, text, inventory.asset_class, text,
        text, text, text, text, text, text, text, date) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION entity.open_property(text, text, text, inventory.asset_class,
        text, text, text, text, text, text, text, text, date) TO upp_app;

    -- Prospects ------------------------------------------------------------------------------

    CREATE SCHEMA leasing;
    GRANT USAGE ON SCHEMA leasing TO upp_app;

    CREATE TYPE leasing.prospect_stage AS ENUM (
        'new', 'contacted', 'touring', 'applied', 'leased', 'lost'
    );

    CREATE TABLE leasing.prospect (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id        uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        party_id           uuid NOT NULL REFERENCES identity.party (id),
        stage              leasing.prospect_stage NOT NULL DEFAULT 'new',
        interest           text NOT NULL CHECK (interest IN (
                               'lease', 'home_purchase', 'commercial', 'stay', 'event',
                               'other')),
        source             text NOT NULL CHECK (source IN (
                               'website', 'phone', 'walk_in', 'referral', 'listing_site',
                               'social', 'signage', 'email', 'event', 'other')),
        category_id        uuid REFERENCES inventory.space_category (id),
        desired_on         date,
        budget             numeric(12, 2) CHECK (budget > 0),
        notes              text CHECK (notes IS NULL OR char_length(notes) <= 4000),
        assigned_party_id  uuid REFERENCES identity.party (id),
        lost_reason        text CHECK (lost_reason IS NULL OR btrim(lost_reason) <> ''),
        agreement_id       uuid REFERENCES agreement.agreement (id),
        created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by         text DEFAULT governance.current_actor(),
        updated_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT prospect_lost_has_reason CHECK ((stage = 'lost') = (lost_reason IS NOT NULL)),
        CONSTRAINT prospect_leased_has_agreement
            CHECK (stage <> 'leased' OR agreement_id IS NOT NULL)
    );
    CREATE INDEX prospect_property ON leasing.prospect (property_id, stage);
    CREATE INDEX prospect_party ON leasing.prospect (party_id);
    COMMENT ON TABLE leasing.prospect IS
        'A person who asked about a home, apartment, suite or stay at a property, and where '
        'they stand. Never deleted: a prospect who does not go ahead is marked lost, with why.';
    CREATE TRIGGER prospect_touch BEFORE UPDATE ON leasing.prospect
        FOR EACH ROW EXECUTE FUNCTION governance.touch_updated_at();
    CREATE TRIGGER prospect_refuse_delete BEFORE DELETE ON leasing.prospect
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Mark the prospect lost instead.');
    CREATE TRIGGER prospect_audit AFTER INSERT OR UPDATE ON leasing.prospect
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE leasing.prospect_activity (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        prospect_id  uuid NOT NULL REFERENCES leasing.prospect (id),
        kind         text NOT NULL CHECK (kind IN (
                         'note', 'call', 'email', 'text', 'tour', 'application', 'stage')),
        body         text NOT NULL CHECK (btrim(body) <> '' AND char_length(body) <= 4000),
        occurred_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text NOT NULL DEFAULT governance.current_actor()
    );
    CREATE INDEX prospect_activity_prospect ON leasing.prospect_activity (prospect_id, occurred_at);
    COMMENT ON TABLE leasing.prospect_activity IS
        'Every contact with a prospect, as it happened. Append-only.';
    CREATE TRIGGER prospect_activity_append_only BEFORE UPDATE OR DELETE
        ON leasing.prospect_activity FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    GRANT SELECT, INSERT, UPDATE ON leasing.prospect TO upp_app;
    GRANT SELECT, INSERT ON leasing.prospect_activity TO upp_app;
    ALTER TABLE leasing.prospect ENABLE ROW LEVEL SECURITY;
    CREATE POLICY prospect_team ON leasing.prospect TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE leasing.prospect_activity ENABLE ROW LEVEL SECURITY;
    CREATE POLICY prospect_activity_team ON leasing.prospect_activity TO upp_app
        USING (EXISTS (SELECT 1 FROM leasing.prospect p WHERE p.id = prospect_id))
        WITH CHECK (EXISTS (SELECT 1 FROM leasing.prospect p WHERE p.id = prospect_id));

    -- Stays: booked, in house, checked out ----------------------------------------------------

    CREATE OR REPLACE FUNCTION agreement.check_transition() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.status = OLD.status THEN
            RETURN NEW;
        END IF;
        -- A reservation is checked in from booked; it carries no lessee signature.
        IF NEW.type = 'reservation' AND (OLD.status, NEW.status) = ('draft', 'active') THEN
            NEW.activated_at := coalesce(NEW.activated_at, clock_timestamp());
            RETURN NEW;
        END IF;
        IF NOT (OLD.status, NEW.status) IN (
            ('draft', 'pending_signature'), ('draft', 'cancelled'),
            ('pending_signature', 'draft'), ('pending_signature', 'active'),
            ('pending_signature', 'cancelled'),
            ('active', 'notice_given'), ('active', 'ended'),
            ('notice_given', 'active'), ('notice_given', 'ended')) THEN
            RAISE EXCEPTION 'an agreement cannot move from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'active' AND OLD.status = 'pending_signature'
           AND NOT agreement.fully_signed(NEW.id) THEN
            RAISE EXCEPTION 'agreement % is not signed by every lessee on its current terms',
                NEW.reference USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'active' AND NEW.activated_at IS NULL THEN
            NEW.activated_at := clock_timestamp();
        END IF;
        RETURN NEW;
    END $$;

    ALTER TABLE fairhousing.wording_check DROP CONSTRAINT wording_check_surface_check;
    ALTER TABLE fairhousing.wording_check ADD CONSTRAINT wording_check_surface_check CHECK (
        surface IN ('broadcast', 'message', 'digest', 'survey', 'poll', 'amenity',
                    'community', 'criteria', 'report', 'prospect'));

    -- Custom fields: every record with a screen can carry them; a field can be required, can
    -- keep decimal places and a default, and a dropdown can take its choices from a live list.
    ALTER TABLE governance.field_definition DROP CONSTRAINT field_definition_record_type_check;
    ALTER TABLE governance.field_definition ADD CONSTRAINT field_definition_record_type_check
        CHECK (record_type IN ('property', 'space', 'space_category', 'home', 'party',
            'agreement', 'vendor', 'equipment', 'prospect', 'entity', 'legal_matter',
            'service_issue', 'inspection', 'ledger_account', 'ledger_entry'));
    ALTER TABLE governance.field_definition
        ADD COLUMN required      boolean NOT NULL DEFAULT false,
        ADD COLUMN decimals      smallint CHECK (decimals IS NULL OR decimals BETWEEN 0 AND 6),
        ADD COLUMN default_value text,
        ADD COLUMN choice_source text CHECK (choice_source IS NULL
            OR choice_source IN ('team_member', 'vendor', 'ledger_account')),
        ADD COLUMN standard_key  boolean NOT NULL DEFAULT false;
    COMMENT ON COLUMN governance.field_definition.standard_key IS
        'True for a field from the platform''s standard set (upp.fields.standard), made for '
        'this entity the first time a value was saved or its definition was changed.';
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "leasing.reservations")
    grant_new_feature(conn, "admin.fields")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
