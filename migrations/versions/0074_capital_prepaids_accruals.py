"""Assets and expenses in their periods (decision 0083; GAAP PR 2).

1. Schema `capital`: the fixed asset register (`capital.asset`) and every posting made for an
   asset (`capital.posting`: depreciation by month, impairment, disposal), append-only.
   Land is never depreciated (ASC 360-10-35-4).
2. `payables.prepaid` and `payables.prepaid_posting`: a bill line whose service runs over
   more than one month posts to Prepaid expenses and is amortized month by month (ASC 340-10).
3. `close.adjustment.reversal_transaction_id`: an accrual posted at month end with its
   reversal on the first of the next month.
4. The vendor late-charge account is renamed so it is not mistaken for residents' late fees.

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-11
"""

from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE ledger.subledger ADD VALUE IF NOT EXISTS 'capital'")
    op.execute(
        r"""
    CREATE SCHEMA capital;
    GRANT USAGE ON SCHEMA capital TO upp_app, upp_ledger_writer;

    CREATE TABLE capital.asset (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id          uuid NOT NULL REFERENCES entity.entity (id),
        name               text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 160),
        asset_class        text NOT NULL CHECK (asset_class IN ('land', 'land_improvement',
                               'building', 'building_improvement', 'equipment',
                               'furniture', 'vehicle', 'computer')),
        cost_account       text NOT NULL,
        cost               numeric(14, 2) NOT NULL CHECK (cost > 0),
        salvage            numeric(14, 2) NOT NULL DEFAULT 0 CHECK (salvage >= 0),
        placed_in_service  date NOT NULL,
        life_months        integer CHECK (life_months BETWEEN 12 AND 1200),
        source_bill_id     uuid REFERENCES payables.bill (id),
        disposed_on        date,
        registered_by      uuid REFERENCES identity.party (id),
        created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK ((asset_class = 'land') = (life_months IS NULL)),
        CHECK (salvage < cost),
        CHECK (disposed_on IS NULL OR disposed_on >= placed_in_service)
    );
    CREATE INDEX asset_entity ON capital.asset (entity_id);

    CREATE TABLE capital.posting (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        asset_id        uuid NOT NULL REFERENCES capital.asset (id),
        kind            text NOT NULL CHECK (kind IN ('register', 'depreciation',
                            'impairment', 'disposal')),
        month           date NOT NULL CHECK (extract(day FROM month) = 1),
        amount          numeric(14, 2) NOT NULL,
        transaction_id  integer UNIQUE REFERENCES ledger.transaction (id),
        why             text,
        at              timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE UNIQUE INDEX posting_one_depreciation ON capital.posting (asset_id, month)
        WHERE kind = 'depreciation';
    CREATE FUNCTION capital.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'capital postings are append-only' USING ERRCODE = 'P0001';
    END $$;
    CREATE TRIGGER posting_append_only BEFORE UPDATE OR DELETE ON capital.posting
        FOR EACH ROW EXECUTE FUNCTION capital.refuse_change();

    GRANT SELECT ON capital.asset, capital.posting TO upp_app, upp_ledger_writer;
    GRANT INSERT, UPDATE ON capital.asset TO upp_ledger_writer;
    GRANT INSERT ON capital.posting TO upp_ledger_writer;
    ALTER TABLE capital.asset ENABLE ROW LEVEL SECURITY;
    ALTER TABLE capital.posting ENABLE ROW LEVEL SECURITY;
    CREATE POLICY asset_team ON capital.asset FOR SELECT TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY posting_team ON capital.posting FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM capital.asset a WHERE a.id = asset_id));
    CREATE POLICY asset_ledger ON capital.asset TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY posting_ledger ON capital.posting TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- Prepaid expenses ------------------------------------------------------------------------

    CREATE TABLE payables.prepaid (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        bill_id       uuid NOT NULL REFERENCES payables.bill (id),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        account_name  text NOT NULL,
        description   text,
        total         numeric(14, 2) NOT NULL CHECK (total > 0),
        service       daterange NOT NULL CHECK (NOT isempty(service)),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TABLE payables.prepaid_posting (
        prepaid_id      uuid NOT NULL REFERENCES payables.prepaid (id),
        month           date NOT NULL CHECK (extract(day FROM month) = 1),
        amount          numeric(14, 2) NOT NULL CHECK (amount > 0),
        transaction_id  integer NOT NULL UNIQUE REFERENCES ledger.transaction (id),
        at              timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (prepaid_id, month)
    );
    CREATE TRIGGER prepaid_posting_append_only BEFORE UPDATE OR DELETE
        ON payables.prepaid_posting FOR EACH ROW EXECUTE FUNCTION capital.refuse_change();
    GRANT SELECT ON payables.prepaid, payables.prepaid_posting TO upp_app, upp_ledger_writer;
    GRANT INSERT ON payables.prepaid, payables.prepaid_posting TO upp_ledger_writer;
    ALTER TABLE payables.prepaid ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.prepaid_posting ENABLE ROW LEVEL SECURITY;
    CREATE POLICY prepaid_team ON payables.prepaid FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY prepaid_posting_team ON payables.prepaid_posting FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM payables.prepaid p WHERE p.id = prepaid_id));
    CREATE POLICY prepaid_ledger ON payables.prepaid TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY prepaid_posting_ledger ON payables.prepaid_posting TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- Accruals that reverse ---------------------------------------------------------------

    ALTER TABLE close.adjustment ADD COLUMN reversal_transaction_id integer
        UNIQUE REFERENCES ledger.transaction (id);

    -- The vendor late-charge account, apart from residents' late fees ---------------------

    UPDATE ledger.account SET name = 'Vendor Late Charges And Interest'
     WHERE lower(name) = 'late fees and finance charges';
    UPDATE payables.bill_line SET account_name = 'Vendor late charges and interest'
     WHERE account_name = 'Late fees and finance charges';
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
