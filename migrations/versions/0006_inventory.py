"""Inventory: properties, one tree of spaces, categories for selling, homes as assets
placed on lots, and one availability calendar enforced by an exclusion constraint.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-04
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Properties ----------------------------------------------------------------------

    CREATE TYPE inventory.asset_class AS ENUM (
        'manufactured_housing', 'multifamily', 'mixed_use', 'hospitality'
    );

    CREATE TABLE inventory.property_profile (
        entity_id            uuid PRIMARY KEY REFERENCES entity.entity (id),
        primary_asset_class  inventory.asset_class NOT NULL,
        address_line1        text NOT NULL CHECK (btrim(address_line1) <> ''),
        address_line2        text,
        locality             text NOT NULL CHECK (btrim(locality) <> ''),
        region               text NOT NULL CHECK (btrim(region) <> ''),
        postal_code          text NOT NULL CHECK (btrim(postal_code) <> ''),
        country              char(2) NOT NULL DEFAULT 'US' CHECK (country ~ '^[A-Z]{2}$'),
        jurisdiction         text NOT NULL CHECK (btrim(jurisdiction) <> ''),
        time_zone            text NOT NULL,
        created_at           timestamptz NOT NULL DEFAULT clock_timestamp()
    );

    CREATE FUNCTION inventory.check_property_profile() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (SELECT kind FROM entity.entity WHERE id = NEW.entity_id) <> 'property' THEN
            RAISE EXCEPTION 'a property profile belongs to an entity of kind property'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = NEW.time_zone) THEN
            RAISE EXCEPTION 'unknown time zone %', NEW.time_zone
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER property_profile_check
        BEFORE INSERT OR UPDATE ON inventory.property_profile
        FOR EACH ROW EXECUTE FUNCTION inventory.check_property_profile();

    -- Categories and spaces --------------------------------------------------------------

    CREATE TYPE inventory.occupancy_mode AS ENUM (
        'long_term_lease', 'lot_lease', 'seasonal', 'nightly', 'commercial', 'event'
    );

    CREATE TYPE inventory.space_type AS ENUM (
        -- structure
        'building', 'phase', 'section', 'floor',
        -- rentable
        'lot', 'apartment', 'home', 'retail_suite', 'office_suite', 'rv_site',
        'hotel_room', 'cottage', 'event_space', 'amenity'
    );

    CREATE FUNCTION inventory.is_rentable(t inventory.space_type) RETURNS boolean
    LANGUAGE sql IMMUTABLE AS $$
        SELECT t NOT IN ('building', 'phase', 'section', 'floor')
    $$;

    CREATE TABLE inventory.space_category (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        code        text NOT NULL CHECK (code ~ '^[A-Z0-9][A-Z0-9_-]{0,15}$'),
        name        text NOT NULL CHECK (btrim(name) <> ''),
        retired_at  timestamptz,
        UNIQUE (property_id, code),
        UNIQUE (id, property_id)
    );

    COMMENT ON TABLE inventory.space_category IS
        'What is sold: a room type, floor plan, lot class or suite type. Rates and '
        'availability are calculated here; occupancy is recorded on the space.';

    CREATE TABLE inventory.space (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        parent_id        uuid,
        space_type       inventory.space_type NOT NULL,
        code             text NOT NULL CHECK (btrim(code) <> ''),
        name             text,
        category_id      uuid,
        occupancy_modes  inventory.occupancy_mode[] NOT NULL DEFAULT '{}',
        retired_at       timestamptz,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (property_id, code),
        UNIQUE (id, property_id),
        -- Parent and category must belong to the same property.
        FOREIGN KEY (parent_id, property_id) REFERENCES inventory.space (id, property_id),
        FOREIGN KEY (category_id, property_id)
            REFERENCES inventory.space_category (id, property_id),
        CONSTRAINT space_rentable_has_category_and_modes CHECK (
            NOT inventory.is_rentable(space_type)
            OR (category_id IS NOT NULL AND cardinality(occupancy_modes) > 0)),
        CONSTRAINT space_structure_not_sold CHECK (
            inventory.is_rentable(space_type)
            OR (category_id IS NULL AND cardinality(occupancy_modes) = 0)),
        CONSTRAINT space_not_own_parent CHECK (parent_id IS DISTINCT FROM id)
    );
    CREATE INDEX space_parent ON inventory.space (parent_id);

    COMMENT ON TABLE inventory.space IS
        'Everything rentable and the structure that holds it, as one tree per property. '
        'Retired, never deleted.';

    CREATE FUNCTION inventory.check_space_tree() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.parent_id IS NOT NULL AND EXISTS (
            WITH RECURSIVE up (id, parent_id) AS (
                SELECT id, parent_id FROM inventory.space WHERE id = NEW.parent_id
                UNION
                SELECT s.id, s.parent_id FROM inventory.space s JOIN up ON s.id = up.parent_id
            )
            SELECT 1 FROM up WHERE id = NEW.id
        ) THEN
            RAISE EXCEPTION 'space % cannot be placed inside itself', NEW.code
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER space_tree_check
        BEFORE INSERT OR UPDATE OF parent_id ON inventory.space
        FOR EACH ROW EXECUTE FUNCTION inventory.check_space_tree();
    CREATE TRIGGER space_refuse_delete
        BEFORE DELETE ON inventory.space
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set retired_at instead.');

    -- Homes ----------------------------------------------------------------------------------

    CREATE TABLE inventory.home (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        serial_number    text NOT NULL UNIQUE CHECK (btrim(serial_number) <> ''),
        hud_labels       text[] NOT NULL DEFAULT '{}',
        manufacturer     text,
        model_year       integer CHECK (model_year BETWEEN 1900 AND 2200),
        title_number     text,
        title_state      char(2) CHECK (title_state ~ '^[A-Z]{2}$'),
        owner_party_id   uuid REFERENCES identity.party (id),
        owner_entity_id  uuid REFERENCES entity.entity (id),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT home_one_owner CHECK (num_nonnulls(owner_party_id, owner_entity_id) <= 1)
    );

    COMMENT ON TABLE inventory.home IS
        'A manufactured home: an asset with a serial number, HUD labels, a title and an owner. '
        'It can move, so it is placed on a lot rather than being the lot.';

    CREATE TABLE inventory.home_placement (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        home_id   uuid NOT NULL REFERENCES inventory.home (id),
        lot_id    uuid NOT NULL REFERENCES inventory.space (id),
        valid     daterange NOT NULL CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        CONSTRAINT home_in_one_place EXCLUDE USING gist (home_id WITH =, valid WITH &&),
        CONSTRAINT lot_holds_one_home EXCLUDE USING gist (lot_id WITH =, valid WITH &&)
    );

    CREATE FUNCTION inventory.check_home_placement() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (SELECT space_type FROM inventory.space WHERE id = NEW.lot_id) <> 'lot' THEN
            RAISE EXCEPTION 'a home is placed on a lot' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER home_placement_check
        BEFORE INSERT OR UPDATE ON inventory.home_placement
        FOR EACH ROW EXECUTE FUNCTION inventory.check_home_placement();
    CREATE TRIGGER home_placement_refuse_delete
        BEFORE DELETE ON inventory.home_placement
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');

    -- One availability calendar ------------------------------------------------------------

    CREATE TYPE inventory.claim_reason AS ENUM (
        'lease', 'lot_lease', 'commercial_lease', 'reservation', 'seasonal_stay',
        'event_booking', 'owner_use', 'out_of_order', 'hold'
    );

    -- The occupancy modes a claim of each reason needs the space to permit. Owner use,
    -- out of order and holds fit any rentable space.
    CREATE FUNCTION inventory.modes_for(r inventory.claim_reason)
    RETURNS inventory.occupancy_mode[] LANGUAGE sql IMMUTABLE AS $$
        SELECT CASE r
            WHEN 'lease'            THEN ARRAY['long_term_lease']::inventory.occupancy_mode[]
            WHEN 'lot_lease'        THEN ARRAY['lot_lease']::inventory.occupancy_mode[]
            WHEN 'commercial_lease' THEN ARRAY['commercial']::inventory.occupancy_mode[]
            WHEN 'reservation'      THEN ARRAY['nightly']::inventory.occupancy_mode[]
            WHEN 'seasonal_stay'    THEN ARRAY['seasonal']::inventory.occupancy_mode[]
            WHEN 'event_booking'    THEN ARRAY['event']::inventory.occupancy_mode[]
            ELSE NULL
        END
    $$;

    CREATE TABLE inventory.occupancy_claim (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        space_id      uuid NOT NULL REFERENCES inventory.space (id),
        during        tstzrange NOT NULL CHECK (NOT isempty(during) AND NOT lower_inf(during)),
        reason        inventory.claim_reason NOT NULL,
        agreement_id  uuid,  -- references agreement.agreement once that domain is built
        note          text,
        released_at   timestamptz,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor(),
        CONSTRAINT occupancy_claim_no_double_booking
            EXCLUDE USING gist (space_id WITH =, during WITH &&) WHERE (released_at IS NULL)
    );
    CREATE INDEX occupancy_claim_during ON inventory.occupancy_claim USING gist (during);

    COMMENT ON TABLE inventory.occupancy_claim IS
        'Every hold on a space for a period: lease, reservation, seasonal stay, owner use, '
        'out of order. Two live claims on one space can never overlap. Released, not deleted.';

    CREATE FUNCTION inventory.check_claim() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        s inventory.space%ROWTYPE;
        needed inventory.occupancy_mode[];
    BEGIN
        SELECT * INTO s FROM inventory.space WHERE id = NEW.space_id;
        IF NOT inventory.is_rentable(s.space_type) THEN
            RAISE EXCEPTION '% % is not rentable', s.space_type, s.code
                USING ERRCODE = 'check_violation';
        END IF;
        IF s.retired_at IS NOT NULL AND NEW.released_at IS NULL THEN
            RAISE EXCEPTION 'space % is retired', s.code USING ERRCODE = 'check_violation';
        END IF;
        needed := inventory.modes_for(NEW.reason);
        IF needed IS NOT NULL AND NOT (s.occupancy_modes && needed) THEN
            RAISE EXCEPTION 'space % does not permit % (permits %)',
                s.code, NEW.reason, s.occupancy_modes
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER occupancy_claim_check
        BEFORE INSERT OR UPDATE OF space_id, reason, during ON inventory.occupancy_claim
        FOR EACH ROW EXECUTE FUNCTION inventory.check_claim();
    CREATE TRIGGER occupancy_claim_refuse_delete
        BEFORE DELETE ON inventory.occupancy_claim
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set released_at instead.');

    -- Spaces of a category free for the whole of a period.
    CREATE FUNCTION inventory.available_spaces(p_category uuid, p_during tstzrange)
    RETURNS SETOF inventory.space LANGUAGE sql STABLE AS $$
        SELECT s.* FROM inventory.space s
         WHERE s.category_id = p_category AND s.retired_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM inventory.occupancy_claim c
                            WHERE c.space_id = s.id AND c.released_at IS NULL
                              AND c.during && p_during)
         ORDER BY s.code
    $$;

    GRANT USAGE ON SCHEMA inventory TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA inventory TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
