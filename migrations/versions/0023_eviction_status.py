"""Eviction status on the household (decision 0025).

A legal matter is opened against a lease when the team serves a notice that can lead to
court. Each step it takes (notice served, complaint filed, hearing, judgment, order of
eviction requested or issued, possession returned) is an append-only row dated the day it
happened, so the record reads as a docket. The latest step is the status the household
header shows. A matter closes once, with its outcome; one lease has at most one open
matter. Team-only: residents never read these tables through the portal.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-08
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TYPE agreement.legal_reason AS ENUM (
        'nonpayment', 'end_of_tenancy', 'health_hazard_or_damage', 'lease_violation', 'other'
    );
    CREATE TYPE agreement.legal_stage AS ENUM (
        'notice_served', 'complaint_filed', 'hearing_set', 'judgment',
        'order_requested', 'order_issued', 'possession_returned'
    );
    CREATE TYPE agreement.legal_outcome AS ENUM (
        'paid_and_dismissed', 'payment_plan', 'dismissed', 'resident_moved_out',
        'possession_returned', 'withdrawn'
    );

    CREATE TABLE agreement.legal_matter (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        reason        agreement.legal_reason NOT NULL,
        case_number   text CHECK (case_number IS NULL OR btrim(case_number) <> ''),
        court         text CHECK (court IS NULL OR btrim(court) <> ''),
        opened_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        opened_by     text DEFAULT governance.current_actor(),
        closed_at     timestamptz,
        outcome       agreement.legal_outcome,
        closed_by     text,
        CHECK ((closed_at IS NULL) = (outcome IS NULL))
    );
    CREATE UNIQUE INDEX legal_matter_one_open ON agreement.legal_matter (agreement_id)
        WHERE closed_at IS NULL;

    -- Case number and court may be filled in later; a matter closes once; nothing else moves.
    CREATE FUNCTION agreement.legal_matter_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'legal matters are never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.closed_at IS NOT NULL THEN
            RAISE EXCEPTION 'this legal matter is closed' USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.agreement_id <> OLD.agreement_id OR NEW.reason <> OLD.reason
           OR NEW.opened_at <> OLD.opened_at OR NEW.opened_by IS DISTINCT FROM OLD.opened_by
           OR (OLD.case_number IS NOT NULL AND NEW.case_number IS DISTINCT FROM OLD.case_number)
           OR (OLD.court IS NOT NULL AND NEW.court IS DISTINCT FROM OLD.court) THEN
            RAISE EXCEPTION 'only the case number, court and closing may be recorded'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.closed_at IS NOT NULL THEN
            NEW.closed_by := governance.current_actor();
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER legal_matter_change BEFORE UPDATE OR DELETE ON agreement.legal_matter
        FOR EACH ROW EXECUTE FUNCTION agreement.legal_matter_change();

    CREATE TABLE agreement.legal_step (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        matter_id    uuid NOT NULL REFERENCES agreement.legal_matter (id),
        stage        agreement.legal_stage NOT NULL,
        on_date      date NOT NULL,
        note         text CHECK (note IS NULL OR btrim(note) <> ''),
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX legal_step_matter ON agreement.legal_step (matter_id, on_date, recorded_at);
    CREATE TRIGGER legal_step_append_only BEFORE UPDATE OR DELETE ON agreement.legal_step
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    CREATE FUNCTION agreement.legal_step_open() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM agreement.legal_matter m
                    WHERE m.id = NEW.matter_id AND m.closed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'this legal matter is closed' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER legal_step_open BEFORE INSERT ON agreement.legal_step
        FOR EACH ROW EXECUTE FUNCTION agreement.legal_step_open();

    -- The current step of each matter: latest by the day it happened, then by entry.
    CREATE VIEW agreement.legal_status WITH (security_invoker = true) AS
    SELECT m.id AS matter_id, m.agreement_id, m.reason, m.case_number, m.court,
           m.opened_at, m.closed_at, m.outcome, s.stage, s.on_date
      FROM agreement.legal_matter m
      LEFT JOIN LATERAL (
          SELECT stage, on_date FROM agreement.legal_step x WHERE x.matter_id = m.id
           ORDER BY on_date DESC, recorded_at DESC, id DESC LIMIT 1) s ON true;

    CREATE TRIGGER legal_matter_audit AFTER INSERT OR UPDATE ON agreement.legal_matter
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER legal_step_audit AFTER INSERT ON agreement.legal_step
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON agreement.legal_matter TO upp_app;
    GRANT SELECT, INSERT ON agreement.legal_step TO upp_app;
    GRANT SELECT ON agreement.legal_status TO upp_app;

    ALTER TABLE agreement.legal_matter ENABLE ROW LEVEL SECURITY;
    CREATE POLICY legal_matter_team ON agreement.legal_matter TO upp_app
        USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (agreement.in_scope(agreement_id,
                                       (SELECT governance.team_entities())::uuid[]));
    ALTER TABLE agreement.legal_step ENABLE ROW LEVEL SECURITY;
    CREATE POLICY legal_step_team ON agreement.legal_step TO upp_app
        USING (EXISTS (SELECT 1 FROM agreement.legal_matter m WHERE m.id = matter_id))
        WITH CHECK (EXISTS (SELECT 1 FROM agreement.legal_matter m WHERE m.id = matter_id));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
