"""The parallel run with Rent Manager (enabler E08).

Phase 1 runs Kingsbrook on the platform and on Rent Manager side by side, and cuts over only
after two consecutive month-end closes reconcile to the cent (phased roadmap v05, Phase 1).

- parallel.key_map: Rent Manager's keys (tenant ids, GL account numbers) mapped to the
  platform's agreements and ledger accounts, effective-dated per property.
- parallel.run: one month-end comparison, from the Rent Manager export filed as a document.
- parallel.external_figure: each figure in the export (tenant balance, deposit held, GL
  balance), as Rent Manager states it.
- parallel.result: the platform's figure beside it and the difference, fixed when compared.
- parallel.cutover_ready(property): true only when the last two month-end runs are
  consecutive months and both tie to the cent.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-05
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA parallel;
    COMMENT ON SCHEMA parallel IS
        'The parallel run against the legacy system, until cutover (E08).';

    CREATE TABLE parallel.key_map (
        id                   uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id          uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        source_system        text NOT NULL DEFAULT 'rent_manager'
                                 CHECK (source_system IN ('rent_manager')),
        kind                 text NOT NULL CHECK (kind IN ('tenant', 'gl_account')),
        external_key         text NOT NULL CHECK (btrim(external_key) <> ''),
        agreement_id         uuid REFERENCES agreement.agreement (id),
        ledger_account_name  text,
        mapped_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
        mapped_by            text DEFAULT governance.current_actor(),
        UNIQUE (property_id, source_system, kind, external_key),
        CHECK ((kind = 'tenant' AND agreement_id IS NOT NULL AND ledger_account_name IS NULL)
               OR (kind = 'gl_account' AND ledger_account_name IS NOT NULL
                   AND agreement_id IS NULL))
    );

    CREATE TABLE parallel.run (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        source_system    text NOT NULL DEFAULT 'rent_manager',
        as_of            date NOT NULL,
        is_month_end     boolean GENERATED ALWAYS AS (extract(day FROM as_of + 1) = 1) STORED,
        source_document  uuid NOT NULL REFERENCES governance.document (id),
        compared_at      timestamptz,
        tied             boolean,
        lines            integer,
        lines_tied       integer,
        net_difference   numeric(14, 2),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        CHECK ((compared_at IS NULL) = (tied IS NULL))
    );
    COMMENT ON TABLE parallel.run IS
        'One comparison of the platform to the legacy system at a date, from the export '
        'filed as a document. Fixed once compared.';

    CREATE TABLE parallel.external_figure (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        run_id        uuid NOT NULL REFERENCES parallel.run (id),
        kind          text NOT NULL CHECK (kind IN ('tenant_balance', 'deposit_held',
                                                    'gl_balance')),
        external_key  text NOT NULL,
        label         text NOT NULL DEFAULT '',
        amount        numeric(14, 2) NOT NULL,
        UNIQUE (run_id, kind, external_key)
    );

    CREATE TABLE parallel.result (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        run_id           uuid NOT NULL REFERENCES parallel.run (id),
        kind             text NOT NULL,
        external_key     text NOT NULL,
        label            text NOT NULL DEFAULT '',
        agreement_id     uuid REFERENCES agreement.agreement (id),
        ledger_account_name text,
        external_amount  numeric(14, 2),
        platform_amount  numeric(14, 2),
        difference       numeric(14, 2) NOT NULL,
        finding          text NOT NULL CHECK (finding IN (
                             'tied', 'differs', 'unmapped', 'only_in_platform')),
        UNIQUE (run_id, kind, external_key)
    );

    -- Once compared, a run, its figures and its results are the record.
    CREATE FUNCTION parallel.run_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        r uuid := coalesce(to_jsonb(OLD) ->> 'run_id', to_jsonb(OLD) ->> 'id')::uuid;
    BEGIN
        IF TG_TABLE_NAME = 'run' THEN
            IF to_jsonb(OLD) ->> 'compared_at' IS NULL THEN
                RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
            END IF;
        END IF;
        IF EXISTS (SELECT 1 FROM parallel.run WHERE id = r AND compared_at IS NOT NULL) THEN
            RAISE EXCEPTION 'a compared parallel run is the record; file a new run instead'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    END $$;
    CREATE TRIGGER run_fixed BEFORE UPDATE OR DELETE ON parallel.run
        FOR EACH ROW EXECUTE FUNCTION parallel.run_fixed();
    CREATE TRIGGER external_figure_fixed BEFORE UPDATE OR DELETE ON parallel.external_figure
        FOR EACH ROW EXECUTE FUNCTION parallel.run_fixed();
    CREATE TRIGGER result_fixed BEFORE UPDATE OR DELETE ON parallel.result
        FOR EACH ROW EXECUTE FUNCTION parallel.run_fixed();
    CREATE FUNCTION parallel.no_figures_after_compare() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_TABLE_NAME = 'external_figure' AND EXISTS (
            SELECT 1 FROM parallel.run WHERE id = NEW.run_id AND compared_at IS NOT NULL) THEN
            RAISE EXCEPTION 'a compared parallel run is the record; file a new run instead'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER external_figure_after_compare BEFORE INSERT ON parallel.external_figure
        FOR EACH ROW EXECUTE FUNCTION parallel.no_figures_after_compare();

    -- Cutover: the last two month-ends compared are consecutive months, and the latest run
    -- for each ties. A month-end may be run again after a correction; every run is kept.
    CREATE FUNCTION parallel.cutover_ready(p_property uuid) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        WITH latest AS (
            SELECT DISTINCT ON (as_of) as_of, tied FROM parallel.run
             WHERE property_id = p_property AND is_month_end AND compared_at IS NOT NULL
             ORDER BY as_of, compared_at DESC),
        last_two AS (SELECT * FROM latest ORDER BY as_of DESC LIMIT 2)
        SELECT count(*) = 2
               AND bool_and(tied)
               -- the later month end is the one after the earlier
               AND max(as_of) = (min(as_of) + 1 + interval '1 month')::date - 1
          FROM last_two
    $$;

    CREATE TRIGGER run_audit AFTER INSERT OR UPDATE ON parallel.run
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER key_map_audit AFTER INSERT OR UPDATE ON parallel.key_map
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT USAGE ON SCHEMA parallel TO upp_app, upp_ledger_writer;
    GRANT SELECT ON ALL TABLES IN SCHEMA parallel TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA parallel TO upp_ledger_writer;

    ALTER TABLE parallel.key_map ENABLE ROW LEVEL SECURITY;
    CREATE POLICY key_map_read ON parallel.key_map FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY key_map_writer ON parallel.key_map TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    ALTER TABLE parallel.run ENABLE ROW LEVEL SECURITY;
    CREATE POLICY run_read ON parallel.run FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY run_writer ON parallel.run TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    for table in ("external_figure", "result"):
        op.execute(
            f"""
        ALTER TABLE parallel.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON parallel.{table} FOR SELECT TO upp_app
            USING (EXISTS (SELECT 1 FROM parallel.run r WHERE r.id = run_id));
        CREATE POLICY {table}_writer ON parallel.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
