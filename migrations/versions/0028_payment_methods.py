"""Every payment method accepted, electronic ones preferred (decision 0031).

The owner's policy (2026-12-08): bank transfer (ACH), credit card and debit card are
preferred; certified funds (money order, cashier's check) are also accepted; cash and
personal checks are not. Cash and check stay words the books know, for any payment recorded
that way before then, but no new payment may use them. A debit card and a cashier's check
become methods of their own, and a promise to pay may say how the household plans to pay.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-08
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE ledger.payment DROP CONSTRAINT payment_method_check;
    ALTER TABLE ledger.payment ADD CONSTRAINT payment_method_check CHECK (method IN (
        'ach', 'card', 'debit_card', 'money_order', 'cashiers_check', 'check', 'cash',
        'rent_manager'));
    -- No new payment is cash or a personal check; any recorded before stays as it was.
    CREATE FUNCTION ledger.payment_accepted_method() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.method IN ('cash', 'check') THEN
            RAISE EXCEPTION 'cash and personal checks are not accepted'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER payment_accepted_method BEFORE INSERT ON ledger.payment
        FOR EACH ROW EXECUTE FUNCTION ledger.payment_accepted_method();
    COMMENT ON COLUMN ledger.payment.method IS
        'ach = bank transfer; card = credit card; debit_card = debit card; money_order; '
        'cashiers_check; check = personal check; cash (check and cash: none after 2026-12-08); '
        'rent_manager = carried from the legacy system.';

    ALTER TABLE agreement.promise_to_pay ADD COLUMN pay_by text CHECK (pay_by IN (
        'ach', 'card', 'debit_card', 'money_order', 'cashiers_check'));
    COMMENT ON COLUMN agreement.promise_to_pay.pay_by IS
        'How the household plans to pay, where they said; null on promises recorded before '
        'the question was asked.';

    CREATE OR REPLACE FUNCTION agreement.promise_change() RETURNS trigger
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
           OR NEW.pay_by IS DISTINCT FROM OLD.pay_by
           OR NEW.recorded_by IS DISTINCT FROM OLD.recorded_by THEN
            RAISE EXCEPTION 'a promise is recorded once; it may only be withdrawn'
                USING ERRCODE = 'restrict_violation';
        END IF;
        NEW.withdrawn_by := governance.current_actor();
        RETURN NEW;
    END $$;

    -- The view names its columns when created, so it is rebuilt to carry pay_by.
    DROP VIEW agreement.promise_progress;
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
    GRANT SELECT ON agreement.promise_progress TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
