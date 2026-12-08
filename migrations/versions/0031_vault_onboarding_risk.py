"""Card vault, property onboarding and risk rules: stage 2 of running our own card
processing (decision 0034).

The vault (schema vault) holds card numbers sealed under their own key ring (UPP_VAULT_KEYS),
never the platform's data keys. Only the role upp_vault reads or writes it; the application
and ledger roles have no access at all, and every read of a card number is logged. The rest
of the platform sees only the token, the brand, the last four digits and the expiry.

Each community is onboarded as a sponsored merchant (payments.merchant) before it may take
a card: the legal entity, the settlement account, the people who own or control it, and the
expected annual card volume. A community expected above $1,000,000 a year in card volume is
flagged to sign its own agreement with the acquirer (the design memo, 2026-12-08).

Risk rules (payments.risk_rule) are data, checked before a card is sent for authorization.
A payment a rule holds is recorded as declined with the rule's reason.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-08
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'upp_vault') THEN
            CREATE ROLE upp_vault NOLOGIN;
        END IF;
    END $$;

    -- The vault ------------------------------------------------------------------------------

    CREATE SCHEMA vault;
    REVOKE ALL ON SCHEMA vault FROM PUBLIC;
    GRANT USAGE ON SCHEMA vault TO upp_vault;
    GRANT USAGE ON SCHEMA governance TO upp_vault;

    CREATE TABLE vault.card (
        token        text PRIMARY KEY CHECK (token ~ '^tok_v_[A-Za-z0-9_-]{22,}$'),
        party_id     uuid NOT NULL,
        sealed_pan   bytea NOT NULL CHECK (substring(sealed_pan FROM 1 FOR 4) = 'UPE1'::bytea),
        fingerprint  text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
        brand        text NOT NULL CHECK (btrim(brand) <> ''),
        funding      text NOT NULL CHECK (funding IN ('credit', 'debit')),
        last4        char(4) NOT NULL CHECK (last4 ~ '^[0-9]{4}$'),
        exp_month    smallint NOT NULL CHECK (exp_month BETWEEN 1 AND 12),
        exp_year     smallint NOT NULL CHECK (exp_year BETWEEN 2000 AND 2100),
        saved        boolean NOT NULL DEFAULT false,
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        removed_at   timestamptz
    );
    CREATE INDEX card_party ON vault.card (party_id) WHERE removed_at IS NULL;
    CREATE INDEX card_fingerprint ON vault.card (fingerprint);
    COMMENT ON TABLE vault.card IS
        'Card numbers, sealed under the vault key ring. Readable only by upp_vault. The '
        'security code is never stored, sealed or otherwise.';

    -- A card is never changed once sealed; it can only be marked removed.
    CREATE FUNCTION vault.card_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a vaulted card is removed, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.token, NEW.party_id, NEW.sealed_pan, NEW.fingerprint, NEW.brand, NEW.funding,
            NEW.last4, NEW.exp_month, NEW.exp_year, NEW.created_at)
           IS DISTINCT FROM
           (OLD.token, OLD.party_id, OLD.sealed_pan, OLD.fingerprint, OLD.brand, OLD.funding,
            OLD.last4, OLD.exp_month, OLD.exp_year, OLD.created_at)
           OR (OLD.removed_at IS NOT NULL AND NEW.removed_at IS DISTINCT FROM OLD.removed_at)
        THEN
            RAISE EXCEPTION 'a vaulted card is sealed once; it can only be saved or removed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER card_change BEFORE UPDATE OR DELETE ON vault.card
        FOR EACH ROW EXECUTE FUNCTION vault.card_change();

    CREATE TABLE vault.access_event (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        token     text NOT NULL REFERENCES vault.card (token),
        action    text NOT NULL CHECK (action IN ('sealed', 'opened', 'saved', 'removed')),
        purpose   text NOT NULL CHECK (btrim(purpose) <> ''),
        at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        by        text DEFAULT governance.current_actor()
    );
    CREATE INDEX access_event_token ON vault.access_event (token, at);
    CREATE TRIGGER access_event_append_only BEFORE UPDATE OR DELETE ON vault.access_event
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT, INSERT, UPDATE ON vault.card TO upp_vault;
    GRANT SELECT, INSERT ON vault.access_event TO upp_vault;
    GRANT EXECUTE ON FUNCTION governance.current_actor() TO upp_vault;
    GRANT EXECUTE ON FUNCTION governance.uuid_v7() TO upp_vault;

    -- What the rest of the platform may know about a vaulted card: never the number.
    CREATE FUNCTION vault.cards_for(p_party uuid)
    RETURNS TABLE (token text, brand text, funding text, last4 char(4), exp_month smallint,
                   exp_year smallint, saved boolean, created_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, vault AS $$
        SELECT c.token, c.brand, c.funding, c.last4, c.exp_month, c.exp_year, c.saved,
               c.created_at
          FROM vault.card c
         WHERE c.party_id = p_party AND c.removed_at IS NULL
           -- A signed-in person sees only their own cards; system work sees any.
           AND (governance.actor_party() IS NULL OR governance.actor_party() = p_party)
         ORDER BY c.created_at DESC
    $$;
    CREATE FUNCTION vault.card_facts(p_token text)
    RETURNS TABLE (party_id uuid, brand text, funding text, last4 char(4), exp_month smallint,
                   exp_year smallint, removed boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, vault AS $$
        SELECT c.party_id, c.brand, c.funding, c.last4, c.exp_month, c.exp_year,
               c.removed_at IS NOT NULL
          FROM vault.card c WHERE c.token = p_token
           AND (governance.actor_party() IS NULL OR governance.actor_party() = c.party_id)
    $$;
    REVOKE ALL ON FUNCTION vault.cards_for(uuid), vault.card_facts(text) FROM PUBLIC;
    GRANT USAGE ON SCHEMA vault TO upp_app, upp_ledger_writer;
    GRANT EXECUTE ON FUNCTION vault.cards_for(uuid), vault.card_facts(text)
        TO upp_app, upp_ledger_writer;

    -- Sponsored merchants ----------------------------------------------------------------

    CREATE TABLE payments.merchant (
        property_id          uuid PRIMARY KEY REFERENCES entity.entity (id),
        legal_name           text CHECK (legal_name IS NULL OR btrim(legal_name) <> ''),
        doing_business_as    text,
        tax_id_last4         char(4) CHECK (tax_id_last4 IS NULL OR tax_id_last4 ~ '^[0-9]{4}$'),
        settlement_account_id uuid REFERENCES ledger.bank_account (id),
        annual_card_volume   numeric(14, 2) CHECK (annual_card_volume IS NULL
                                                   OR annual_card_volume >= 0),
        largest_payment      numeric(12, 2) CHECK (largest_payment IS NULL OR largest_payment > 0),
        accepts_cards        boolean NOT NULL DEFAULT false,
        direct_agreement     boolean GENERATED ALWAYS AS
                                 (coalesce(annual_card_volume, 0) > 1000000) STORED,
        updated_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by           text DEFAULT governance.current_actor()
    );
    COMMENT ON COLUMN payments.merchant.direct_agreement IS
        'Expected card volume above $1,000,000 a year: the community signs its own agreement '
        'with the acquirer (design memo, 2026-12-08).';

    CREATE TABLE payments.merchant_owner (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES payments.merchant (property_id),
        name          text NOT NULL CHECK (btrim(name) <> ''),
        title         text,
        ownership_pct numeric(5, 2) NOT NULL CHECK (ownership_pct BETWEEN 0 AND 100),
        controls      boolean NOT NULL DEFAULT false,
        added_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by      text DEFAULT governance.current_actor(),
        removed_at    timestamptz
    );
    CREATE INDEX merchant_owner_property ON payments.merchant_owner (property_id)
        WHERE removed_at IS NULL;

    CREATE TRIGGER merchant_audit AFTER INSERT OR UPDATE ON payments.merchant
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER merchant_owner_audit AFTER INSERT OR UPDATE ON payments.merchant_owner
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Risk rules -------------------------------------------------------------------------

    CREATE TABLE payments.risk_rule (
        code        text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]*$'),
        label       text NOT NULL CHECK (btrim(label) <> ''),
        threshold   numeric(12, 4) NOT NULL CHECK (threshold > 0),
        window_hours integer CHECK (window_hours IS NULL OR window_hours > 0),
        active      boolean NOT NULL DEFAULT true
    );
    INSERT INTO payments.risk_rule (code, label, threshold, window_hours) VALUES
        ('attempts_per_household', 'Card attempts by one household', 5, 24),
        ('declines_per_household', 'Declined cards by one household', 3, 24),
        ('cards_per_household', 'Different cards tried by one household', 3, 24),
        ('largest_payment', 'Largest single card payment', 5000, NULL),
        ('dispute_ratio_watch', 'Chargebacks as a share of card sales', 0.0100, 720);
    CREATE TRIGGER risk_rule_audit AFTER INSERT OR UPDATE ON payments.risk_rule
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    ALTER TABLE payments.intent ADD COLUMN card_fingerprint text
        CHECK (card_fingerprint IS NULL OR card_fingerprint ~ '^[0-9a-f]{64}$');
    -- The fingerprint is set at creation, with the rest of the intent.
    CREATE OR REPLACE FUNCTION payments.intent_fingerprint_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.card_fingerprint IS DISTINCT FROM OLD.card_fingerprint THEN
            RAISE EXCEPTION 'a card payment is recorded once; only its status moves on'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER intent_fingerprint_fixed BEFORE UPDATE ON payments.intent
        FOR EACH ROW EXECUTE FUNCTION payments.intent_fingerprint_fixed();

    GRANT SELECT ON payments.merchant, payments.merchant_owner, payments.risk_rule TO upp_app;
    GRANT INSERT, UPDATE ON payments.merchant, payments.merchant_owner TO upp_app;
    GRANT UPDATE (threshold, active) ON payments.risk_rule TO upp_app;
    GRANT SELECT ON payments.merchant, payments.merchant_owner, payments.risk_rule
        TO upp_ledger_writer;
    """
    )
    for table in ("merchant", "merchant_owner"):
        op.execute(
            f"""
        ALTER TABLE payments.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_team ON payments.{table} TO upp_app
            USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
            WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
        CREATE POLICY {table}_writer ON payments.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
