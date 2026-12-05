"""Electronic bank reconciliation (F05.06).

- ledger.bank_statement and ledger.bank_line: a statement imported from the bank's file
  (OFX or CSV), its opening and closing balances, and each line, kept once by the bank's own
  transaction id.
- ledger.bank_match: which journal postings to the bank account each bank line clears; a
  batch deposit clears several. Matched amounts must equal the bank line exactly.
- ledger.reconciliation: the statement balance, the book balance, what is outstanding and
  the difference; complete only at a difference of zero with every bank line matched, and
  fixed once complete.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-05
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE ledger.bank_statement (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        bank_account_id  uuid NOT NULL REFERENCES ledger.bank_account (id),
        period           daterange NOT NULL CHECK (NOT isempty(period)
                                                   AND NOT lower_inf(period)
                                                   AND NOT upper_inf(period)),
        opening_balance  numeric(14, 2) NOT NULL,
        closing_balance  numeric(14, 2) NOT NULL,
        source           text NOT NULL CHECK (source IN ('ofx', 'csv', 'bai2', 'manual')),
        source_document  uuid REFERENCES governance.document (id),
        imported_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        imported_by      text DEFAULT governance.current_actor(),
        CONSTRAINT bank_statement_no_overlap
            EXCLUDE USING gist (bank_account_id WITH =, period WITH &&)
    );
    COMMENT ON TABLE ledger.bank_statement IS
        'A bank statement as the bank sent it. Periods for one account never overlap.';

    CREATE TABLE ledger.bank_line (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        statement_id     uuid NOT NULL REFERENCES ledger.bank_statement (id),
        bank_account_id  uuid NOT NULL REFERENCES ledger.bank_account (id),
        posted_on        date NOT NULL,
        amount           numeric(14, 2) NOT NULL CHECK (amount <> 0),
        description      text NOT NULL DEFAULT '',
        bank_reference   text NOT NULL CHECK (btrim(bank_reference) <> ''),
        UNIQUE (bank_account_id, bank_reference)
    );
    COMMENT ON COLUMN ledger.bank_line.bank_reference IS
        'The bank''s own transaction id (OFX FITID); a line imported twice is refused.';

    CREATE FUNCTION ledger.bank_line_in_statement() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        st ledger.bank_statement;
    BEGIN
        SELECT * INTO st FROM ledger.bank_statement WHERE id = NEW.statement_id;
        IF st.bank_account_id <> NEW.bank_account_id OR NOT st.period @> NEW.posted_on THEN
            RAISE EXCEPTION 'a bank line belongs to its statement''s account and period'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER bank_line_in_statement BEFORE INSERT OR UPDATE ON ledger.bank_line
        FOR EACH ROW EXECUTE FUNCTION ledger.bank_line_in_statement();

    -- The journal's lines on a bank account's ledger account.
    CREATE VIEW ledger.bank_book_line WITH (security_invoker = true) AS
    SELECT b.id AS bank_account_id, j.transaction_id, j.transaction_date::date AS posted_on,
           sum(j.signed_amount) AS amount
      FROM ledger.bank_account b
      JOIN ledger.journal_line j ON j.account_id = b.ledger_account_id
     GROUP BY b.id, j.transaction_id, j.transaction_date::date;

    CREATE TABLE ledger.bank_match (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        bank_line_id     uuid NOT NULL REFERENCES ledger.bank_line (id),
        bank_account_id  uuid NOT NULL REFERENCES ledger.bank_account (id),
        transaction_id   integer NOT NULL REFERENCES ledger.transaction (id),
        amount           numeric(14, 2) NOT NULL,
        rule             text NOT NULL CHECK (rule IN ('exact', 'same_day_batch', 'manual')),
        matched_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        matched_by       text DEFAULT governance.current_actor(),
        UNIQUE (bank_account_id, transaction_id)
    );

    -- A match clears the posting's whole amount on the account, and a bank line's matches
    -- add to exactly its amount; checked at commit so a batch can be built row by row.
    CREATE FUNCTION ledger.check_bank_match() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        line ledger.bank_line;
        book numeric;
        matched numeric;
    BEGIN
        SELECT * INTO line FROM ledger.bank_line WHERE id = NEW.bank_line_id;
        IF line.bank_account_id <> NEW.bank_account_id THEN
            RAISE EXCEPTION 'a bank line matches postings to its own account'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT amount INTO book FROM ledger.bank_book_line
         WHERE bank_account_id = NEW.bank_account_id AND transaction_id = NEW.transaction_id;
        IF book IS NULL OR book <> NEW.amount THEN
            RAISE EXCEPTION 'posting % does not move % on this bank account',
                NEW.transaction_id, NEW.amount USING ERRCODE = 'check_violation';
        END IF;
        SELECT sum(amount) INTO matched FROM ledger.bank_match WHERE bank_line_id = line.id;
        IF matched <> line.amount THEN
            RAISE EXCEPTION 'bank line % of % is matched to postings totalling %',
                line.bank_reference, line.amount, matched USING ERRCODE = 'check_violation';
        END IF;
        RETURN NULL;
    END $$;
    CREATE CONSTRAINT TRIGGER bank_match_balances AFTER INSERT ON ledger.bank_match
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION ledger.check_bank_match();

    CREATE TABLE ledger.reconciliation (
        id                    uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        statement_id          uuid NOT NULL UNIQUE REFERENCES ledger.bank_statement (id),
        bank_account_id       uuid NOT NULL REFERENCES ledger.bank_account (id),
        statement_balance     numeric(14, 2) NOT NULL,
        book_balance          numeric(14, 2) NOT NULL,
        deposits_in_transit   numeric(14, 2) NOT NULL,
        outstanding_payments  numeric(14, 2) NOT NULL,
        unmatched_bank_lines  integer NOT NULL,
        difference            numeric(14, 2) NOT NULL,
        completed_at          timestamptz,
        completed_by          text,
        CONSTRAINT reconciliation_complete_only_when_tied CHECK (
            completed_at IS NULL OR (difference = 0 AND unmatched_bank_lines = 0
                                     AND completed_by IS NOT NULL))
    );
    COMMENT ON TABLE ledger.reconciliation IS
        'Statement balance + deposits in transit + outstanding payments (negative) = book '
        'balance. Complete only at a zero difference with every bank line matched.';

    -- The figures, computed from the statement and the journal as of the statement's end.
    CREATE FUNCTION ledger.reconciliation_figures(p_statement uuid)
    RETURNS TABLE (statement_balance numeric, book_balance numeric,
                   deposits_in_transit numeric, outstanding_payments numeric,
                   unmatched_bank_lines integer, statement_lines_total numeric,
                   opening_balance numeric, difference numeric)
    LANGUAGE sql STABLE AS $$
        WITH st AS (SELECT * FROM ledger.bank_statement WHERE id = p_statement),
        book AS (
            SELECT bl.* FROM ledger.bank_book_line bl, st
             WHERE bl.bank_account_id = st.bank_account_id
               AND bl.posted_on < upper(st.period)),
        open_book AS (
            SELECT b.* FROM book b
             WHERE NOT EXISTS (SELECT 1 FROM ledger.bank_match m
                                WHERE m.bank_account_id = b.bank_account_id
                                  AND m.transaction_id = b.transaction_id)),
        figures AS (
            SELECT st.closing_balance AS statement_balance,
                   (SELECT coalesce(sum(amount), 0) FROM book) AS book_balance,
                   (SELECT coalesce(sum(amount), 0) FROM open_book WHERE amount > 0)
                       AS deposits_in_transit,
                   (SELECT coalesce(sum(amount), 0) FROM open_book WHERE amount < 0)
                       AS outstanding_payments,
                   (SELECT count(*)::integer FROM ledger.bank_line l
                     WHERE l.statement_id = st.id
                       AND NOT EXISTS (SELECT 1 FROM ledger.bank_match m
                                        WHERE m.bank_line_id = l.id)) AS unmatched_bank_lines,
                   (SELECT coalesce(sum(amount), 0) FROM ledger.bank_line l
                     WHERE l.statement_id = st.id) AS statement_lines_total,
                   st.opening_balance
              FROM st)
        SELECT f.statement_balance, f.book_balance, f.deposits_in_transit,
               f.outstanding_payments, f.unmatched_bank_lines, f.statement_lines_total,
               f.opening_balance,
               f.book_balance - (f.statement_balance + f.deposits_in_transit
                                 + f.outstanding_payments) AS difference
          FROM figures f
    $$;

    CREATE FUNCTION ledger.reconciliation_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.completed_at IS NOT NULL THEN
            RAISE EXCEPTION 'a completed reconciliation is the record; it cannot be changed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER reconciliation_fixed BEFORE UPDATE ON ledger.reconciliation
        FOR EACH ROW EXECUTE FUNCTION ledger.reconciliation_fixed();
    CREATE TRIGGER reconciliation_refuse_delete BEFORE DELETE ON ledger.reconciliation
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();

    -- Once a statement is reconciled, its lines and matches are fixed too.
    CREATE FUNCTION ledger.reconciled_lines_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        stmt uuid;
    BEGIN
        IF TG_TABLE_NAME = 'bank_line' THEN
            stmt := OLD.statement_id;
        ELSE
            SELECT statement_id INTO stmt FROM ledger.bank_line WHERE id = OLD.bank_line_id;
        END IF;
        IF EXISTS (SELECT 1 FROM ledger.reconciliation
                    WHERE statement_id = stmt AND completed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'the statement is reconciled; its lines and matches are fixed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    END $$;
    CREATE TRIGGER bank_line_fixed BEFORE UPDATE OR DELETE ON ledger.bank_line
        FOR EACH ROW EXECUTE FUNCTION ledger.reconciled_lines_fixed();
    CREATE TRIGGER bank_match_fixed BEFORE UPDATE OR DELETE ON ledger.bank_match
        FOR EACH ROW EXECUTE FUNCTION ledger.reconciled_lines_fixed();

    CREATE TRIGGER bank_statement_audit AFTER INSERT OR UPDATE ON ledger.bank_statement
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER bank_match_audit AFTER INSERT OR UPDATE ON ledger.bank_match
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER reconciliation_audit AFTER INSERT OR UPDATE ON ledger.reconciliation
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT ON ledger.bank_statement, ledger.bank_line, ledger.bank_match,
        ledger.reconciliation, ledger.bank_book_line TO upp_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ledger.bank_statement, ledger.bank_line,
        ledger.bank_match, ledger.reconciliation TO upp_ledger_writer;
    GRANT SELECT ON ledger.bank_book_line TO upp_ledger_writer;
    """
    )
    for table in ("bank_statement", "bank_line", "bank_match", "reconciliation"):
        op.execute(
            f"""
        ALTER TABLE ledger.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON ledger.{table} FOR SELECT TO upp_app
            USING (EXISTS (SELECT 1 FROM ledger.bank_account b
                            WHERE b.id = bank_account_id));
        CREATE POLICY {table}_writer ON ledger.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
