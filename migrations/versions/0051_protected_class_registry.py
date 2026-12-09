"""Protected class registry (decision 0056).

D17 S-17 requires each property's Protected Class Registry: the federal baseline, state
additions and any local ordinance for the property's jurisdiction, updated annually by Fair
Housing counsel. Local ordinances are researched from public code now and confirmed by
counsel later, so counsel's review does not hold the work (Ara, 2026-12-09).

- `fairhousing.protected_class`: one row per protected class per place (US, US-MI, a county
  or a municipality), with its citation, public source, the date it was read, whether it is
  confirmed from the source or inferred, counsel's review and the period it is in force.
  Append-only in substance: a change is a new row and the old one's period is closed.
- `fairhousing.property_place`: the county and municipality each property sits in. The
  federal and state layers come from the property's own jurisdiction.

The federal and Michigan rows are seeded from the statutes read 2026-12-08 (42 U.S.C. 3604;
MCL 37.2502, compiled July 2026; 2024 PA 180). Each seeded row is in force from the date it
was read: the registry records what the source said then, not the history of the statute.
"""

from __future__ import annotations

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE fairhousing.protected_class (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        place           text NOT NULL CHECK (place ~ '^US(-[A-Z]{2}(/.+)?)?$'),
        level           text NOT NULL CHECK (level IN ('federal', 'state', 'county', 'municipal')),
        protected_class text NOT NULL CHECK (btrim(protected_class) <> ''),
        applies_when    text,
        source_citation text NOT NULL CHECK (btrim(source_citation) <> ''),
        source_url      text CHECK (source_url ~ '^https://'),
        verified_on     date NOT NULL,
        confidence      text NOT NULL CHECK (confidence IN ('confirmed', 'inferred')),
        counsel_review  text NOT NULL DEFAULT 'pending'
                            CHECK (counsel_review IN ('pending', 'reviewed')),
        effective       daterange NOT NULL CHECK (NOT isempty(effective)),
        recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by     text DEFAULT governance.current_actor(),
        CHECK ((level = 'federal') = (place = 'US')),
        CHECK ((level = 'state') = (place ~ '^US-[A-Z]{2}$')),
        CONSTRAINT protected_class_one_in_force
            EXCLUDE USING gist (place WITH =, protected_class WITH =, effective WITH &&)
    );
    COMMENT ON TABLE fairhousing.protected_class IS
        'D17 S-17 Protected Class Registry: each protected class by place, with its public '
        'source, the date read, confirmed or inferred, and counsel''s review.';

    -- Only the period may close and counsel's review may be recorded; the rest never changes.
    CREATE FUNCTION fairhousing.protected_class_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a protected class is closed, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.place, NEW.level, NEW.protected_class, NEW.applies_when, NEW.source_citation,
            NEW.source_url, NEW.verified_on, NEW.confidence, lower(NEW.effective),
            NEW.recorded_at, NEW.recorded_by)
           IS DISTINCT FROM
           (OLD.place, OLD.level, OLD.protected_class, OLD.applies_when, OLD.source_citation,
            OLD.source_url, OLD.verified_on, OLD.confidence, lower(OLD.effective),
            OLD.recorded_at, OLD.recorded_by)
        THEN
            RAISE EXCEPTION 'a protected class row is recorded once; record a new row instead'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER protected_class_change BEFORE UPDATE OR DELETE ON fairhousing.protected_class
        FOR EACH ROW EXECUTE FUNCTION fairhousing.protected_class_change();
    CREATE TRIGGER protected_class_audit AFTER INSERT OR UPDATE ON fairhousing.protected_class
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.property_place (
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        level        text NOT NULL CHECK (level IN ('county', 'municipal')),
        place        text NOT NULL CHECK (place ~ '^US-[A-Z]{2}/.+$'),
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text DEFAULT governance.current_actor(),
        PRIMARY KEY (property_id, level)
    );
    CREATE TRIGGER property_place_audit AFTER INSERT OR UPDATE OR DELETE
        ON fairhousing.property_place FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT ON fairhousing.protected_class TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON fairhousing.protected_class TO upp_ledger_writer;
    GRANT SELECT, INSERT, UPDATE, DELETE ON fairhousing.property_place TO upp_app,
        upp_ledger_writer;
    ALTER TABLE fairhousing.property_place ENABLE ROW LEVEL SECURITY;
    CREATE POLICY property_place_team ON fairhousing.property_place TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY property_place_writer ON fairhousing.property_place TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    INSERT INTO fairhousing.protected_class (place, level, protected_class, applies_when,
        source_citation, source_url, verified_on, confidence, effective)
    SELECT 'US', 'federal', c, NULL, '42 U.S.C. 3604',
           'https://www.law.cornell.edu/uscode/text/42/3604', '2026-12-08', 'confirmed',
           '[2026-12-08,)'::daterange
      FROM (VALUES ('Race'), ('Color'), ('National origin'), ('Religion'), ('Sex'),
                   ('Familial status'), ('Disability')) v(c);

    INSERT INTO fairhousing.protected_class (place, level, protected_class, applies_when,
        source_citation, source_url, verified_on, confidence, effective) VALUES
    ('US-MI', 'state', 'Age', NULL, 'MCL 37.2502 (Elliott-Larsen)',
     'https://www.legislature.mi.gov/documents/mcl/archive/2026/July/mcl-Act-453-of-1976.pdf',
     '2026-12-08', 'confirmed', '[2026-12-08,)'),
    ('US-MI', 'state', 'Marital status', NULL, 'MCL 37.2502 (Elliott-Larsen)',
     'https://www.legislature.mi.gov/documents/mcl/archive/2026/July/mcl-Act-453-of-1976.pdf',
     '2026-12-08', 'confirmed', '[2026-12-08,)'),
    ('US-MI', 'state', 'Sexual orientation', NULL, 'MCL 37.2502',
     'https://www.legislature.mi.gov/documents/mcl/archive/2026/July/mcl-Act-453-of-1976.pdf',
     '2026-12-08', 'confirmed', '[2026-12-08,)'),
    ('US-MI', 'state', 'Gender identity or expression', NULL,
     'MCL 37.2502',
     'https://www.legislature.mi.gov/documents/mcl/archive/2026/July/mcl-Act-453-of-1976.pdf',
     '2026-12-08', 'confirmed', '[2026-12-08,)'),
    ('US-MI', 'state', 'Source of income',
     'Owners of five or more units; vouchers count toward income and are excluded from '
     'income thresholds (MCL 37.2502(3)(f))', 'MCL 37.2502, as amended by 2024 PA 180',
     'https://www.legislature.mi.gov/documents/2023-2024/publicact/htm/2024-PA-0180.htm',
     '2026-12-08', 'confirmed', '[2026-12-08,)');
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
