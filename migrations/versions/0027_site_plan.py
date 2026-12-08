"""The property's site plan, with every home site placed on it (decision 0029).

A property's surveyed plat or site plan is filed as an image (PNG or JPEG). Each home site,
unit or space is placed on it once, as a point in fractions of the image's width and height,
so the plan can show every site where it really is, coloured by its status. A new plan
supersedes the old one and the old one is kept; a site moved on the plan is a new placement
and the earlier one is kept.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-08
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE inventory.site_plan (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        title          text NOT NULL CHECK (btrim(title) <> ''),
        media_type     text NOT NULL CHECK (media_type IN ('image/png', 'image/jpeg')),
        content        bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 20971520),
        width          integer NOT NULL CHECK (width BETWEEN 200 AND 20000),
        height         integer NOT NULL CHECK (height BETWEEN 200 AND 20000),
        sha256         bytea NOT NULL CHECK (length(sha256) = 32),
        uploaded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        uploaded_by    text DEFAULT governance.current_actor(),
        superseded_at  timestamptz
    );
    CREATE UNIQUE INDEX site_plan_current ON inventory.site_plan (property_id)
        WHERE superseded_at IS NULL;
    COMMENT ON TABLE inventory.site_plan IS
        'A property''s plat or site plan as an image. One is current; a new one supersedes '
        'the old, which is kept.';

    CREATE FUNCTION inventory.site_plan_kept() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.superseded_at IS NOT NULL
           OR NEW.content IS DISTINCT FROM OLD.content OR NEW.property_id <> OLD.property_id
           OR NEW.sha256 <> OLD.sha256 OR NEW.superseded_at IS NULL THEN
            RAISE EXCEPTION 'a site plan changes only by being superseded, once'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER site_plan_kept BEFORE UPDATE ON inventory.site_plan
        FOR EACH ROW EXECUTE FUNCTION inventory.site_plan_kept();
    CREATE TRIGGER site_plan_refuse_delete BEFORE DELETE ON inventory.site_plan
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Supersede the plan instead.');
    CREATE TRIGGER site_plan_audit AFTER INSERT OR UPDATE ON inventory.site_plan
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE inventory.space_position (
        id         uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        plan_id    uuid NOT NULL REFERENCES inventory.site_plan (id),
        space_id   uuid NOT NULL REFERENCES inventory.space (id),
        x          numeric(6, 5) NOT NULL CHECK (x BETWEEN 0 AND 1),
        y          numeric(6, 5) NOT NULL CHECK (y BETWEEN 0 AND 1),
        placed_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        placed_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX space_position_plan ON inventory.space_position (plan_id, space_id, placed_at);

    CREATE FUNCTION inventory.space_position_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM inventory.site_plan p JOIN inventory.space s
                         ON s.property_id = p.property_id
                        WHERE p.id = NEW.plan_id AND s.id = NEW.space_id) THEN
            RAISE EXCEPTION 'a site is placed on its own property''s plan'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER space_position_fits BEFORE INSERT ON inventory.space_position
        FOR EACH ROW EXECUTE FUNCTION inventory.space_position_fits();
    CREATE TRIGGER space_position_append_only BEFORE UPDATE OR DELETE ON inventory.space_position
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER space_position_audit AFTER INSERT ON inventory.space_position
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE VIEW inventory.space_position_current WITH (security_invoker = true) AS
        SELECT DISTINCT ON (plan_id, space_id) plan_id, space_id, x, y, placed_at, placed_by
          FROM inventory.space_position
         ORDER BY plan_id, space_id, placed_at DESC, id DESC;

    GRANT SELECT, INSERT, UPDATE ON inventory.site_plan TO upp_app;
    GRANT SELECT, INSERT ON inventory.space_position TO upp_app;
    GRANT SELECT ON inventory.space_position_current TO upp_app;
    ALTER TABLE inventory.site_plan ENABLE ROW LEVEL SECURITY;
    ALTER TABLE inventory.space_position ENABLE ROW LEVEL SECURITY;
    CREATE POLICY site_plan_team ON inventory.site_plan TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY space_position_team ON inventory.space_position TO upp_app
        USING (EXISTS (SELECT 1 FROM inventory.site_plan p WHERE p.id = plan_id))
        WITH CHECK (EXISTS (SELECT 1 FROM inventory.site_plan p WHERE p.id = plan_id));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
