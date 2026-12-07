"""Home site walks (decision 0023).

A walk goes route by route: a street (a section of the asset's space tree) or, where no
streets are on file, a run of twenty home sites in site-number order. The home sites of a
walk are fixed when it starts, so the walk is dated and the next one starts where it left
off. Each home site is given every check on the asset's walk checklist, marked OK or given a
note with its photo. A note goes to the office or becomes a service request with its clock.

- service.walk_check: the asset's checklist; six checks for manufactured housing by default,
  editable per asset. A check retired after a walk began still belongs to that walk.
- service.walk and service.walk_site: the walk and its home sites. Only completed_at may
  change, once.
- service.walk_mark: append-only; the latest mark of a check at a home site stands.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-07
"""

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE service.walk_check (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        position     integer NOT NULL CHECK (position > 0),
        label        text NOT NULL CHECK (btrim(label) <> '' AND length(label) <= 60),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        retired_at   timestamptz,
        UNIQUE (property_id, label)
    );
    CREATE TRIGGER walk_check_refuse_delete BEFORE DELETE ON service.walk_check
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set retired_at instead.');

    CREATE TABLE service.walk (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        route         text NOT NULL CHECK (btrim(route) <> ''),
        section_id    uuid REFERENCES inventory.space (id),
        started_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        started_by    uuid REFERENCES identity.party (id),
        completed_at  timestamptz CHECK (completed_at IS NULL OR completed_at >= started_at),
        recorded_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX walk_route ON service.walk (property_id, route, started_at DESC);
    -- One walk of a route open at a time: a second start resumes the first.
    CREATE UNIQUE INDEX walk_one_open ON service.walk (property_id, route)
        WHERE completed_at IS NULL;

    CREATE FUNCTION service.walk_only_completes() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a walk is kept' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.completed_at IS NOT NULL
           OR (to_jsonb(NEW) - 'completed_at') <> (to_jsonb(OLD) - 'completed_at') THEN
            RAISE EXCEPTION 'a walk changes only once, when it is completed'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER walk_only_completes BEFORE UPDATE OR DELETE ON service.walk
        FOR EACH ROW EXECUTE FUNCTION service.walk_only_completes();

    CREATE TABLE service.walk_site (
        walk_id   uuid NOT NULL REFERENCES service.walk (id),
        space_id  uuid NOT NULL REFERENCES inventory.space (id),
        position  integer NOT NULL CHECK (position > 0),
        PRIMARY KEY (walk_id, space_id),
        UNIQUE (walk_id, position)
    );
    CREATE TRIGGER walk_site_append_only BEFORE UPDATE OR DELETE ON service.walk_site
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    CREATE TABLE service.walk_mark (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        walk_id     uuid NOT NULL,
        space_id    uuid NOT NULL,
        check_id    uuid NOT NULL REFERENCES service.walk_check (id),
        outcome     text NOT NULL CHECK (outcome IN ('ok', 'note')),
        words       text,
        follow_up   text CHECK (follow_up IN ('request', 'office')),
        issue_id    uuid REFERENCES service.service_issue (id),
        media_type  text CHECK (media_type IN ('image/jpeg', 'image/png', 'image/webp',
                                               'image/heic')),
        photo       bytea CHECK (octet_length(photo) BETWEEN 1 AND 15000000),
        marked_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party    uuid REFERENCES identity.party (id),
        recorded_by text DEFAULT governance.current_actor(),
        FOREIGN KEY (walk_id, space_id) REFERENCES service.walk_site (walk_id, space_id),
        -- OK carries nothing more; a note carries its words, its photo and where it goes.
        CHECK ((outcome = 'ok' AND words IS NULL AND follow_up IS NULL AND issue_id IS NULL
                AND photo IS NULL AND media_type IS NULL)
            OR (outcome = 'note' AND btrim(words) <> '' AND follow_up IS NOT NULL
                AND photo IS NOT NULL AND media_type IS NOT NULL)),
        CHECK ((follow_up = 'request') = (issue_id IS NOT NULL))
    );
    CREATE INDEX walk_mark_walk ON service.walk_mark (walk_id, space_id, check_id, marked_at);
    CREATE TRIGGER walk_mark_append_only BEFORE UPDATE OR DELETE ON service.walk_mark
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- A mark belongs to an open walk, and its check to that walk's asset and checklist.
    CREATE FUNCTION service.walk_mark_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE w service.walk;
    BEGIN
        SELECT * INTO w FROM service.walk WHERE id = NEW.walk_id;
        IF w.completed_at IS NOT NULL THEN
            RAISE EXCEPTION 'this walk is complete' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM service.walk_check c
             WHERE c.id = NEW.check_id AND c.property_id = w.property_id
               AND c.created_at <= w.started_at
               AND (c.retired_at IS NULL OR c.retired_at > w.started_at)) THEN
            RAISE EXCEPTION 'that check is not on this walk''s checklist'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER walk_mark_fits BEFORE INSERT ON service.walk_mark
        FOR EACH ROW EXECUTE FUNCTION service.walk_mark_fits();

    GRANT SELECT, INSERT, UPDATE ON service.walk_check TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON service.walk TO upp_app;
    GRANT SELECT, INSERT ON service.walk_site, service.walk_mark TO upp_app;

    ALTER TABLE service.walk_check ENABLE ROW LEVEL SECURITY;
    CREATE POLICY walk_check_team ON service.walk_check TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE service.walk ENABLE ROW LEVEL SECURITY;
    CREATE POLICY walk_team ON service.walk TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE service.walk_site ENABLE ROW LEVEL SECURITY;
    CREATE POLICY walk_site_team ON service.walk_site TO upp_app
        USING (EXISTS (SELECT 1 FROM service.walk w WHERE w.id = walk_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.walk w WHERE w.id = walk_id));
    ALTER TABLE service.walk_mark ENABLE ROW LEVEL SECURITY;
    CREATE POLICY walk_mark_team ON service.walk_mark TO upp_app
        USING (EXISTS (SELECT 1 FROM service.walk w WHERE w.id = walk_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.walk w WHERE w.id = walk_id));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
