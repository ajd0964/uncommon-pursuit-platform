"""The equipment register (decision 0028).

Every piece of equipment the team keeps track of: washers and dryers in a laundry room or
in a home, air conditioners and furnaces, water heaters, appliances, pool and clubhouse
plant. Each piece belongs to one property and sits either at a space (a home site, a unit,
a room) or at a named place on the property ("Clubhouse laundry"). It records who owns it
(the community or the resident), make, model and serial, when it was installed and how long
the warranty runs. It is retired, never deleted. A service request can name the piece it is
about, which gives each piece its service history.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-08
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TYPE inventory.equipment_kind AS ENUM (
        'washer', 'dryer', 'air_conditioner', 'furnace', 'heat_pump', 'water_heater',
        'refrigerator', 'range', 'dishwasher', 'pool_equipment', 'other'
    );

    CREATE TABLE inventory.equipment (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id     uuid NOT NULL REFERENCES entity.entity (id),
        space_id        uuid REFERENCES inventory.space (id),
        place           text CHECK (place IS NULL OR btrim(place) <> ''),
        kind            inventory.equipment_kind NOT NULL,
        owned_by        text NOT NULL CHECK (owned_by IN ('community', 'resident')),
        make            text CHECK (make IS NULL OR btrim(make) <> ''),
        model           text CHECK (model IS NULL OR btrim(model) <> ''),
        serial_number   text CHECK (serial_number IS NULL OR btrim(serial_number) <> ''),
        installed_on    date,
        warranty_until  date,
        label           text CHECK (label IS NULL OR btrim(label) <> ''),
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        retired_at      timestamptz,
        retired_why     text,
        CHECK (num_nonnulls(space_id, place) = 1),
        CHECK (warranty_until IS NULL OR installed_on IS NULL OR warranty_until >= installed_on),
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    CREATE INDEX equipment_property ON inventory.equipment (property_id, kind)
        WHERE retired_at IS NULL;
    CREATE INDEX equipment_space ON inventory.equipment (space_id) WHERE space_id IS NOT NULL;
    CREATE UNIQUE INDEX equipment_serial ON inventory.equipment (property_id, kind,
        lower(serial_number)) WHERE serial_number IS NOT NULL AND retired_at IS NULL;

    -- The space must be the property's own.
    CREATE FUNCTION inventory.equipment_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.space_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM inventory.space s WHERE s.id = NEW.space_id
               AND s.property_id = NEW.property_id) THEN
            RAISE EXCEPTION 'equipment sits at a space of its own property'
                USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'retired equipment stays as it was'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER equipment_fits BEFORE INSERT OR UPDATE ON inventory.equipment
        FOR EACH ROW EXECUTE FUNCTION inventory.equipment_fits();
    CREATE TRIGGER equipment_refuse_delete BEFORE DELETE ON inventory.equipment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire it instead.');
    CREATE TRIGGER equipment_audit AFTER INSERT OR UPDATE ON inventory.equipment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON inventory.equipment TO upp_app;
    ALTER TABLE inventory.equipment ENABLE ROW LEVEL SECURITY;
    CREATE POLICY equipment_team ON inventory.equipment TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));

    -- A service request may name the piece of equipment it is about.
    ALTER TABLE service.service_issue ADD COLUMN equipment_id uuid
        REFERENCES inventory.equipment (id);
    CREATE INDEX service_issue_equipment ON service.service_issue (equipment_id)
        WHERE equipment_id IS NOT NULL;
    CREATE FUNCTION service.equipment_same_property() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.equipment_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM inventory.equipment e WHERE e.id = NEW.equipment_id
               AND e.property_id = NEW.property_id) THEN
            RAISE EXCEPTION 'a request names equipment of its own property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER service_issue_equipment_fits
        BEFORE INSERT OR UPDATE OF equipment_id ON service.service_issue
        FOR EACH ROW EXECUTE FUNCTION service.equipment_same_property();
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
