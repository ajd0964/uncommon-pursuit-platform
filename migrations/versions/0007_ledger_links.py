"""Link the ledger to the rest of the platform.

- ledger.entity_book: each platform entity keeps exactly one set of books in the journal.
- ledger.posting_context: the dimensions that make every posted transaction findable from
  anywhere (property, space, party, agreement, subledger, folio window). Subledgers are
  views over the one journal through this table, never copies.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-04
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE ledger.entity_book (
        entity_id        uuid PRIMARY KEY REFERENCES entity.entity (id),
        ledger_entity_id integer NOT NULL UNIQUE REFERENCES ledger.entity (id),
        opened_at        timestamptz NOT NULL DEFAULT clock_timestamp()
    );

    CREATE TYPE ledger.subledger AS ENUM (
        'receivables', 'folio', 'city_ledger', 'payables', 'security_deposits', 'trust',
        'home_loans', 'recoveries', 'utility_recovery', 'owner', 'investor_capital',
        'intercompany', 'general'
    );

    CREATE TABLE ledger.posting_context (
        transaction_id  integer PRIMARY KEY REFERENCES ledger.transaction (id),
        subledger       ledger.subledger NOT NULL,
        property_id     uuid REFERENCES entity.entity (id),
        space_id        uuid REFERENCES inventory.space (id),
        party_id        uuid REFERENCES identity.party (id),
        agreement_id    uuid,  -- references agreement.agreement once that domain is built
        folio_window    text,
        counterpart_transaction_id integer REFERENCES ledger.transaction (id),
        CONSTRAINT posting_context_folio_window
            CHECK ((subledger IN ('folio', 'city_ledger')) OR folio_window IS NULL),
        CONSTRAINT posting_context_intercompany_pair
            CHECK ((subledger = 'intercompany') = (counterpart_transaction_id IS NOT NULL))
    );
    CREATE INDEX posting_context_party ON ledger.posting_context (party_id, subledger);
    CREATE INDEX posting_context_agreement ON ledger.posting_context (agreement_id);

    -- The context of a posted transaction is part of the record.
    CREATE FUNCTION ledger.guard_posting_context() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF ledger.is_posted(OLD.transaction_id) THEN
            RAISE EXCEPTION 'context of posted transaction % cannot be changed',
                OLD.transaction_id USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    END $$;

    CREATE TRIGGER posting_context_guard
        BEFORE UPDATE OR DELETE ON ledger.posting_context
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_posting_context();

    -- Every journal line with its signed amount (debit positive) and its context. Each
    -- posting writes two rows per line (post and folio side); the post side is the line.
    CREATE VIEW ledger.journal_line AS
    SELECT l.id, l.transaction_id, l.transaction_date, l.entity_id AS ledger_entity_id,
           b.entity_id, l.post_account_id AS account_id, a.account_type,
           CASE l.entry_type WHEN 'DEBIT' THEN l.amount ELSE -l.amount END AS signed_amount,
           c.subledger, c.property_id, c.space_id, c.party_id, c.agreement_id,
           c.folio_window
      FROM ledger.ledger l
      JOIN ledger.account a ON a.id = l.post_account_id
      LEFT JOIN ledger.entity_book b ON b.ledger_entity_id = l.entity_id
      LEFT JOIN ledger.posting_context c ON c.transaction_id = l.transaction_id;

    GRANT SELECT ON ledger.entity_book, ledger.posting_context, ledger.journal_line
        TO upp_app, upp_ledger_writer;
    GRANT INSERT ON ledger.entity_book, ledger.posting_context TO upp_ledger_writer;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
