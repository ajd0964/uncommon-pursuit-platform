"""Industry and cohort benchmarks (decision 0048).

Every benchmark figure the platform compares against is a dated reading that names its
source, the period the publisher measured, the day it was published, the asset class,
region and size band it describes, the statistic (median, mean or a quartile) and how
sure we are of it. Readings are never changed: a correction is a new reading. A reading
from a licensed source is refused until the licence is marked held.

benchmark.source and benchmark.reading are reference data shared by every property, so
they carry no row-level policy. benchmark.decision records what a person decided about a
suggested improvement at one property and is scoped to the team's properties like every
other property record.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-08
"""

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA benchmark;
    GRANT USAGE ON SCHEMA benchmark TO upp_app, upp_ledger_writer;

    CREATE TABLE benchmark.source (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        key           text NOT NULL UNIQUE CHECK (key ~ '^[a-z][a-z0-9_]{1,40}$'),
        name          text NOT NULL CHECK (btrim(name) <> ''),
        publisher     text NOT NULL CHECK (btrim(publisher) <> ''),
        kind          text NOT NULL CHECK (kind IN ('public', 'licensed', 'manual')),
        url           text CHECK (url IS NULL OR url ~ '^https://'),
        license_terms text,
        cost_note     text,
        license_held  boolean NOT NULL DEFAULT false,
        added_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by      text DEFAULT governance.current_actor(),
        retired_at    timestamptz
    );
    CREATE TRIGGER source_audit AFTER INSERT OR UPDATE ON benchmark.source
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE benchmark.reading (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        source_id     uuid NOT NULL REFERENCES benchmark.source (id),
        metric        text NOT NULL CHECK (metric ~ '^[a-z][a-z0-9_]{1,40}$'),
        asset_class   text NOT NULL CHECK (asset_class IN ('manufactured_housing',
                          'multifamily', 'mixed_use', 'hospitality', 'all')),
        region        text NOT NULL DEFAULT 'US' CHECK (region ~ '^(US|[A-Z]{2})$'),
        size_band     text NOT NULL DEFAULT 'any' CHECK (size_band IN ('any', 'under_100',
                          '100_299', '300_plus')),
        statistic     text NOT NULL CHECK (statistic IN ('median', 'mean', 'top_quartile',
                          'bottom_quartile')),
        value         numeric(14, 4) NOT NULL,
        period_start  date NOT NULL,
        period_end    date NOT NULL,
        published_on  date NOT NULL,
        confidence    text NOT NULL CHECK (confidence IN ('confirmed', 'reported',
                          'synthetic')),
        citation      text NOT NULL CHECK (btrim(citation) <> ''),
        note          text,
        entered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        entered_by    text DEFAULT governance.current_actor(),
        CHECK (period_end >= period_start),
        CHECK (published_on <= current_date),
        CHECK (period_start <= published_on)
    );
    CREATE INDEX reading_match ON benchmark.reading (metric, asset_class, region,
        period_end DESC, entered_at DESC);
    CREATE TRIGGER reading_append_only BEFORE UPDATE OR DELETE ON benchmark.reading
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER reading_audit AFTER INSERT ON benchmark.reading
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- A licensed figure is loaded only once the licence is held, and never from a retired
    -- source.
    CREATE FUNCTION benchmark.check_source() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, benchmark AS $$
    DECLARE s benchmark.source;
    BEGIN
        SELECT * INTO s FROM benchmark.source WHERE id = NEW.source_id;
        IF s.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'The source % is retired; its figures are no longer loaded.',
                s.name USING ERRCODE = 'check_violation';
        END IF;
        IF s.kind = 'licensed' AND NOT s.license_held THEN
            RAISE EXCEPTION 'The licence for % is not held; its figures cannot be loaded.',
                s.name USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER reading_source BEFORE INSERT ON benchmark.reading
        FOR EACH ROW EXECUTE FUNCTION benchmark.check_source();

    CREATE TABLE benchmark.decision (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        metric        text NOT NULL CHECK (metric ~ '^[a-z][a-z0-9_]{1,40}$'),
        action_key    text NOT NULL CHECK (action_key ~ '^[a-z][a-z0-9_.]{1,60}$'),
        decision      text NOT NULL CHECK (decision IN ('accept', 'decline', 'defer')),
        note          text,
        decided_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        decided_by    text DEFAULT governance.current_actor()
    );
    CREATE INDEX decision_property ON benchmark.decision (property_id, action_key,
        decided_at DESC);
    CREATE TRIGGER decision_append_only BEFORE UPDATE OR DELETE ON benchmark.decision
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER decision_audit AFTER INSERT ON benchmark.decision
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The sources the 2026-12-08 research memo found (research/benchmarks/
    -- BenchmarkSourcesMemo_2026-12-08_v01.md). Terms and costs are as each source's own page
    -- stated on 2026-12-08; "not published" means the page gave no price. Licensed sources
    -- start not held: buying one is the owner's decision.
    INSERT INTO benchmark.source (key, name, publisher, kind, url, license_terms, cost_note)
    VALUES
    ('platform_peers', 'Our Portfolio', 'The Uncommon Pursuit Platform', 'manual', NULL,
     'Our own records; peer medians are computed live, not stored', 'None'),
    ('sec_edgar', 'SEC EDGAR XBRL Filings', 'U.S. Securities and Exchange Commission', 'public',
     'https://www.sec.gov/search-filings/edgar-application-programming-interfaces',
     'No authentication or key; subject to SEC.gov privacy and security policy',
     'No fee stated'),
    ('hud_fmr', 'Fair Market Rents', 'HUD User', 'public',
     'https://www.huduser.gov/portal/datasets/fmr.html',
     'API needs a HUD User account and access token', 'Not stated'),
    ('census_rhfs', 'Rental Housing Finance Survey', 'U.S. Census Bureau and HUD', 'public',
     'https://www.census.gov/programs-surveys/rhfs/about.html',
     'Public-use microdata about 18 months after collection; next survey 2027',
     'Not stated'),
    ('irem_ieiq_2024', 'Income/Expense IQ National Summary 2024', 'IREM', 'public',
     'https://www.irem.org/file%20library/globalnavigation/learning/tools/'
     || 'irem-income-expense-iq-national-summary-24.pdf',
     'Public summary; the full benchmark product appears retired (NAA notice)', 'Free PDF'),
    ('manual_report', 'Report Loaded by Hand', 'Named in each figure''s citation', 'manual',
     NULL, 'Each figure cites the report, table or page it came from', 'Varies'),
    ('datacomp_jlt', 'JLT Market Reports', 'Datacomp', 'licensed', NULL,
     'Purchased per market report; licence terms to be read on purchase',
     'Not published; quote needed'),
    ('str_benchmark', 'STR Benchmark', 'CoStar', 'licensed',
     'https://www.costar.com/products/str-benchmark/resources/faqs',
     'Only for subscribing hotels that submit data; comp sets shareable at no added cost',
     'Not published'),
    ('ncreif_npi', 'NCREIF Property Index', 'NCREIF', 'licensed',
     'https://ncreif.org/data/data-subscriptions/',
     'Firms with US real estate under management must join as data-contributing members',
     '$10,815 a year full; $5,400 property package'),
    ('yardi_matrix', 'Yardi Matrix', 'Yardi', 'licensed', NULL,
     'Subscription under Yardi Matrix terms', 'Quote only'),
    ('costar', 'CoStar', 'CoStar Group', 'licensed', NULL, 'Subscription', 'Quote only'),
    ('jturner_ora', 'ORA Score', 'J Turner Research', 'licensed',
     'https://www.jturnerresearch.com/ora', 'Licensed', 'On request');

    GRANT SELECT, INSERT ON benchmark.source, benchmark.reading, benchmark.decision
        TO upp_app;
    GRANT UPDATE (license_held, retired_at) ON benchmark.source TO upp_app;
    GRANT SELECT ON benchmark.source, benchmark.reading, benchmark.decision
        TO upp_ledger_writer;

    ALTER TABLE benchmark.decision ENABLE ROW LEVEL SECURITY;
    CREATE POLICY decision_team ON benchmark.decision TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY decision_writer ON benchmark.decision TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    # Benchmarks join the access catalog, and the starting roles that hold them get them
    # (decision 0040 convention).
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "portfolio.benchmarks")
    grant_new_feature(conn, "portfolio.benchmark_sources")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
