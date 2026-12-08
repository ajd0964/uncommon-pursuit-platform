"""Home details, colors and finishes, color labels and custom fields (decision 0073).

Every detail a property's old system keeps about its homes and sites now has a home here.

- A home's serial number may be unrecorded (it was required, which forced invented serials).
- A home carries its model, model number, date of manufacture, width and length, square
  feet, bedrooms, bathrooms and asset tag.
- Each home's own rooms, measured (the unit type's rooms, decision 0037, are the model's
  standard plan; these are the home as it stands).
- Each home's colors and finishes, surface by surface: siding, accent, shutters, roof,
  cabinets, countertops, walls, trim, flooring and the rest. A repaint supersedes a row and
  keeps the old one.
- Status history on homes (condition, title, ownership) and on sites (readiness,
  classification), one dated row per status.
- A site's own square feet, bedrooms, bathrooms and lot size; equipment its color.
- Color labels: named colors the team applies to sites, households, vendors, owners and
  prospects to mark what needs attention (a collections stage, a make-ready site).
- Custom fields: a definition per record type and a dated value per record, for anything
  a property tracks that the platform has no column for. Values are superseded, never
  overwritten, so the history of a field stays readable.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-08
"""

from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- The home's own particulars ------------------------------------------------------------
    -- A home whose serial number nobody recorded is still a home; it reads "Not recorded"
    -- rather than carrying an invented serial.
    ALTER TABLE inventory.home ALTER COLUMN serial_number DROP NOT NULL;
    ALTER TABLE inventory.home
        ADD COLUMN model_name     text CHECK (model_name IS NULL OR btrim(model_name) <> ''),
        ADD COLUMN model_number   text CHECK (model_number IS NULL OR btrim(model_number) <> ''),
        ADD COLUMN manufactured_on date,
        ADD COLUMN width_ft       numeric(5, 1)
            CHECK (width_ft IS NULL OR width_ft BETWEEN 6 AND 60),
        ADD COLUMN length_ft      numeric(5, 1)
            CHECK (length_ft IS NULL OR length_ft BETWEEN 10 AND 120),
        ADD COLUMN square_feet    integer
            CHECK (square_feet IS NULL OR square_feet BETWEEN 100 AND 10000),
        ADD COLUMN bedrooms       smallint CHECK (bedrooms IS NULL OR bedrooms BETWEEN 0 AND 20),
        ADD COLUMN bathrooms      numeric(3, 1)
            CHECK (bathrooms IS NULL OR (bathrooms BETWEEN 0 AND 20
                   AND bathrooms * 2 = trunc(bathrooms * 2))),
        ADD COLUMN asset_tag      text CHECK (asset_tag IS NULL OR btrim(asset_tag) <> ''),
        ADD COLUMN source_ref     text;
    CREATE UNIQUE INDEX home_source ON inventory.home (registered_entity_id, source_ref)
        WHERE source_ref IS NOT NULL;

    CREATE TABLE inventory.home_room (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        home_id      uuid NOT NULL REFERENCES inventory.home (id),
        name         text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 60),
        kind         text NOT NULL CHECK (kind IN ('bedroom', 'bathroom', 'kitchen', 'living',
                         'dining', 'family', 'den', 'media', 'laundry', 'utility', 'storage',
                         'porch', 'addition', 'other')),
        length_ft    numeric(5, 2) NOT NULL CHECK (length_ft > 0 AND length_ft <= 200),
        width_ft     numeric(5, 2) NOT NULL CHECK (width_ft > 0 AND width_ft <= 200),
        area_sqft    numeric(8, 1) GENERATED ALWAYS AS (round(length_ft * width_ft, 1)) STORED,
        position     smallint NOT NULL DEFAULT 0,
        added_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by     text DEFAULT governance.current_actor(),
        removed_at   timestamptz
    );
    CREATE INDEX home_room_home ON inventory.home_room (home_id, position) WHERE removed_at IS NULL;

    CREATE TABLE inventory.home_finish (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        home_id       uuid NOT NULL REFERENCES inventory.home (id),
        surface       text NOT NULL CHECK (surface IN ('siding', 'exterior_accent', 'shutters',
                          'roof', 'gutters', 'skirting', 'exterior_doors', 'windows',
                          'cabinets', 'countertops', 'backsplash', 'interior_walls',
                          'interior_trim', 'interior_doors', 'ceilings', 'vinyl_flooring',
                          'carpet', 'tile', 'window_coverings')),
        color         text CHECK (color IS NULL OR btrim(color) <> ''),
        material      text CHECK (material IS NULL OR btrim(material) <> ''),
        rating        text CHECK (rating IS NULL OR btrim(rating) <> ''),
        quantity      smallint CHECK (quantity IS NULL OR quantity BETWEEN 0 AND 200),
        recorded_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by   text DEFAULT governance.current_actor(),
        superseded_at timestamptz,
        CHECK (num_nonnulls(color, material, rating, quantity) > 0)
    );
    CREATE UNIQUE INDEX home_finish_current ON inventory.home_finish (home_id, surface)
        WHERE superseded_at IS NULL;

    CREATE TABLE inventory.home_status (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        home_id     uuid NOT NULL REFERENCES inventory.home (id),
        track       text NOT NULL CHECK (track IN ('condition', 'title', 'ownership')),
        status      text NOT NULL CHECK (btrim(status) <> '' AND length(status) <= 80),
        during      daterange NOT NULL CHECK (NOT isempty(during)),
        note        text,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor(),
        CONSTRAINT home_status_one_at_a_time
            EXCLUDE USING gist (home_id WITH =, track WITH =, during WITH &&)
    );

    -- The site's own particulars ------------------------------------------------------------
    ALTER TABLE inventory.space
        ADD COLUMN square_feet   integer
            CHECK (square_feet IS NULL OR square_feet BETWEEN 1 AND 1000000),
        ADD COLUMN bedrooms      smallint CHECK (bedrooms IS NULL OR bedrooms BETWEEN 0 AND 20),
        ADD COLUMN bathrooms     numeric(3, 1)
            CHECK (bathrooms IS NULL OR (bathrooms BETWEEN 0 AND 20
                   AND bathrooms * 2 = trunc(bathrooms * 2))),
        ADD COLUMN lot_length_ft numeric(6, 1) CHECK (lot_length_ft IS NULL OR lot_length_ft > 0),
        ADD COLUMN lot_width_ft  numeric(6, 1) CHECK (lot_width_ft IS NULL OR lot_width_ft > 0);

    CREATE TABLE inventory.space_status (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        space_id    uuid NOT NULL REFERENCES inventory.space (id),
        property_id uuid NOT NULL REFERENCES entity.entity (id),
        track       text NOT NULL CHECK (track IN ('readiness', 'classification')),
        status      text NOT NULL CHECK (btrim(status) <> '' AND length(status) <= 80),
        during      daterange NOT NULL CHECK (NOT isempty(during)),
        note        text,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor(),
        CONSTRAINT space_status_one_at_a_time
            EXCLUDE USING gist (space_id WITH =, track WITH =, during WITH &&)
    );
    CREATE FUNCTION inventory.space_status_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM inventory.space s WHERE s.id = NEW.space_id
                          AND s.property_id = NEW.property_id) THEN
            RAISE EXCEPTION 'a site status belongs to the site''s own property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER space_status_fits BEFORE INSERT OR UPDATE ON inventory.space_status
        FOR EACH ROW EXECUTE FUNCTION inventory.space_status_fits();

    -- Equipment: the rest of the appliances, and their color -------------------------------
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'microwave';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'garbage_disposal';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'smoke_detector';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'carbon_monoxide_detector';
    ALTER TABLE inventory.equipment
        ADD COLUMN color text CHECK (color IS NULL OR btrim(color) <> ''),
        ADD COLUMN source_ref text;

    -- Color labels ---------------------------------------------------------------------------
    CREATE TABLE governance.label (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        name        text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 80),
        hex         text NOT NULL CHECK (hex ~ '^#[0-9A-F]{6}$'),
        source_ref  text,
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor(),
        retired_at  timestamptz
    );
    CREATE UNIQUE INDEX label_name ON governance.label (entity_id, lower(name), hex)
        WHERE retired_at IS NULL;

    CREATE TABLE governance.label_assignment (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        label_id     uuid NOT NULL REFERENCES governance.label (id),
        record_type  text NOT NULL CHECK (record_type IN ('space', 'agreement', 'party',
                         'vendor', 'property', 'home')),
        record_id    uuid NOT NULL,
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        assigned_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        assigned_by  text DEFAULT governance.current_actor(),
        removed_at   timestamptz,
        removed_by   text
    );
    CREATE UNIQUE INDEX label_assignment_current
        ON governance.label_assignment (record_type, record_id, label_id) WHERE removed_at IS NULL;
    CREATE INDEX label_assignment_property ON governance.label_assignment (property_id, record_type)
        WHERE removed_at IS NULL;

    -- Custom fields --------------------------------------------------------------------------
    CREATE TABLE governance.field_definition (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id    uuid NOT NULL REFERENCES entity.entity (id),
        record_type  text NOT NULL CHECK (record_type IN ('property', 'space', 'space_category',
                         'home', 'party', 'agreement', 'vendor', 'equipment', 'prospect')),
        key          text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]*$' AND length(key) <= 80),
        label        text NOT NULL CHECK (btrim(label) <> '' AND length(label) <= 120),
        data_type    text NOT NULL CHECK (data_type IN ('text', 'number', 'date', 'yes_no',
                         'choice', 'choices', 'file')),
        choices      text[],
        section      text NOT NULL DEFAULT 'More Details' CHECK (btrim(section) <> ''),
        position     smallint NOT NULL DEFAULT 0,
        source_ref   text,
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor(),
        retired_at   timestamptz,
        UNIQUE (entity_id, record_type, key)
    );

    CREATE TABLE governance.field_value (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        definition_id  uuid NOT NULL REFERENCES governance.field_definition (id),
        record_id      uuid NOT NULL,
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        value_text     text,
        value_number   numeric,
        value_date     date,
        value_bool     boolean,
        value_choices  text[],
        document_id    uuid REFERENCES governance.document (id),
        file_name      text,
        recorded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by    text DEFAULT governance.current_actor(),
        superseded_at  timestamptz,
        CHECK (num_nonnulls(value_text, value_number, value_date, value_bool, value_choices,
                            document_id, file_name) = 1
               OR (document_id IS NOT NULL AND file_name IS NOT NULL
                   AND num_nonnulls(value_text, value_number, value_date, value_bool,
                                    value_choices) = 0))
    );
    CREATE UNIQUE INDEX field_value_current ON governance.field_value (definition_id, record_id)
        WHERE superseded_at IS NULL;
    CREATE INDEX field_value_record ON governance.field_value (record_id)
        WHERE superseded_at IS NULL;

    -- A value's type matches its definition; superseded values stay as they were.
    CREATE FUNCTION governance.field_value_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        d governance.field_definition;
    BEGIN
        IF TG_OP = 'UPDATE' THEN
            IF OLD.superseded_at IS NOT NULL
               OR (NEW.superseded_at IS NULL)
               OR ROW(NEW.definition_id, NEW.record_id, NEW.property_id, NEW.value_text,
                      NEW.value_number, NEW.value_date, NEW.value_bool, NEW.value_choices,
                      NEW.document_id, NEW.file_name)
                  IS DISTINCT FROM
                  ROW(OLD.definition_id, OLD.record_id, OLD.property_id, OLD.value_text,
                      OLD.value_number, OLD.value_date, OLD.value_bool, OLD.value_choices,
                      OLD.document_id, OLD.file_name) THEN
                RAISE EXCEPTION 'a field value is superseded by a new one, never changed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END IF;
        SELECT * INTO d FROM governance.field_definition WHERE id = NEW.definition_id;
        IF d.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'field % is retired', d.key USING ERRCODE = 'check_violation';
        END IF;
        IF (d.data_type IN ('text', 'choice') AND NEW.value_text IS NULL)
           OR (d.data_type = 'number' AND NEW.value_number IS NULL)
           OR (d.data_type = 'date' AND NEW.value_date IS NULL)
           OR (d.data_type = 'yes_no' AND NEW.value_bool IS NULL)
           OR (d.data_type = 'choices' AND NEW.value_choices IS NULL)
           OR (d.data_type = 'file' AND NEW.document_id IS NULL AND NEW.file_name IS NULL) THEN
            RAISE EXCEPTION 'field % holds a % value', d.key, d.data_type
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER field_value_fits BEFORE INSERT OR UPDATE ON governance.field_value
        FOR EACH ROW EXECUTE FUNCTION governance.field_value_fits();

    -- Never deleted; every change audited ----------------------------------------------------
    CREATE TRIGGER home_room_refuse_delete BEFORE DELETE ON inventory.home_room
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER home_finish_refuse_delete BEFORE DELETE ON inventory.home_finish
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER home_status_refuse_delete BEFORE DELETE ON inventory.home_status
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER space_status_refuse_delete BEFORE DELETE ON inventory.space_status
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER label_refuse_delete BEFORE DELETE ON governance.label
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER label_assignment_refuse_delete BEFORE DELETE ON governance.label_assignment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER field_definition_refuse_delete BEFORE DELETE ON governance.field_definition
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER field_value_refuse_delete BEFORE DELETE ON governance.field_value
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER home_room_audit AFTER INSERT OR UPDATE ON inventory.home_room
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER home_finish_audit AFTER INSERT OR UPDATE ON inventory.home_finish
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER home_status_audit AFTER INSERT OR UPDATE ON inventory.home_status
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER space_status_audit AFTER INSERT OR UPDATE ON inventory.space_status
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER label_audit AFTER INSERT OR UPDATE ON governance.label
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER label_assignment_audit AFTER INSERT OR UPDATE ON governance.label_assignment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER field_definition_audit AFTER INSERT OR UPDATE ON governance.field_definition
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER field_value_audit AFTER INSERT OR UPDATE ON governance.field_value
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Who may read and write -----------------------------------------------------------------
    GRANT SELECT, INSERT, UPDATE ON inventory.home_room, inventory.home_finish,
        inventory.home_status, inventory.space_status TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON governance.label, governance.label_assignment,
        governance.field_definition, governance.field_value TO upp_app;
    GRANT SELECT ON inventory.home_room, inventory.home_finish, inventory.home_status,
        inventory.space_status, governance.label, governance.label_assignment,
        governance.field_definition, governance.field_value TO upp_ledger_writer;

    ALTER TABLE inventory.home_room ENABLE ROW LEVEL SECURITY;
    CREATE POLICY home_room_team ON inventory.home_room TO upp_app
        USING (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id))
        WITH CHECK (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id));
    ALTER TABLE inventory.home_finish ENABLE ROW LEVEL SECURITY;
    CREATE POLICY home_finish_team ON inventory.home_finish TO upp_app
        USING (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id))
        WITH CHECK (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id));
    ALTER TABLE inventory.home_status ENABLE ROW LEVEL SECURITY;
    CREATE POLICY home_status_team ON inventory.home_status TO upp_app
        USING (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id))
        WITH CHECK (EXISTS (SELECT 1 FROM inventory.home h WHERE h.id = home_id));
    ALTER TABLE inventory.space_status ENABLE ROW LEVEL SECURITY;
    CREATE POLICY space_status_team ON inventory.space_status TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE governance.label ENABLE ROW LEVEL SECURITY;
    CREATE POLICY label_team ON governance.label TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE governance.label_assignment ENABLE ROW LEVEL SECURITY;
    CREATE POLICY label_assignment_team ON governance.label_assignment TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE governance.field_definition ENABLE ROW LEVEL SECURITY;
    CREATE POLICY field_definition_team ON governance.field_definition TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE governance.field_value ENABLE ROW LEVEL SECURITY;
    CREATE POLICY field_value_team ON governance.field_value TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY home_room_writer ON inventory.home_room TO upp_ledger_writer USING (true);
    CREATE POLICY home_finish_writer ON inventory.home_finish TO upp_ledger_writer USING (true);
    CREATE POLICY home_status_writer ON inventory.home_status TO upp_ledger_writer USING (true);
    CREATE POLICY space_status_writer ON inventory.space_status TO upp_ledger_writer USING (true);
    CREATE POLICY label_writer ON governance.label TO upp_ledger_writer USING (true);
    CREATE POLICY label_assignment_writer ON governance.label_assignment TO upp_ledger_writer
        USING (true);
    CREATE POLICY field_definition_writer ON governance.field_definition TO upp_ledger_writer
        USING (true);
    CREATE POLICY field_value_writer ON governance.field_value TO upp_ledger_writer USING (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
