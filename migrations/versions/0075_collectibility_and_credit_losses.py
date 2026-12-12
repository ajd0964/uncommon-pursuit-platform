"""Collectibility, write-offs and credit losses (decision 0084; GAAP PR 3).

1. `ledger.collectibility`: each person's assessment of whether a lease's payments are
   probable of collection (ASC 842-30-25-12, 25-13), append-only; the latest one stands.
2. `ledger.charge_reserve`: lease income taken back from a charge while its lease is not
   probable of collection (reserve), given back as cash arrives or collectibility returns
   (release), and consumed when the charge is written off (write_off). Append-only.
3. `ledger.charge_kind`: whether a charge is lease income (ASC 842) or another receivable
   under the credit-loss model (ASC 326-20). Operating lease receivables are outside
   ASC 326-20 (ASC 326-20-15-3(g)); a stay, an amenity booking and a fee for a service are not.
4. `ledger.write_off`: a receivable written off, with its reason.
5. `ledger.credit_loss`: each month's allowance for credit losses on the non-lease
   receivables, with its basis and the posting that moved it.

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-12
"""

from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE ledger.collectibility (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id   uuid NOT NULL REFERENCES agreement.agreement (id),
        probable       boolean NOT NULL,
        assessed_on    date NOT NULL,
        why            text NOT NULL CHECK (length(btrim(why)) BETWEEN 3 AND 600),
        by_party       uuid REFERENCES identity.party (id),
        at             timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX collectibility_agreement ON ledger.collectibility (agreement_id, at);
    COMMENT ON TABLE ledger.collectibility IS
        'Whether a lease''s payments are probable of collection (ASC 842-30-25-12), assessed '
        'by a person with the reason. The latest assessment stands; none means probable.';

    CREATE TABLE ledger.charge_reserve (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        charge_id       uuid NOT NULL REFERENCES ledger.charge (id),
        kind            text NOT NULL CHECK (kind IN ('reserve', 'release', 'write_off')),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        transaction_id  integer NOT NULL REFERENCES ledger.transaction (id),
        at              timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX charge_reserve_charge ON ledger.charge_reserve (charge_id);
    COMMENT ON TABLE ledger.charge_reserve IS
        'Lease income taken back from a charge while collectibility is not probable, and '
        'given back or written off. Its posting moves the Allowance for uncollectible lease '
        'income; the charge itself is never changed.';

    CREATE FUNCTION ledger.refuse_reserve_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'append-only: % is never changed or deleted', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END $$;
    CREATE TRIGGER collectibility_append_only BEFORE UPDATE OR DELETE ON ledger.collectibility
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_reserve_change();
    CREATE TRIGGER charge_reserve_append_only BEFORE UPDATE OR DELETE ON ledger.charge_reserve
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_reserve_change();

    -- What stays reserved on a charge never goes below zero or above the charge.
    CREATE FUNCTION ledger.check_reserve() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        charged numeric; held numeric;
    BEGIN
        SELECT c.amount INTO charged FROM ledger.charge c WHERE c.id = NEW.charge_id;
        SELECT coalesce(sum(CASE r.kind WHEN 'reserve' THEN r.amount ELSE -r.amount END), 0)
          INTO held FROM ledger.charge_reserve r WHERE r.charge_id = NEW.charge_id;
        held := held + CASE NEW.kind WHEN 'reserve' THEN NEW.amount ELSE -NEW.amount END;
        IF held < 0 OR held > charged THEN
            RAISE EXCEPTION 'the reserve on the charge would be % against a charge of %',
                held, charged USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER charge_reserve_check BEFORE INSERT ON ledger.charge_reserve
        FOR EACH ROW EXECUTE FUNCTION ledger.check_reserve();

    CREATE VIEW ledger.charge_reserved WITH (security_invoker = true) AS
    SELECT r.charge_id,
           sum(CASE r.kind WHEN 'reserve' THEN r.amount ELSE -r.amount END)::numeric
               AS reserved
      FROM ledger.charge_reserve r GROUP BY r.charge_id;

    -- Lease income or another receivable. A charge on a lease is lease income (rent, the
    -- lease's other charges and its late fees: variable lease payments, ASC 842-30-25-11(b));
    -- an amenity booking is a separate service; a stay is revenue from a contract with a
    -- customer (ASC 606).
    CREATE VIEW ledger.charge_kind WITH (security_invoker = true) AS
    SELECT c.id AS charge_id,
           (a.type IN ('residential_lease', 'lot_lease', 'commercial_lease')
            AND c.code NOT LIKE 'amenity%') AS lease_income
      FROM ledger.charge c JOIN agreement.agreement a ON a.id = c.agreement_id;

    CREATE TABLE ledger.write_off (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        charge_id       uuid NOT NULL REFERENCES ledger.charge (id),
        lease_income    boolean NOT NULL,
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        written_off_on  date NOT NULL,
        why             text NOT NULL CHECK (length(btrim(why)) BETWEEN 3 AND 600),
        transaction_id  integer NOT NULL REFERENCES ledger.transaction (id),
        by_party        uuid REFERENCES identity.party (id),
        at              timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX write_off_charge ON ledger.write_off (charge_id);
    COMMENT ON TABLE ledger.write_off IS
        'A receivable written off as uncollectible, with its reason. Lease income is taken '
        'back from lease income (or its reserve); any other receivable is charged to the '
        'Allowance for credit losses (ASC 326-20-35-8). The charge is credited beside it.';
    CREATE TRIGGER write_off_append_only BEFORE UPDATE OR DELETE ON ledger.write_off
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_reserve_change();

    CREATE TABLE ledger.credit_loss (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id       uuid NOT NULL REFERENCES entity.entity (id),
        as_of           date NOT NULL,
        allowance       numeric(14, 2) NOT NULL CHECK (allowance >= 0),
        change          numeric(14, 2) NOT NULL,
        basis           text NOT NULL CHECK (length(btrim(basis)) BETWEEN 3 AND 1200),
        transaction_id  integer REFERENCES ledger.transaction (id),
        by_party        uuid REFERENCES identity.party (id),
        at              timestamptz NOT NULL DEFAULT clock_timestamp(),
        CONSTRAINT credit_loss_posted CHECK ((change = 0) = (transaction_id IS NULL))
    );
    CREATE INDEX credit_loss_entity ON ledger.credit_loss (entity_id, as_of);
    COMMENT ON TABLE ledger.credit_loss IS
        'The allowance for expected credit losses on receivables that are not lease income '
        '(ASC 326-20-30-1), set by a person with its basis; the change is posted to Credit '
        'loss expense.';
    CREATE TRIGGER credit_loss_append_only BEFORE UPDATE OR DELETE ON ledger.credit_loss
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_reserve_change();

    -- Every lookup column indexed (decision 0070).
    CREATE INDEX collectibility_by ON ledger.collectibility (by_party);
    CREATE INDEX charge_reserve_txn ON ledger.charge_reserve (transaction_id);
    CREATE INDEX write_off_txn ON ledger.write_off (transaction_id);
    CREATE INDEX write_off_by ON ledger.write_off (by_party);
    CREATE INDEX credit_loss_txn ON ledger.credit_loss (transaction_id);
    CREATE INDEX credit_loss_by ON ledger.credit_loss (by_party);

    GRANT SELECT ON ledger.collectibility, ledger.charge_reserve, ledger.charge_reserved,
        ledger.charge_kind, ledger.credit_loss, ledger.write_off TO upp_app, upp_ledger_writer;
    GRANT INSERT ON ledger.collectibility, ledger.charge_reserve, ledger.credit_loss,
        ledger.write_off TO upp_ledger_writer;

    ALTER TABLE ledger.collectibility ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ledger.charge_reserve ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ledger.credit_loss ENABLE ROW LEVEL SECURITY;
    ALTER TABLE ledger.write_off ENABLE ROW LEVEL SECURITY;
    CREATE POLICY write_off_team ON ledger.write_off FOR SELECT TO upp_app
        USING (charge_id IN (SELECT id FROM ledger.charge));
    CREATE POLICY write_off_ledger ON ledger.write_off TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY collectibility_team ON ledger.collectibility FOR SELECT TO upp_app
        USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]));
    CREATE POLICY charge_reserve_team ON ledger.charge_reserve FOR SELECT TO upp_app
        USING (charge_id IN (SELECT id FROM ledger.charge));
    CREATE POLICY credit_loss_team ON ledger.credit_loss FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY collectibility_ledger ON ledger.collectibility TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY charge_reserve_ledger ON ledger.charge_reserve TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY credit_loss_ledger ON ledger.credit_loss TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
