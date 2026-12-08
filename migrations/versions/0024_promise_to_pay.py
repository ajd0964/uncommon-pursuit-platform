"""Promise to Pay (decision 0026).

A promise is what a household commits to when it cannot pay the open balance today: an
amount, the day it will be paid by, and how the promise was made. It is recorded once and
never edited. Whether it was kept is not stored: payments recorded on the lease after the
promise, and received on or before the day promised, count toward it, so the status is
always read from the ledger. A payment made before the promise was recorded does not. A
newer promise on the same lease replaces an older one that is still open; a promise can be
withdrawn, once, with its reason.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-08
"""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE agreement.promise_to_pay (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id    uuid NOT NULL REFERENCES agreement.agreement (id),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        made_on         date NOT NULL,
        promised_on     date NOT NULL,
        channel         text NOT NULL CHECK (channel IN (
                            'phone', 'in_person', 'text', 'email', 'portal', 'letter')),
        their_words     text CHECK (their_words IS NULL OR btrim(their_words) <> ''),
        by_party        uuid REFERENCES identity.party (id),
        recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by     text DEFAULT governance.current_actor(),
        withdrawn_at    timestamptz,
        withdrawn_why   text,
        withdrawn_by    text,
        CHECK (promised_on >= made_on),
        CHECK ((withdrawn_at IS NULL) = (withdrawn_why IS NULL)),
        CHECK (withdrawn_why IS NULL OR btrim(withdrawn_why) <> '')
    );
    CREATE INDEX promise_to_pay_agreement ON agreement.promise_to_pay (agreement_id, recorded_at);

    -- Recorded once; only a withdrawal may be added, once.
    CREATE FUNCTION agreement.promise_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'promises are never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.withdrawn_at IS NOT NULL
           OR (NEW.agreement_id, NEW.amount, NEW.made_on, NEW.promised_on, NEW.channel,
               NEW.recorded_at) IS DISTINCT FROM
              (OLD.agreement_id, OLD.amount, OLD.made_on, OLD.promised_on, OLD.channel,
               OLD.recorded_at)
           OR NEW.their_words IS DISTINCT FROM OLD.their_words
           OR NEW.by_party IS DISTINCT FROM OLD.by_party
           OR NEW.recorded_by IS DISTINCT FROM OLD.recorded_by THEN
            RAISE EXCEPTION 'a promise is recorded once; it may only be withdrawn'
                USING ERRCODE = 'restrict_violation';
        END IF;
        NEW.withdrawn_by := governance.current_actor();
        RETURN NEW;
    END $$;
    CREATE TRIGGER promise_change BEFORE UPDATE OR DELETE ON agreement.promise_to_pay
        FOR EACH ROW EXECUTE FUNCTION agreement.promise_change();
    CREATE TRIGGER promise_audit AFTER INSERT OR UPDATE ON agreement.promise_to_pay
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Each promise with what has been paid toward it and whether a newer one replaced it.
    CREATE VIEW agreement.promise_progress WITH (security_invoker = true) AS
    SELECT p.*,
           coalesce((SELECT sum(py.amount) FROM ledger.payment py
                      WHERE py.agreement_id = p.agreement_id
                        AND py.created_at >= p.recorded_at
                        AND py.received_on <= p.promised_on), 0)
               AS paid_toward,
           EXISTS (SELECT 1 FROM agreement.promise_to_pay n
                    WHERE n.agreement_id = p.agreement_id AND n.withdrawn_at IS NULL
                      AND (n.recorded_at, n.id) > (p.recorded_at, p.id)) AS replaced
      FROM agreement.promise_to_pay p;

    GRANT SELECT, INSERT, UPDATE ON agreement.promise_to_pay TO upp_app;
    GRANT SELECT ON agreement.promise_progress TO upp_app;
    ALTER TABLE agreement.promise_to_pay ENABLE ROW LEVEL SECURITY;
    CREATE POLICY promise_team ON agreement.promise_to_pay TO upp_app
        USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (agreement.in_scope(agreement_id,
                                       (SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
