"""The move-in punch list, item by item (decision 0024).

service.inspection has counted a punch list's items since decision 0008; keys are refused
until it is 100% complete. Field mode works the list item by item, so each item is now a
row, grouped by area, and each item marked done (or reopened) is an append-only mark that
can carry its photo. The latest mark of an item stands.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-07
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE service.punch_item (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        inspection_id  uuid NOT NULL REFERENCES service.inspection (id),
        position       integer NOT NULL CHECK (position > 0),
        area           text NOT NULL CHECK (btrim(area) <> ''),
        label          text NOT NULL CHECK (btrim(label) <> ''),
        UNIQUE (inspection_id, position)
    );
    CREATE TRIGGER punch_item_append_only BEFORE UPDATE OR DELETE ON service.punch_item
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    CREATE TABLE service.punch_mark (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        item_id     uuid NOT NULL REFERENCES service.punch_item (id),
        done        boolean NOT NULL,
        media_type  text CHECK (media_type IN ('image/jpeg', 'image/png', 'image/webp',
                                               'image/heic')),
        photo       bytea CHECK (octet_length(photo) BETWEEN 1 AND 15000000),
        marked_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party    uuid REFERENCES identity.party (id),
        recorded_by text DEFAULT governance.current_actor(),
        CHECK ((photo IS NULL) = (media_type IS NULL))
    );
    CREATE INDEX punch_mark_item ON service.punch_mark (item_id, marked_at);
    CREATE TRIGGER punch_mark_append_only BEFORE UPDATE OR DELETE ON service.punch_mark
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- A completed punch list is closed: its items stand as they were when it was completed.
    CREATE FUNCTION service.punch_mark_open() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM service.punch_item p JOIN service.inspection i
                     ON i.id = p.inspection_id
                    WHERE p.id = NEW.item_id AND i.completed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'this punch list is complete' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER punch_mark_open BEFORE INSERT ON service.punch_mark
        FOR EACH ROW EXECUTE FUNCTION service.punch_mark_open();

    GRANT SELECT, INSERT ON service.punch_item, service.punch_mark TO upp_app;
    ALTER TABLE service.punch_item ENABLE ROW LEVEL SECURITY;
    CREATE POLICY punch_item_team ON service.punch_item TO upp_app
        USING (EXISTS (SELECT 1 FROM service.inspection i WHERE i.id = inspection_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.inspection i WHERE i.id = inspection_id));
    ALTER TABLE service.punch_mark ENABLE ROW LEVEL SECURITY;
    CREATE POLICY punch_mark_team ON service.punch_mark TO upp_app
        USING (EXISTS (SELECT 1 FROM service.punch_item p WHERE p.id = item_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.punch_item p WHERE p.id = item_id));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
