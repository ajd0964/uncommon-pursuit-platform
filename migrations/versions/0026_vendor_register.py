"""The vendor register (decision 0028).

Every outside business that does work at a property: the plumber, the electrician, the
HVAC contractor, the landscaper, the snow contractor. A vendor is an organization in the
identity register (so a work order can name it as its assignee) with what the team needs to
send it work: its trade, its main phone and email, its license, when its certificate of
insurance runs to, and whether a W-9 is on file. A vendor is registered at one property
and may serve others. It is retired, never deleted.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-08
"""

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TYPE service.vendor_trade AS ENUM (
        'plumbing', 'electrical', 'hvac', 'appliance', 'roofing', 'landscaping',
        'snow_removal', 'paving', 'pest_control', 'pool', 'cleaning', 'general_contractor',
        'home_setup', 'legal', 'other'
    );

    CREATE TABLE service.vendor (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id          uuid NOT NULL UNIQUE REFERENCES identity.party (id),
        home_property_id  uuid NOT NULL REFERENCES entity.entity (id),
        trade             service.vendor_trade NOT NULL,
        phone             text CHECK (phone IS NULL OR btrim(phone) <> ''),
        email             text CHECK (email IS NULL OR email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
        license_number    text CHECK (license_number IS NULL OR btrim(license_number) <> ''),
        insurance_until   date,
        w9_on_file        boolean NOT NULL DEFAULT false,
        created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by        text DEFAULT governance.current_actor(),
        retired_at        timestamptz,
        retired_why       text,
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    COMMENT ON TABLE service.vendor IS
        'An outside business that does work at a property. Its name is its organization '
        'party''s name. Retired, never deleted.';

    CREATE TABLE service.vendor_property (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        vendor_id    uuid NOT NULL REFERENCES service.vendor (id),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        added_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by     text DEFAULT governance.current_actor(),
        UNIQUE (vendor_id, property_id)
    );

    CREATE FUNCTION service.vendor_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM identity.party p WHERE p.id = NEW.party_id
                         AND p.kind = 'organization') THEN
            RAISE EXCEPTION 'a vendor is an organization' USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'a retired vendor stays as it was'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER vendor_fits BEFORE INSERT OR UPDATE ON service.vendor
        FOR EACH ROW EXECUTE FUNCTION service.vendor_fits();
    CREATE TRIGGER vendor_refuse_delete BEFORE DELETE ON service.vendor
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the vendor instead.');
    CREATE TRIGGER vendor_property_refuse_delete BEFORE DELETE ON service.vendor_property
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete(
            'A vendor keeps the properties it has served.');
    CREATE TRIGGER vendor_audit AFTER INSERT OR UPDATE ON service.vendor
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER vendor_property_audit AFTER INSERT ON service.vendor_property
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON service.vendor TO upp_app;
    GRANT SELECT, INSERT ON service.vendor_property TO upp_app;
    ALTER TABLE service.vendor ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service.vendor_property ENABLE ROW LEVEL SECURITY;
    CREATE POLICY vendor_property_team ON service.vendor_property TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY vendor_team ON service.vendor TO upp_app
        USING (home_property_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR EXISTS (SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = vendor.id))
        WITH CHECK (home_property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
