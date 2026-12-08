"""Room dimensions on every unit type (decision 0037).

A unit type (inventory.space_category) is the floor plan its units share. Each type now
carries its bedrooms and bathrooms and the rooms of the plan, each with its length and
width in feet, so the unit type screen shows every room's dimensions and the plan's area.
A room is taken out of the plan, never deleted.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-08
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE inventory.space_category
        ADD COLUMN bedrooms  smallint CHECK (bedrooms IS NULL OR bedrooms BETWEEN 0 AND 20),
        ADD COLUMN bathrooms numeric(3, 1)
            CHECK (bathrooms IS NULL OR (bathrooms BETWEEN 0 AND 20
                   AND bathrooms * 2 = trunc(bathrooms * 2))),
        ADD COLUMN description text CHECK (description IS NULL OR length(description) <= 600);

    CREATE TABLE inventory.category_room (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        category_id  uuid NOT NULL,
        property_id  uuid NOT NULL,
        name         text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 60),
        kind         text NOT NULL CHECK (kind IN ('bedroom', 'bathroom', 'kitchen', 'living',
                         'dining', 'laundry', 'utility', 'storage', 'porch', 'other')),
        length_ft    numeric(5, 2) NOT NULL CHECK (length_ft > 0 AND length_ft <= 200),
        width_ft     numeric(5, 2) NOT NULL CHECK (width_ft > 0 AND width_ft <= 200),
        area_sqft    numeric(8, 1) GENERATED ALWAYS AS (round(length_ft * width_ft, 1)) STORED,
        position     smallint NOT NULL DEFAULT 0,
        added_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by     text DEFAULT governance.current_actor(),
        removed_at   timestamptz,
        FOREIGN KEY (category_id, property_id)
            REFERENCES inventory.space_category (id, property_id)
    );
    CREATE INDEX category_room_plan ON inventory.category_room (category_id, position)
        WHERE removed_at IS NULL;
    CREATE TRIGGER category_room_audit AFTER INSERT OR UPDATE ON inventory.category_room
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT UPDATE (bedrooms, bathrooms, description) ON inventory.space_category TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON inventory.category_room TO upp_app;
    GRANT SELECT ON inventory.category_room TO upp_ledger_writer;

    ALTER TABLE inventory.category_room ENABLE ROW LEVEL SECURITY;
    CREATE POLICY category_room_team ON inventory.category_room TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY category_room_writer ON inventory.category_room TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
