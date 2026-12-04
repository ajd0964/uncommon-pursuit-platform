"""Entity register: entities, user-set shortcodes with permanent history, ownership.

Rules enforced here, in the database, so no writer can bypass them:
- A shortcode is 1 to 4 characters, upper-case letters and digits, beginning with a letter.
  The database refuses anything else; the application upper-cases what a user types.
- A shortcode is never reused: every code ever assigned is kept in
  entity.shortcode_assignment, whose primary key is the code itself. Not by another entity,
  not by the same entity, not after dissolution.
- A shortcode may be changed; the old assignment is retired with its time, actor and
  reason, and a reason is required.
- Entities, shortcode assignments and ownership rows are never deleted.
- Ownership is effective-dated; one parent-child pair cannot overlap itself, the
  percentages held in a child never exceed 100 on any date, and no entity owns itself
  directly or through others.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE DOMAIN entity.shortcode AS text
        CHECK (VALUE ~ '^[A-Z][A-Z0-9]{0,3}$');

    CREATE TYPE entity.entity_kind AS ENUM (
        'enterprise', 'fund', 'spe', 'management_company', 'property', 'individual', 'other'
    );

    CREATE TABLE entity.entity (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        shortcode     entity.shortcode NOT NULL,
        legal_name    text NOT NULL CHECK (btrim(legal_name) <> ''),
        display_name  text,
        kind          entity.entity_kind NOT NULL,
        formed_on     date,
        dissolved_on  date,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT entity_shortcode_in_force_unique UNIQUE (shortcode),
        CONSTRAINT entity_dissolved_after_formed
            CHECK (dissolved_on IS NULL OR formed_on IS NULL OR dissolved_on >= formed_on)
    );

    COMMENT ON TABLE entity.entity IS
        'Every enterprise, fund, SPE, management company, property and individual that owns, '
        'manages, employs or contracts. Dissolved, never deleted.';

    CREATE TABLE entity.shortcode_assignment (
        shortcode    entity.shortcode PRIMARY KEY,
        entity_id    uuid NOT NULL REFERENCES entity.entity (id),
        assigned_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        assigned_by  text,
        reason       text NOT NULL CHECK (btrim(reason) <> ''),
        retired_at   timestamptz,
        retired_by   text,
        CONSTRAINT shortcode_assignment_retired_after_assigned
            CHECK (retired_at IS NULL OR retired_at >= assigned_at)
    );

    COMMENT ON TABLE entity.shortcode_assignment IS
        'Every shortcode ever assigned. The primary key on the code is what makes a code '
        'impossible to reuse. Rows are never deleted; only retired_at/retired_by are set, once.';

    CREATE UNIQUE INDEX shortcode_assignment_one_in_force
        ON entity.shortcode_assignment (entity_id) WHERE retired_at IS NULL;
    CREATE INDEX shortcode_assignment_entity ON entity.shortcode_assignment (entity_id);

    CREATE FUNCTION entity.record_shortcode() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        prior  entity.shortcode_assignment%ROWTYPE;
        why    text;
    BEGIN
        IF TG_OP = 'UPDATE' AND NEW.shortcode = OLD.shortcode THEN
            RETURN NEW;
        END IF;

        SELECT * INTO prior FROM entity.shortcode_assignment WHERE shortcode = NEW.shortcode;
        IF FOUND THEN
            RAISE EXCEPTION 'shortcode % was assigned on % and can never be reused',
                NEW.shortcode, to_char(prior.assigned_at, 'YYYY-MM-DD')
                USING ERRCODE = 'unique_violation',
                      CONSTRAINT = 'shortcode_assignment_pkey',
                      HINT = 'Choose a code that has never been assigned.';
        END IF;

        IF TG_OP = 'INSERT' THEN
            why := coalesce(nullif(current_setting('upp.change_reason', true), ''),
                            'initial assignment');
        ELSE
            why := nullif(btrim(current_setting('upp.change_reason', true)), '');
            IF why IS NULL THEN
                RAISE EXCEPTION 'changing shortcode % to % requires a reason',
                    OLD.shortcode, NEW.shortcode
                    USING ERRCODE = 'check_violation',
                          HINT = 'Set upp.change_reason for the transaction.';
            END IF;
            UPDATE entity.shortcode_assignment
               SET retired_at = clock_timestamp(), retired_by = governance.current_actor()
             WHERE shortcode = OLD.shortcode AND retired_at IS NULL;
        END IF;

        INSERT INTO entity.shortcode_assignment (shortcode, entity_id, assigned_by, reason)
        VALUES (NEW.shortcode, NEW.id, governance.current_actor(), why);
        RETURN NEW;
    END $$;

    CREATE FUNCTION entity.guard_shortcode_assignment() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.retired_at IS NULL
           AND NEW.retired_at IS NOT NULL
           AND (NEW.shortcode, NEW.entity_id, NEW.assigned_at, NEW.assigned_by, NEW.reason)
               IS NOT DISTINCT FROM
               (OLD.shortcode, OLD.entity_id, OLD.assigned_at, OLD.assigned_by, OLD.reason)
        THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'shortcode assignment % is history and cannot be altered', OLD.shortcode
            USING ERRCODE = 'restrict_violation';
    END $$;

    CREATE TRIGGER entity_touch_updated_at
        BEFORE UPDATE ON entity.entity
        FOR EACH ROW EXECUTE FUNCTION governance.touch_updated_at();
    CREATE TRIGGER entity_record_shortcode
        AFTER INSERT OR UPDATE OF shortcode ON entity.entity
        FOR EACH ROW EXECUTE FUNCTION entity.record_shortcode();
    CREATE TRIGGER entity_refuse_delete
        BEFORE DELETE ON entity.entity
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set dissolved_on instead.');

    CREATE TRIGGER shortcode_assignment_guard
        BEFORE UPDATE ON entity.shortcode_assignment
        FOR EACH ROW EXECUTE FUNCTION entity.guard_shortcode_assignment();
    CREATE TRIGGER shortcode_assignment_refuse_delete
        BEFORE DELETE ON entity.shortcode_assignment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Shortcode history is permanent.');

    -- Ownership -------------------------------------------------------------------
    CREATE TABLE entity.ownership (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        parent_id   uuid NOT NULL REFERENCES entity.entity (id),
        child_id    uuid NOT NULL REFERENCES entity.entity (id),
        percentage  numeric(9, 6) NOT NULL CHECK (percentage > 0 AND percentage <= 100),
        valid       daterange NOT NULL
                    CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        note        text,
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor(),
        CONSTRAINT ownership_not_self CHECK (parent_id <> child_id),
        CONSTRAINT ownership_pair_no_overlap
            EXCLUDE USING gist (parent_id WITH =, child_id WITH =, valid WITH &&)
    );
    CREATE INDEX ownership_child ON entity.ownership USING gist (child_id, valid);
    CREATE INDEX ownership_parent ON entity.ownership USING gist (parent_id, valid);

    COMMENT ON TABLE entity.ownership IS
        'Effective-dated ownership. The consolidation tree for a date is read from these rows. '
        'A change of ownership closes one row''s range and opens another; rows are never deleted.';

    -- Checked at commit, so a transfer (close one row, open another) can be written in
    -- either order inside one transaction.
    CREATE FUNCTION entity.check_ownership() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        peak      numeric;
        peak_on   date;
    BEGIN
        -- Held percentages change only where a range starts, so the maximum over any
        -- period is reached at one of those start dates.
        SELECT d, sum(o.percentage) INTO peak_on, peak
          FROM (SELECT DISTINCT lower(valid) AS d FROM entity.ownership
                 WHERE child_id = NEW.child_id AND valid && NEW.valid) starts
          JOIN entity.ownership o ON o.child_id = NEW.child_id AND o.valid @> starts.d
         GROUP BY d
         ORDER BY sum(o.percentage) DESC
         LIMIT 1;
        IF peak > 100 THEN
            RAISE EXCEPTION 'ownership of entity % totals % percent on %',
                NEW.child_id, peak, peak_on
                USING ERRCODE = 'check_violation';
        END IF;

        -- No cycles. Edges are taken over any overlap with the new range, which can only
        -- over-report a cycle, never miss one.
        IF EXISTS (
            WITH RECURSIVE below (id) AS (
                SELECT NEW.child_id
                UNION
                SELECT o.child_id FROM entity.ownership o
                  JOIN below b ON o.parent_id = b.id
                 WHERE o.valid && NEW.valid
            )
            SELECT 1 FROM below WHERE id = NEW.parent_id
        ) THEN
            RAISE EXCEPTION 'entity % would own itself through entity %',
                NEW.parent_id, NEW.child_id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NULL;
    END $$;

    CREATE CONSTRAINT TRIGGER ownership_check
        AFTER INSERT OR UPDATE ON entity.ownership
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION entity.check_ownership();
    CREATE TRIGGER ownership_refuse_delete
        BEFORE DELETE ON entity.ownership
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');

    -- The code in force for an entity at a moment: what a document filed then carries.
    CREATE FUNCTION entity.shortcode_at(p_entity uuid, p_at timestamptz)
    RETURNS entity.shortcode LANGUAGE sql STABLE AS $$
        SELECT shortcode FROM entity.shortcode_assignment
         WHERE entity_id = p_entity
           AND assigned_at <= p_at
           AND (retired_at IS NULL OR retired_at > p_at)
    $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
