"""Receivables, payments and security deposits for the Kingsbrook pilot (F05.03, F05.07,
F05.09, F05.17 first slice).

Operations never write journal lines directly (core data model v05, Domain 5). A charge,
a payment or a deposit is recorded here and posted through the library in the same unit of
work, so the operational record and its journal transaction exist together or not at all.
Balances are always read from the journal, never kept beside it.

- ledger.bank_account: an entity's bank accounts; trust accounts flagged.
- ledger.charge: one row per billed item, unique per schedule line and period, so a rent
  run can be re-run safely and never bills twice.
- ledger.payment and ledger.payment_application: receipts and how each is applied.
- agreement.late_fee_policy: the lease's grace period and fee, versioned.
- ledger.deposit and ledger.deposit_deduction: deposits held in trust and their itemized
  settlement at move-out, with the deadlines the canon and the jurisdiction set.
- governance.jurisdiction_rule: the Michigan Security Deposit Act rules, from the act's
  text at legislature.mi.gov, read 2026-12-05.
- governance.standard: D05 v73 §07 deposit statement target (21 days) and dispute
  conversation (48 hours).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-05
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Bank accounts ---------------------------------------------------------------------

    CREATE TABLE ledger.bank_account (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id          uuid NOT NULL REFERENCES entity.entity (id),
        ledger_account_id  integer NOT NULL UNIQUE REFERENCES ledger.account (id),
        name               text NOT NULL CHECK (btrim(name) <> ''),
        institution        text NOT NULL CHECK (btrim(institution) <> ''),
        account_last4      char(4) NOT NULL CHECK (account_last4 ~ '^[0-9]{4}$'),
        is_trust           boolean NOT NULL DEFAULT false,
        purpose            text NOT NULL CHECK (purpose IN ('operating', 'security_deposits',
                               'escrow', 'reserve')),
        opened_on          date NOT NULL,
        closed_on          date,
        CHECK (purpose <> 'security_deposits' OR is_trust)
    );
    COMMENT ON TABLE ledger.bank_account IS
        'An entity''s bank accounts. Only the last four digits are held. Security deposits '
        'are held in a trust account (Michigan: a regulated financial institution, MCL '
        '554.604).';

    -- Charges -------------------------------------------------------------------------------

    CREATE TABLE ledger.charge (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id        uuid NOT NULL REFERENCES agreement.agreement (id),
        charge_schedule_id  uuid REFERENCES agreement.charge_schedule (id),
        property_id         uuid NOT NULL REFERENCES entity.entity (id),
        party_id            uuid NOT NULL REFERENCES identity.party (id),
        code                text NOT NULL,
        description         text NOT NULL,
        amount              numeric(12, 2) NOT NULL CHECK (amount > 0),
        period              daterange,
        due_on              date NOT NULL,
        transaction_id      integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        created_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by          text DEFAULT governance.current_actor(),
        CONSTRAINT charge_once_per_period UNIQUE (charge_schedule_id, period),
        CONSTRAINT charge_late_fee_once UNIQUE (agreement_id, code, due_on)
    );
    CREATE INDEX charge_agreement ON ledger.charge (agreement_id, due_on);
    COMMENT ON TABLE ledger.charge IS
        'Every billed item: a month of lot rent, a late fee, a bill-back. Posted as a client '
        'invoice in the same unit of work. A schedule line bills once per period.';

    -- Payments -----------------------------------------------------------------------------

    CREATE TABLE ledger.payment (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES entity.entity (id),
        party_id         uuid NOT NULL REFERENCES identity.party (id),
        agreement_id     uuid NOT NULL REFERENCES agreement.agreement (id),
        bank_account_id  uuid NOT NULL REFERENCES ledger.bank_account (id),
        amount           numeric(12, 2) NOT NULL CHECK (amount > 0),
        method           text NOT NULL CHECK (method IN (
                             'ach', 'card', 'check', 'money_order', 'cash', 'rent_manager')),
        received_on      date NOT NULL,
        reference        text,
        processor_token  text,
        transaction_id   integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        -- Card numbers are never stored (D16 §08); a processor token is.
        CONSTRAINT payment_no_card_number CHECK (
            coalesce(reference, '') !~ '[0-9]{13,19}'
            AND coalesce(processor_token, '') !~ '^[0-9]{13,19}$')
    );

    -- Applied from a payment, or from a deposit at settlement (unpaid rent), never both.
    CREATE TABLE ledger.payment_application (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        payment_id      uuid REFERENCES ledger.payment (id),
        deposit_id      uuid,   -- references ledger.deposit, below
        charge_id       uuid NOT NULL REFERENCES ledger.charge (id),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        transaction_id  integer REFERENCES ledger.transaction (id),
        applied_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (num_nonnulls(payment_id, deposit_id) = 1),
        UNIQUE (payment_id, charge_id),
        UNIQUE (deposit_id, charge_id)
    );

    -- Neither a payment nor a charge is ever applied beyond its amount.
    CREATE FUNCTION ledger.check_application() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        paid numeric; charged numeric;
    BEGIN
        IF NEW.payment_id IS NOT NULL THEN
            SELECT p.amount - coalesce(sum(a.amount), 0) INTO paid
              FROM ledger.payment p
              LEFT JOIN ledger.payment_application a ON a.payment_id = p.id
             WHERE p.id = NEW.payment_id GROUP BY p.amount;
        ELSE
            SELECT d.amount - coalesce(sum(a.amount), 0) INTO paid
              FROM ledger.deposit d
              LEFT JOIN ledger.payment_application a ON a.deposit_id = d.id
             WHERE d.id = NEW.deposit_id GROUP BY d.amount;
        END IF;
        SELECT c.amount - coalesce(sum(a.amount), 0) INTO charged
          FROM ledger.charge c LEFT JOIN ledger.payment_application a ON a.charge_id = c.id
         WHERE c.id = NEW.charge_id GROUP BY c.amount;
        IF paid < 0 OR charged < 0 THEN
            RAISE EXCEPTION 'application exceeds the payment or the charge'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE CONSTRAINT TRIGGER payment_application_limits
        AFTER INSERT OR UPDATE ON ledger.payment_application
        DEFERRABLE INITIALLY IMMEDIATE
        FOR EACH ROW EXECUTE FUNCTION ledger.check_application();

    -- What remains open on each charge, from the applications.
    CREATE VIEW ledger.open_charge WITH (security_invoker = true) AS
    SELECT c.*, c.amount - coalesce(sum(a.amount), 0) AS open_amount
      FROM ledger.charge c LEFT JOIN ledger.payment_application a ON a.charge_id = c.id
     GROUP BY c.id;

    -- Late fees ----------------------------------------------------------------------------

    CREATE TABLE agreement.late_fee_policy (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        grace_days    integer NOT NULL CHECK (grace_days >= 0),
        amount        numeric(12, 2) NOT NULL CHECK (amount > 0),
        applies_to    text[] NOT NULL DEFAULT '{lot_rent}',
        effective     daterange NOT NULL CHECK (NOT isempty(effective)),
        CONSTRAINT late_fee_policy_one EXCLUDE USING gist (
            agreement_id WITH =, effective WITH &&)
    );
    COMMENT ON TABLE agreement.late_fee_policy IS
        'The lease''s late-fee term: one fee per charge left open past its due date plus the '
        'grace days. Whether a fee is lawful in the jurisdiction is checked by counsel at '
        'lease review; the platform applies the term the lease states.';

    -- Security deposits --------------------------------------------------------------------

    CREATE TABLE ledger.deposit (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id       uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id           uuid NOT NULL REFERENCES identity.party (id),
        bank_account_id    uuid NOT NULL REFERENCES ledger.bank_account (id),
        amount             numeric(12, 2) NOT NULL CHECK (amount > 0),
        received_on        date NOT NULL,
        transaction_id     integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        -- settlement
        occupancy_ended_on date,
        statement_due      date,     -- the earlier of the canon target and the statute
        return_due         date,     -- the statute's last day to return or sue
        settled_on         date,
        refund_amount      numeric(12, 2) CHECK (refund_amount >= 0),
        settlement_txn_id  integer UNIQUE REFERENCES ledger.transaction (id),
        statement_document uuid REFERENCES governance.document (id),
        CHECK ((settled_on IS NULL) = (settlement_txn_id IS NULL))
    );

    CREATE FUNCTION ledger.check_deposit_account() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT (SELECT is_trust FROM ledger.bank_account WHERE id = NEW.bank_account_id) THEN
            RAISE EXCEPTION 'a security deposit is held in a trust account'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER deposit_trust_account
        BEFORE INSERT OR UPDATE OF bank_account_id ON ledger.deposit
        FOR EACH ROW EXECUTE FUNCTION ledger.check_deposit_account();

    ALTER TABLE ledger.payment_application ADD CONSTRAINT payment_application_deposit_fk
        FOREIGN KEY (deposit_id) REFERENCES ledger.deposit (id);

    CREATE TABLE ledger.deposit_deduction (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        deposit_id   uuid NOT NULL REFERENCES ledger.deposit (id),
        kind         text NOT NULL CHECK (kind IN ('damage', 'unpaid_rent', 'other_charge')),
        description  text NOT NULL CHECK (length(btrim(description)) >= 10),
        amount       numeric(12, 2) NOT NULL CHECK (amount > 0),
        charge_id    uuid REFERENCES ledger.charge (id),
        evidence     uuid[] NOT NULL DEFAULT '{}',   -- governance.document ids (photographs)
        resident_told_on date,
        -- D05 v73 §07: every deduction rests on a specific basis, damage is photographed,
        -- and no deduction appears that a person has not told the resident about first.
        CONSTRAINT deduction_damage_photographed CHECK (
            kind <> 'damage' OR cardinality(evidence) > 0),
        CONSTRAINT deduction_unpaid_rent_names_charge CHECK (
            kind <> 'unpaid_rent' OR charge_id IS NOT NULL)
    );

    CREATE TRIGGER deposit_refuse_delete BEFORE DELETE ON ledger.deposit
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();
    CREATE TRIGGER charge_refuse_delete BEFORE DELETE ON ledger.charge
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Credit it instead.');
    CREATE TRIGGER payment_refuse_delete BEFORE DELETE ON ledger.payment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Reverse it instead.');

    -- Rules and standards ----------------------------------------------------------------------

    INSERT INTO governance.jurisdiction_rule (jurisdiction, topic, applies_to, rule_text, value,
        source_citation, source_url, verified_on, confidence, effective) VALUES
    ('US-MI', 'deposit.scope', '{lot_lease,residential_lease}',
     'The Security Deposit Act''s "rental unit" includes mobile home spaces.',
     '{"includes_mobile_home_spaces": true}',
     'Security Deposit Act, 1972 PA 348, MCL 554.601(c)',
     'https://www.legislature.mi.gov/documents/mcl/pdf/MCL-ACT-348-OF-1972.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)'),
    ('US-MI', 'deposit.max_months_rent', '{lot_lease,residential_lease}',
     'A security deposit shall not exceed 1 1/2 months'' rent.',
     '{"months": 1.5}', 'MCL 554.602',
     'https://www.legislature.mi.gov/documents/mcl/pdf/mcl-554-602.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)'),
    ('US-MI', 'deposit.holding', '{lot_lease,residential_lease}',
     'Deposits are held in a regulated financial institution unless the landlord files a cash '
     'or surety bond with the secretary of state.',
     '{"regulated_financial_institution": true}', 'MCL 554.604(1)',
     'https://www.legislature.mi.gov/documents/mcl/pdf/MCL-ACT-348-OF-1972.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)'),
    ('US-MI', 'deposit.forwarding_address_days', '{lot_lease,residential_lease}',
     'The tenant gives a written forwarding address within 4 days after termination of '
     'occupancy.', '{"days": 4}', 'MCL 554.611',
     'https://www.legislature.mi.gov/documents/mcl/pdf/MCL-ACT-348-OF-1972.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)'),
    ('US-MI', 'deposit.itemized_notice_days', '{lot_lease,residential_lease}',
     'Within 30 days after termination of occupancy the landlord mails an itemized list of '
     'damages claimed, with the balance; the tenant has 7 days to respond.',
     '{"days": 30, "tenant_response_days": 7}', 'MCL 554.609',
     'https://www.legislature.mi.gov/documents/mcl/pdf/MCL-ACT-348-OF-1972.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)'),
    ('US-MI', 'deposit.return_or_sue_days', '{lot_lease,residential_lease}',
     'Within 45 days after termination of occupancy the landlord returns the balance or '
     'commences an action for damages claimed.', '{"days": 45}', 'MCL 554.613(1)',
     'https://legislature.mi.gov/documents/mcl/pdf/mcl-554-613.pdf',
     '2026-12-05', 'confirmed', '[1972-01-01,)');

    INSERT INTO governance.standard (code, name, domain, response_target, response_act,
        accountable_seat, canon_document, canon_version, canon_section, canon_text, effective)
    VALUES
    ('departure.deposit_statement', 'Itemized deposit statement to the departing resident',
     'service_response', '21 days', 'complete', 'General Manager', 'D05', 'v73', '§07',
     'The canon''s internal target is 21 days; where state law sets a shorter deadline, the '
     'law governs.', '[2026-08-29,)'),
    ('departure.deposit_dispute', 'Deposit dispute conversation scheduled', 'service_response',
     '48 hours', 'respond', 'General Manager', 'D05', 'v73', '§07',
     'If a resident contests a deduction, the manager schedules a conversation within 48 '
     'hours.', '[2026-08-29,)');

    -- Audit, grants, row-level security ---------------------------------------------------------

    CREATE TRIGGER charge_audit AFTER INSERT ON ledger.charge
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER payment_audit AFTER INSERT ON ledger.payment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER deposit_audit AFTER INSERT OR UPDATE ON ledger.deposit
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER deposit_deduction_audit AFTER INSERT ON ledger.deposit_deduction
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT ON ledger.bank_account, ledger.charge, ledger.payment,
        ledger.payment_application, ledger.open_charge, ledger.deposit,
        ledger.deposit_deduction TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ledger.bank_account, ledger.charge, ledger.payment,
        ledger.payment_application, ledger.deposit, ledger.deposit_deduction
        TO upp_ledger_writer;
    GRANT SELECT, INSERT, UPDATE ON agreement.late_fee_policy TO upp_app;

    ALTER TABLE ledger.bank_account ENABLE ROW LEVEL SECURITY;
    CREATE POLICY bank_account_team ON ledger.bank_account FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY bank_account_writer ON ledger.bank_account TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    for table in ("charge", "payment"):
        op.execute(
            f"""
        ALTER TABLE ledger.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON ledger.{table} FOR SELECT TO upp_app
            USING (property_id = ANY ((SELECT governance.team_entities())::uuid[])
                   OR party_id = (SELECT governance.actor_party()));
        CREATE POLICY {table}_writer ON ledger.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )
    for table, key in (
        ("deposit", "agreement_id"),
        ("late_fee_policy", "agreement_id"),
    ):
        schema = "agreement" if table == "late_fee_policy" else "ledger"
        op.execute(
            f"""
        ALTER TABLE {schema}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON {schema}.{table} FOR SELECT TO upp_app
            USING (agreement.in_scope({key}, (SELECT governance.team_entities())::uuid[])
                   OR agreement.party_on({key}, (SELECT governance.actor_party())));
        CREATE POLICY {table}_writer ON {schema}.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )
    op.execute(
        """
    CREATE POLICY late_fee_policy_team_write ON agreement.late_fee_policy FOR INSERT TO upp_app
        WITH CHECK (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]));
    ALTER TABLE ledger.payment_application ENABLE ROW LEVEL SECURITY;
    CREATE POLICY payment_application_read ON ledger.payment_application FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM ledger.charge c WHERE c.id = charge_id));
    CREATE POLICY payment_application_writer ON ledger.payment_application
        TO upp_ledger_writer USING (true) WITH CHECK (true);
    ALTER TABLE ledger.deposit_deduction ENABLE ROW LEVEL SECURITY;
    CREATE POLICY deposit_deduction_read ON ledger.deposit_deduction FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM ledger.deposit d WHERE d.id = deposit_id));
    CREATE POLICY deposit_deduction_writer ON ledger.deposit_deduction
        TO upp_ledger_writer USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
