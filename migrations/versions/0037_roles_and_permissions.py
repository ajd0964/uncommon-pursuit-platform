"""Roles and permissions: Enable, View, Add, Edit and Delete on every feature (decision 0040).

Four records.

- `access.feature` is the platform's feature catalog, written from code
  (upp.access.catalog) so that grants can name features. Each feature names the register
  functions it serves and which of View, Add, Edit and Delete mean something for it.
- `access.role` is a role definition: a name, a door (team, resident, guest, owner,
  investor, vendor), a scope (portfolio, district, property, own) and the modules its
  dashboard leads with. Roles are retired, never deleted.
- `access.grant` holds a role's five rights on one feature. Enable is the switch: off, the
  feature is gone for the role and its other rights are kept. Add, Edit and Delete need
  View, and a grant may carry only rights the feature has, on the role's own door.
- `access.assignment` gives a person a role at an entity for a period, ended by closing the
  range.

`access.my_rights()` is the acting person's rights from every role assigned in force,
taken together. `access.can(feature, right)` answers one question and governs who may
change roles and assignments. Row-level security on the records themselves is unchanged
(team scope by governance.team_entities()); roles decide screens and actions.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-08
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA access;
    GRANT USAGE ON SCHEMA access TO upp_app;

    CREATE TABLE access.feature (
        key           text PRIMARY KEY CHECK (key ~ '^[a-z]+\.[a-z_]+$'),
        module        text NOT NULL CHECK (btrim(module) <> ''),
        name          text NOT NULL CHECK (btrim(name) <> ''),
        door          text NOT NULL CHECK (door IN ('team', 'resident', 'guest', 'owner',
                          'investor', 'vendor')),
        functions     text[] NOT NULL CHECK (cardinality(functions) > 0),
        status        text NOT NULL CHECK (status IN ('live', 'partial', 'planned')),
        actions       text NOT NULL CHECK (actions ~ '^V?A?E?D?$' AND actions LIKE 'V%'),
        delete_means  text,
        route         text CHECK (route IS NULL OR route ~ '^/'),
        position      integer NOT NULL,
        removed_at    timestamptz,
        CHECK ((delete_means IS NOT NULL) <= (actions LIKE '%D'))
    );
    COMMENT ON TABLE access.feature IS
        'Every feature and function of the platform, written from upp.access.catalog. '
        'Grants name these. A feature gone from the code is marked removed, never deleted.';

    CREATE TABLE access.role (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        key             text NOT NULL UNIQUE CHECK (key ~ '^[a-z][a-z0-9_]{1,39}$'),
        name            text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 60),
        door            text NOT NULL CHECK (door IN ('team', 'resident', 'guest', 'owner',
                            'investor', 'vendor')),
        scope           text NOT NULL CHECK (scope IN ('portfolio', 'district', 'property',
                            'own')),
        summary         text CHECK (summary IS NULL OR length(summary) <= 300),
        focus           text[] NOT NULL DEFAULT '{}',
        seeded          boolean NOT NULL DEFAULT false,
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        updated_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        retired_at      timestamptz,
        retired_reason  text CHECK (retired_reason IS NULL OR btrim(retired_reason) <> ''),
        CHECK ((retired_at IS NULL) = (retired_reason IS NULL)),
        CHECK (door = 'team' OR scope = 'own')
    );
    CREATE UNIQUE INDEX role_name_active ON access.role (lower(name)) WHERE retired_at IS NULL;
    COMMENT ON TABLE access.role IS
        'A role definition. Screens, the rail and dashboards read only its grants. '
        'Retired with a reason, never deleted.';

    CREATE TABLE access.grant (
        id           uuid NOT NULL UNIQUE DEFAULT governance.uuid_v7(),
        role_id      uuid NOT NULL REFERENCES access.role (id),
        feature_key  text NOT NULL REFERENCES access.feature (key),
        enabled      boolean NOT NULL DEFAULT true,
        can_view     boolean NOT NULL DEFAULT false,
        can_add      boolean NOT NULL DEFAULT false,
        can_edit     boolean NOT NULL DEFAULT false,
        can_delete   boolean NOT NULL DEFAULT false,
        updated_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by   text DEFAULT governance.current_actor(),
        PRIMARY KEY (role_id, feature_key),
        CHECK (can_view OR NOT (can_add OR can_edit OR can_delete))
    );
    COMMENT ON TABLE access.grant IS
        'A role''s Enable, View, Add, Edit and Delete on one feature. Enable off hides the '
        'feature and keeps the rest. Delete means the record''s own retire, withdraw, cancel '
        'or reverse: nothing on the platform is erased.';

    -- A grant carries only rights its feature has, on the role's own door.
    CREATE FUNCTION access.grant_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        f access.feature;
        r access.role;
    BEGIN
        SELECT * INTO f FROM access.feature WHERE key = NEW.feature_key;
        SELECT * INTO r FROM access.role WHERE id = NEW.role_id;
        IF f.door <> r.door THEN
            RAISE EXCEPTION '% is a % feature; % is a % role.', f.name, f.door, r.name, r.door
                USING ERRCODE = 'check_violation';
        END IF;
        IF (NEW.can_add AND f.actions NOT LIKE '%A%')
           OR (NEW.can_edit AND f.actions NOT LIKE '%E%')
           OR (NEW.can_delete AND f.actions NOT LIKE '%D%') THEN
            RAISE EXCEPTION '% offers only %.', f.name, f.actions
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.updated_at := clock_timestamp();
        NEW.updated_by := governance.current_actor();
        RETURN NEW;
    END $$;
    CREATE TRIGGER grant_fits BEFORE INSERT OR UPDATE ON access.grant
        FOR EACH ROW EXECUTE FUNCTION access.grant_fits();

    CREATE TABLE access.assignment (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        role_id     uuid NOT NULL REFERENCES access.role (id),
        entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        valid       tstzrange NOT NULL CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor(),
        CONSTRAINT assignment_no_overlap
            EXCLUDE USING gist (party_id WITH =, role_id WITH =, entity_id WITH =,
                                valid WITH &&)
    );
    CREATE INDEX assignment_party ON access.assignment USING gist (party_id, valid);
    COMMENT ON TABLE access.assignment IS
        'A person holds a role at an entity for a period. Ended by closing the range on the '
        'last day, never deleted.';

    CREATE TRIGGER role_refuse_delete BEFORE DELETE ON access.role
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the role instead.');
    CREATE TRIGGER grant_refuse_delete BEFORE DELETE ON access.grant
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Clear its rights instead.');
    CREATE TRIGGER assignment_refuse_delete BEFORE DELETE ON access.assignment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');
    CREATE TRIGGER role_touch BEFORE UPDATE ON access.role
        FOR EACH ROW EXECUTE FUNCTION governance.touch_updated_at();
    CREATE TRIGGER role_audit AFTER INSERT OR UPDATE ON access.role
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER grant_audit AFTER INSERT OR UPDATE ON access.grant
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER assignment_audit AFTER INSERT OR UPDATE ON access.assignment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The acting person's roles and rights -----------------------------------------------

    CREATE FUNCTION access.my_roles()
    RETURNS TABLE (role_id uuid, key text, name text, door text, scope text, focus text[],
                   entity_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT r.id, r.key, r.name, r.door, r.scope, r.focus, a.entity_id
          FROM access.assignment a
          JOIN access.role r ON r.id = a.role_id
         WHERE a.party_id = governance.actor_party()
           AND a.valid @> clock_timestamp()
           AND r.retired_at IS NULL
    $$;

    CREATE FUNCTION access.my_rights()
    RETURNS TABLE (feature_key text, rights text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT g.feature_key,
               concat(CASE WHEN bool_or(g.can_view) THEN 'V' END,
                      CASE WHEN bool_or(g.can_add) THEN 'A' END,
                      CASE WHEN bool_or(g.can_edit) THEN 'E' END,
                      CASE WHEN bool_or(g.can_delete) THEN 'D' END)
          FROM access.grant g
          JOIN access.feature f ON f.key = g.feature_key AND f.removed_at IS NULL
         WHERE g.enabled AND g.can_view
           AND g.role_id IN (SELECT m.role_id FROM access.my_roles() m)
         GROUP BY g.feature_key
    $$;

    CREATE FUNCTION access.can(p_feature text, p_right text DEFAULT 'V') RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce(
            (SELECT strpos(rights, p_right) > 0 FROM access.my_rights()
              WHERE feature_key = p_feature), false)
    $$;

    GRANT EXECUTE ON FUNCTION access.my_roles(), access.my_rights(), access.can(text, text)
        TO upp_app;

    -- Who may read and change roles --------------------------------------------------------

    GRANT SELECT ON access.feature TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON access.role, access.grant, access.assignment TO upp_app;

    ALTER TABLE access.role ENABLE ROW LEVEL SECURITY;
    ALTER TABLE access.grant ENABLE ROW LEVEL SECURITY;
    ALTER TABLE access.assignment ENABLE ROW LEVEL SECURITY;

    -- Role definitions are not personal data: any signed-in person may read them, so every
    -- screen can explain what a role sees. Changing them takes Roles And Permissions.
    CREATE POLICY role_read ON access.role FOR SELECT TO upp_app
        USING (governance.actor_party() IS NOT NULL);
    CREATE POLICY role_add ON access.role FOR INSERT TO upp_app
        WITH CHECK (access.can('admin.roles', 'A') AND NOT seeded);
    CREATE POLICY role_edit ON access.role FOR UPDATE TO upp_app
        USING (access.can('admin.roles', 'E'))
        WITH CHECK (access.can('admin.roles', 'E')
                    AND (retired_at IS NULL OR access.can('admin.roles', 'D')));
    CREATE POLICY grant_read ON access.grant FOR SELECT TO upp_app
        USING (governance.actor_party() IS NOT NULL);
    CREATE POLICY grant_add ON access.grant FOR INSERT TO upp_app
        WITH CHECK (access.can('admin.roles', 'E'));
    CREATE POLICY grant_edit ON access.grant FOR UPDATE TO upp_app
        USING (access.can('admin.roles', 'E')) WITH CHECK (access.can('admin.roles', 'E'));

    -- A person sees their own assignments; Team Members And Access sees those at the
    -- entities their team role reaches, and may assign there.
    CREATE POLICY assignment_read ON access.assignment FOR SELECT TO upp_app
        USING (party_id = governance.actor_party()
               OR (access.can('admin.people', 'V')
                   AND entity_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY assignment_add ON access.assignment FOR INSERT TO upp_app
        WITH CHECK (access.can('admin.people', 'A')
                    AND entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY assignment_edit ON access.assignment FOR UPDATE TO upp_app
        USING (access.can('admin.people', 'E')
               AND entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (access.can('admin.people', 'E')
                    AND entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )
    from upp.access.store import seed_roles, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    seed_roles(conn)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
