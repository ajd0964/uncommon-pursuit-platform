"""Parts inventory (decision 0046).

"Parts are organized for access, not piled for convenience" (D02 v157 §04, The Maintenance
Shop). The stock the maintenance team keeps, where it sits and what it is worth.

- supply.stockroom: the shop, a warehouse, a truck or a closet at a property.
- supply.part: the property's parts catalog: SKU, name, unit, category, maker and part
  number, the vendor it is bought from and the kind of equipment it fits.
- supply.bin: where a part sits in a stockroom, with its minimum, its reorder point and its
  maximum.
- supply.movement: every change in stock, append-only: the opening count, receipts,
  issues to a service request, returns from one, count adjustments and transfers. Each
  carries its cost at the stockroom's weighted average and, where it changes the books,
  the ledger transaction that recorded it. Stock on hand never goes below zero.
- supply.on_hand: quantity, value and average cost by stockroom and part.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-08
"""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Postings from the stockroom carry their own subledger.
    ALTER TYPE ledger.subledger ADD VALUE IF NOT EXISTS 'inventory';

    CREATE SCHEMA supply;
    GRANT USAGE ON SCHEMA supply TO upp_app;

    CREATE TABLE supply.stockroom (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        name         text NOT NULL CHECK (btrim(name) <> ''),
        kind         text NOT NULL DEFAULT 'shop' CHECK (kind IN ('shop', 'warehouse', 'truck',
                                                               'closet')),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor(),
        retired_at   timestamptz,
        retired_why  text,
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    CREATE UNIQUE INDEX stockroom_name ON supply.stockroom (property_id, lower(name))
        WHERE retired_at IS NULL;

    CREATE TABLE supply.part (
        id                   uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id          uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        sku                  text NOT NULL CHECK (sku ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{0,39}$'),
        name                 text NOT NULL CHECK (btrim(name) <> ''),
        unit                 text NOT NULL DEFAULT 'each' CHECK (unit IN (
                                 'each', 'pair', 'box', 'case', 'foot', 'gallon', 'pound',
                                 'roll', 'set')),
        category             text NOT NULL CHECK (category IN (
                                 'hvac', 'filters', 'plumbing', 'electrical', 'appliance',
                                 'hardware', 'paint', 'grounds', 'pool', 'safety', 'janitorial',
                                 'other')),
        make                 text CHECK (make IS NULL OR btrim(make) <> ''),
        part_number          text CHECK (part_number IS NULL OR btrim(part_number) <> ''),
        preferred_vendor_id  uuid REFERENCES service.vendor (id),
        fits_kind            text CHECK (fits_kind IS NULL OR fits_kind ~ '^[a-z][a-z_]*$'),
        created_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by           text DEFAULT governance.current_actor(),
        retired_at           timestamptz,
        retired_why          text,
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    CREATE UNIQUE INDEX part_sku ON supply.part (property_id, lower(sku));
    COMMENT ON COLUMN supply.part.fits_kind IS
        'The kind of equipment the part fits (inventory.equipment_kind as text), if any.';

    CREATE TABLE supply.bin (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        stockroom_id   uuid NOT NULL REFERENCES supply.stockroom (id),
        part_id        uuid NOT NULL REFERENCES supply.part (id),
        label          text CHECK (label IS NULL OR btrim(label) <> ''),
        min_qty        numeric(12, 3) NOT NULL DEFAULT 0 CHECK (min_qty >= 0),
        reorder_point  numeric(12, 3) NOT NULL DEFAULT 0,
        max_qty        numeric(12, 3) NOT NULL DEFAULT 0,
        UNIQUE (stockroom_id, part_id),
        CHECK (reorder_point >= min_qty AND max_qty >= reorder_point)
    );
    COMMENT ON TABLE supply.bin IS
        'Where a part sits in a stockroom. Stock at or below the reorder point is reordered '
        'up to the maximum; below the minimum it is short.';

    CREATE FUNCTION supply.same_property() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (SELECT property_id FROM supply.stockroom WHERE id = NEW.stockroom_id)
           IS DISTINCT FROM (SELECT property_id FROM supply.part WHERE id = NEW.part_id) THEN
            RAISE EXCEPTION 'a part is stocked at its own property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER bin_same_property BEFORE INSERT OR UPDATE ON supply.bin
        FOR EACH ROW EXECUTE FUNCTION supply.same_property();

    -- Movements ---------------------------------------------------------------------------

    CREATE TABLE supply.movement (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        stockroom_id    uuid NOT NULL REFERENCES supply.stockroom (id),
        part_id         uuid NOT NULL REFERENCES supply.part (id),
        kind            text NOT NULL CHECK (kind IN ('opening', 'receipt', 'issue', 'return',
                                                      'adjust', 'transfer_out', 'transfer_in')),
        quantity        numeric(12, 3) NOT NULL CHECK (quantity <> 0),
        unit_cost       numeric(12, 4) NOT NULL CHECK (unit_cost >= 0),
        value           numeric(14, 2) NOT NULL,
        issue_id        uuid REFERENCES service.service_issue (id),
        equipment_id    uuid REFERENCES inventory.equipment (id),
        transfer_id     uuid,
        reason          text,
        transaction_id  bigint,
        at              timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party        uuid REFERENCES identity.party (id),
        recorded_by     text DEFAULT governance.current_actor(),
        CONSTRAINT movement_sign CHECK (
            (kind IN ('opening', 'receipt', 'return', 'transfer_in') AND quantity > 0)
            OR (kind IN ('issue', 'transfer_out') AND quantity < 0)
            OR kind = 'adjust'),
        CONSTRAINT movement_value_sign CHECK (value = 0 OR sign(value) = sign(quantity)),
        CONSTRAINT movement_for_a_request CHECK (
            (kind IN ('issue', 'return')) = (issue_id IS NOT NULL)),
        CONSTRAINT movement_adjust_says_why CHECK (
            kind <> 'adjust' OR length(btrim(coalesce(reason, ''))) >= 3),
        CONSTRAINT movement_transfer_pairs CHECK (
            (kind IN ('transfer_in', 'transfer_out')) = (transfer_id IS NOT NULL))
    );
    CREATE INDEX movement_stock ON supply.movement (stockroom_id, part_id, at);
    CREATE INDEX movement_issue ON supply.movement (issue_id) WHERE issue_id IS NOT NULL;
    CREATE INDEX movement_equipment ON supply.movement (equipment_id)
        WHERE equipment_id IS NOT NULL;

    CREATE FUNCTION supply.movement_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        prop uuid;
        have numeric;
    BEGIN
        SELECT property_id INTO prop FROM supply.stockroom WHERE id = NEW.stockroom_id;
        IF prop IS DISTINCT FROM (SELECT property_id FROM supply.part WHERE id = NEW.part_id)
        THEN
            RAISE EXCEPTION 'a part is stocked at its own property'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.issue_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM service.service_issue i WHERE i.id = NEW.issue_id
               AND i.property_id = prop) THEN
            RAISE EXCEPTION 'parts go to a request at the same property'
                USING ERRCODE = 'check_violation';
        END IF;
        -- One writer per stock line at a time, so on-hand is read and kept in order.
        PERFORM pg_advisory_xact_lock(hashtext(NEW.stockroom_id::text || NEW.part_id::text));
        SELECT coalesce(sum(m.quantity), 0) INTO have FROM supply.movement m
         WHERE m.stockroom_id = NEW.stockroom_id AND m.part_id = NEW.part_id;
        IF have + NEW.quantity < 0 THEN
            RAISE EXCEPTION 'not enough on hand: % in stock', have
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER movement_fits BEFORE INSERT ON supply.movement
        FOR EACH ROW EXECUTE FUNCTION supply.movement_fits();
    CREATE TRIGGER movement_append_only BEFORE UPDATE OR DELETE ON supply.movement
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER movement_audit AFTER INSERT ON supply.movement
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE VIEW supply.on_hand WITH (security_invoker = true) AS
    SELECT m.stockroom_id, m.part_id, sum(m.quantity) AS quantity, sum(m.value) AS value,
           CASE WHEN sum(m.quantity) > 0 THEN round(sum(m.value) / sum(m.quantity), 4)
                ELSE 0 END AS average_cost,
           max(m.at) AS last_moved
      FROM supply.movement m
     GROUP BY m.stockroom_id, m.part_id;

    -- Retiring, auditing, access ---------------------------------------------------------

    CREATE TRIGGER stockroom_refuse_delete BEFORE DELETE ON supply.stockroom
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire it instead.');
    CREATE TRIGGER part_refuse_delete BEFORE DELETE ON supply.part
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the part instead.');
    CREATE TRIGGER bin_refuse_delete BEFORE DELETE ON supply.bin
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete(
            'A bin keeps its history; set its levels to zero instead.');
    CREATE TRIGGER stockroom_audit AFTER INSERT OR UPDATE ON supply.stockroom
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER part_audit AFTER INSERT OR UPDATE ON supply.part
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER bin_audit AFTER INSERT OR UPDATE ON supply.bin
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON supply.stockroom, supply.part, supply.bin TO upp_app;
    GRANT SELECT, INSERT ON supply.movement TO upp_app;
    GRANT SELECT ON supply.on_hand TO upp_app;
    ALTER TABLE supply.stockroom ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.part ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.bin ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.movement ENABLE ROW LEVEL SECURITY;
    CREATE POLICY stockroom_team ON supply.stockroom TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY part_team ON supply.part TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY bin_team ON supply.bin TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.stockroom r WHERE r.id = stockroom_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.stockroom r WHERE r.id = stockroom_id));
    CREATE POLICY movement_team ON supply.movement TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.stockroom r WHERE r.id = stockroom_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.stockroom r WHERE r.id = stockroom_id));
    """
    )
    # Parts Inventory joins the feature catalog (F05.11) and the starting roles that carry it.
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "service.parts")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
