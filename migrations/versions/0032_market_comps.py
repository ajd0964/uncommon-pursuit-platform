"""Market comparables for every property (decision 0035).

Each property keeps its own set of comparable properties (market.comp) and a dated series of
what each one was observed to charge and how full it was (market.observation). Observations
are never changed: a new reading is a new row, so the market view is always the latest
reading of each comp, with its date and source beside it, and the history stays.

A comp reading counts toward the market figure while it is fresh (observed within 90 days);
an older reading is still shown, marked stale, and left out of the averages.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-08
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA market;
    GRANT USAGE ON SCHEMA market TO upp_app, upp_ledger_writer;

    CREATE TABLE market.comp (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        name          text NOT NULL CHECK (btrim(name) <> ''),
        operator      text,
        locality      text,
        region        text,
        distance_mi   numeric(6, 1) CHECK (distance_mi IS NULL OR distance_mi >= 0),
        units         integer CHECK (units IS NULL OR units > 0),
        year_built    smallint CHECK (year_built IS NULL OR year_built BETWEEN 1850 AND 2100),
        age_qualified boolean,
        notes         text,
        added_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by      text DEFAULT governance.current_actor(),
        removed_at    timestamptz,
        UNIQUE (property_id, name)
    );
    CREATE INDEX comp_property ON market.comp (property_id) WHERE removed_at IS NULL;
    CREATE TRIGGER comp_audit AFTER INSERT OR UPDATE ON market.comp
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE market.observation (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        comp_id       uuid NOT NULL REFERENCES market.comp (id),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        observed_on   date NOT NULL,
        rent          numeric(10, 2) CHECK (rent IS NULL OR rent > 0),
        occupancy_pct numeric(5, 2)
                      CHECK (occupancy_pct IS NULL OR occupancy_pct BETWEEN 0 AND 100),
        source        text NOT NULL CHECK (source IN ('call', 'visit', 'website', 'listing',
                          'report', 'feed')),
        source_note   text,
        entered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        entered_by    text DEFAULT governance.current_actor(),
        CHECK (rent IS NOT NULL OR occupancy_pct IS NOT NULL),
        CHECK (observed_on <= current_date)
    );
    CREATE INDEX observation_comp
        ON market.observation (comp_id, observed_on DESC, entered_at DESC);
    CREATE TRIGGER observation_append_only BEFORE UPDATE OR DELETE ON market.observation
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER observation_audit AFTER INSERT ON market.observation
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The latest reading of each comp, rent and occupancy each from their own latest row.
    CREATE VIEW market.latest WITH (security_invoker = true) AS
    SELECT c.id AS comp_id, c.property_id, c.name,
           r.rent, r.observed_on AS rent_on, r.source AS rent_source,
           o.occupancy_pct, o.observed_on AS occupancy_on, o.source AS occupancy_source,
           greatest(r.observed_on, o.observed_on) AS observed_on
      FROM market.comp c
      LEFT JOIN LATERAL (SELECT x.rent, x.observed_on, x.source FROM market.observation x
                          WHERE x.comp_id = c.id AND x.rent IS NOT NULL
                          ORDER BY x.observed_on DESC, x.entered_at DESC LIMIT 1) r ON true
      LEFT JOIN LATERAL (SELECT x.occupancy_pct, x.observed_on, x.source
                           FROM market.observation x
                          WHERE x.comp_id = c.id AND x.occupancy_pct IS NOT NULL
                          ORDER BY x.observed_on DESC, x.entered_at DESC LIMIT 1) o ON true
     WHERE c.removed_at IS NULL;

    GRANT SELECT, INSERT, UPDATE ON market.comp TO upp_app;
    GRANT SELECT, INSERT ON market.observation TO upp_app;
    GRANT SELECT ON market.comp, market.observation, market.latest TO upp_app, upp_ledger_writer;
    """
    )
    for table in ("comp", "observation"):
        op.execute(
            f"""
        ALTER TABLE market.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_team ON market.{table} TO upp_app
            USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
            WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
        CREATE POLICY {table}_writer ON market.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
