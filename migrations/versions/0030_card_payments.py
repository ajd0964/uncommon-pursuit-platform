"""Card payments and settlement in our own books: stage 1 of running our own card processing
(decision 0033).

A card payment is a payment intent that moves through the states the card networks use:
created, then authorized or declined; an authorized intent is captured or voided; a captured
intent is settled, refunded or charged back. Every step is written once to
payments.intent_event. Capture is when the household is credited: the payment is recorded in
ledger.payment against the community's card clearing account, never its operating bank,
because the money has not arrived yet.

The acquirer's settlement file is the proof that it has. Each file is one deposit, recorded
once in payments.settlement, with one payments.settlement_line per sale, refund or
chargeback in it. A line that names a captured intent for the same amount is matched; any
other line is an exception for the office. The deposit is posted as one journal entry: card
clearing credited with the gross, the operating bank debited with the net, and card
processing fees debited with the fees.

The platform never holds the money: the acquirer settles straight to each community's own
account (the design memo, 2026-12-08). A card number is never stored; the processor's token
is, and the last four digits for the receipt.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-08
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- The card clearing account: where captured card money waits for its settlement.
    ALTER TABLE ledger.bank_account DROP CONSTRAINT bank_account_purpose_check;
    ALTER TABLE ledger.bank_account ADD CONSTRAINT bank_account_purpose_check CHECK (
        purpose IN ('operating', 'security_deposits', 'escrow', 'reserve', 'card_clearing'));

    CREATE SCHEMA payments;
    GRANT USAGE ON SCHEMA payments TO upp_app, upp_ledger_writer;

    CREATE TABLE payments.intent (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id     uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id    uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id        uuid NOT NULL REFERENCES identity.party (id),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        method          text NOT NULL CHECK (method IN ('card', 'debit_card')),
        status          text NOT NULL DEFAULT 'created' CHECK (status IN ('created',
                            'authorized', 'declined', 'voided', 'captured', 'settled',
                            'refunded', 'charged_back')),
        processor       text NOT NULL CHECK (btrim(processor) <> ''),
        processor_ref   text UNIQUE CHECK (processor_ref IS NULL OR btrim(processor_ref) <> ''),
        token           text NOT NULL CHECK (btrim(token) <> ''),
        card_brand      text,
        card_last4      char(4) CHECK (card_last4 IS NULL OR card_last4 ~ '^[0-9]{4}$'),
        decline_reason  text,
        payment_id      uuid UNIQUE REFERENCES ledger.payment (id),
        returned_charge_id uuid UNIQUE REFERENCES ledger.charge (id),
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        status_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        -- A card number is never stored (D16 §08): only the processor's token.
        CONSTRAINT intent_no_card_number CHECK (token !~ '[0-9]{13,19}'),
        CHECK (status NOT IN ('captured', 'settled', 'refunded', 'charged_back')
               OR payment_id IS NOT NULL),
        CHECK (status NOT IN ('refunded', 'charged_back') OR returned_charge_id IS NOT NULL)
    );
    CREATE INDEX intent_agreement ON payments.intent (agreement_id, created_at DESC);
    COMMENT ON TABLE payments.intent IS
        'One card payment from a household, from authorization to settlement. Only its '
        'status moves, and only forward along the card networks'' path.';

    CREATE FUNCTION payments.intent_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        allowed text[];
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a card payment is never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.id, NEW.property_id, NEW.agreement_id, NEW.party_id, NEW.amount, NEW.method,
            NEW.processor, NEW.token, NEW.created_at, NEW.created_by)
           IS DISTINCT FROM
           (OLD.id, OLD.property_id, OLD.agreement_id, OLD.party_id, OLD.amount, OLD.method,
            OLD.processor, OLD.token, OLD.created_at, OLD.created_by)
           OR (OLD.processor_ref IS NOT NULL AND NEW.processor_ref IS DISTINCT FROM OLD.processor_ref)
           OR (OLD.payment_id IS NOT NULL AND NEW.payment_id IS DISTINCT FROM OLD.payment_id)
        THEN
            RAISE EXCEPTION 'a card payment is recorded once; only its status moves on'
                USING ERRCODE = 'restrict_violation';
        END IF;
        allowed := CASE OLD.status
            WHEN 'created' THEN ARRAY['authorized', 'declined']
            WHEN 'authorized' THEN ARRAY['captured', 'voided']
            WHEN 'captured' THEN ARRAY['settled', 'refunded', 'charged_back']
            WHEN 'settled' THEN ARRAY['refunded', 'charged_back']
            ELSE ARRAY[]::text[] END;
        IF NEW.status IS DISTINCT FROM OLD.status AND NOT NEW.status = ANY (allowed) THEN
            RAISE EXCEPTION 'a card payment cannot go from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.status_at := clock_timestamp();
        RETURN NEW;
    END $$;
    CREATE TRIGGER intent_change BEFORE UPDATE OR DELETE ON payments.intent
        FOR EACH ROW EXECUTE FUNCTION payments.intent_change();
    CREATE TRIGGER intent_audit AFTER INSERT OR UPDATE ON payments.intent
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE payments.intent_event (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        intent_id   uuid NOT NULL REFERENCES payments.intent (id),
        property_id uuid NOT NULL REFERENCES entity.entity (id),
        kind        text NOT NULL CHECK (kind IN ('created', 'authorized', 'declined',
                        'voided', 'captured', 'settled', 'refunded', 'charged_back')),
        amount      numeric(12, 2) NOT NULL CHECK (amount > 0),
        detail      text,
        at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        by          text DEFAULT governance.current_actor()
    );
    CREATE INDEX intent_event_intent ON payments.intent_event (intent_id, at);
    CREATE TRIGGER intent_event_append_only BEFORE UPDATE OR DELETE ON payments.intent_event
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE payments.settlement (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id        uuid NOT NULL REFERENCES entity.entity (id),
        bank_account_id    uuid NOT NULL REFERENCES ledger.bank_account (id),
        clearing_account_id uuid NOT NULL REFERENCES ledger.bank_account (id),
        processor          text NOT NULL CHECK (btrim(processor) <> ''),
        batch_ref          text NOT NULL CHECK (btrim(batch_ref) <> ''),
        deposit_on         date NOT NULL,
        gross              numeric(12, 2) NOT NULL,
        fees               numeric(12, 2) NOT NULL CHECK (fees >= 0),
        net                numeric(12, 2) NOT NULL CHECK (net > 0),
        file_name          text,
        transaction_id     integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by         text DEFAULT governance.current_actor(),
        UNIQUE (processor, batch_ref),
        CHECK (net = gross - fees)
    );
    CREATE INDEX settlement_property ON payments.settlement (property_id, deposit_on DESC);
    CREATE TRIGGER settlement_append_only BEFORE UPDATE OR DELETE ON payments.settlement
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER settlement_audit AFTER INSERT ON payments.settlement
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE payments.settlement_line (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        settlement_id  uuid NOT NULL REFERENCES payments.settlement (id),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        processor_ref  text NOT NULL CHECK (btrim(processor_ref) <> ''),
        kind           text NOT NULL CHECK (kind IN ('sale', 'refund', 'chargeback')),
        amount         numeric(12, 2) NOT NULL CHECK (amount > 0),
        fee            numeric(12, 2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
        intent_id      uuid REFERENCES payments.intent (id),
        exception      text CHECK (exception IS NULL OR btrim(exception) <> ''),
        CHECK (intent_id IS NOT NULL OR exception IS NOT NULL),
        UNIQUE (settlement_id, processor_ref, kind)
    );
    CREATE INDEX settlement_line_settlement ON payments.settlement_line (settlement_id);
    CREATE TRIGGER settlement_line_append_only BEFORE UPDATE OR DELETE ON payments.settlement_line
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    COMMENT ON TABLE payments.settlement_line IS
        'One sale, refund or chargeback in a settlement file. Matched when it names a card '
        'payment for the same amount; otherwise it carries the exception the office sees.';

    GRANT SELECT ON payments.intent, payments.intent_event, payments.settlement,
        payments.settlement_line TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON payments.intent TO upp_ledger_writer;
    GRANT SELECT, INSERT ON payments.intent_event, payments.settlement,
        payments.settlement_line TO upp_ledger_writer;
    """
    )
    for table in ("intent", "intent_event", "settlement", "settlement_line"):
        extra = (
            " OR party_id = (SELECT governance.actor_party())" if table == "intent" else ""
        )
        op.execute(
            f"""
        ALTER TABLE payments.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON payments.{table} FOR SELECT TO upp_app
            USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]){extra});
        CREATE POLICY {table}_writer ON payments.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
