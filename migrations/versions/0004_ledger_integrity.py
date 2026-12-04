"""Ledger integrity, enforced in the database.

The library guards posted rows in Python and seals each ledger row with a hash. Anything
that writes to the database directly bypasses the first, and the library's hash links a
row only to the row whose id is one less. Ids come from one sequence shared by every
library record, so the first row of each posting links to nothing and falls back to the
salt: postings are not chained, and deleting a whole posting goes unnoticed. This
migration adds:

1. Posted rows cannot change. A ledger row may be written once and sealed once (the
   library sets its hash immediately after insert) and never updated or deleted again.
   A transaction with ledger rows, and its line items, cannot change in any field that
   affects the books, and none of them can be soft-deleted.
2. No posting into a closed reporting period, and only journal entries into an
   adjusting one, mirroring the library's rule.
3. A real chain. Each sealed ledger row is appended to ledger.chain, in commit order under
   a lock, with a SHA-256 digest of the row and the previous digest. ledger.verify_chain()
   recomputes it and reports any altered, missing or out-of-order row.
4. Roles. upp_ledger_writer alone may write the ledger tables; upp_app reads them. No role
   may write ledger.chain except through the sealing trigger.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-04
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- 1. Posted rows cannot change ----------------------------------------------------

    CREATE FUNCTION ledger.is_posted(p_transaction integer) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        SELECT EXISTS (SELECT 1 FROM ledger.ledger WHERE transaction_id = p_transaction)
    $$;

    CREATE FUNCTION ledger.guard_ledger_row() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'UPDATE'
           AND OLD.hash IS NULL AND NEW.hash IS NOT NULL
           AND (NEW.id, NEW.transaction_date, NEW.entry_type, NEW.amount, NEW.transaction_id,
                NEW.currency_id, NEW.post_account_id, NEW.folio_account_id, NEW.line_item_id,
                NEW.tax_id, NEW.entity_id)
               IS NOT DISTINCT FROM
               (OLD.id, OLD.transaction_date, OLD.entry_type, OLD.amount, OLD.transaction_id,
                OLD.currency_id, OLD.post_account_id, OLD.folio_account_id, OLD.line_item_id,
                OLD.tax_id, OLD.entity_id)
        THEN
            RETURN NEW;  -- the one permitted update: sealing the row with its hash
        END IF;
        RAISE EXCEPTION 'posted ledger row % cannot be %', OLD.id,
            CASE TG_OP WHEN 'DELETE' THEN 'deleted' ELSE 'changed' END
            USING ERRCODE = 'restrict_violation',
                  HINT = 'Correct a posted entry with a reversing transaction.';
    END $$;

    CREATE TRIGGER ledger_guard
        BEFORE UPDATE OR DELETE ON ledger.ledger
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_ledger_row();

    CREATE FUNCTION ledger.guard_posted_transaction() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT ledger.is_posted(OLD.id) THEN
            RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
        END IF;
        IF TG_OP = 'UPDATE'
           AND (NEW.id, NEW.transaction_date, NEW.transaction_no, NEW.transaction_type,
                NEW.main_account_amount, NEW.credited, NEW.compound, NEW.currency_id,
                NEW.account_id, NEW.entity_id)
               IS NOT DISTINCT FROM
               (OLD.id, OLD.transaction_date, OLD.transaction_no, OLD.transaction_type,
                OLD.main_account_amount, OLD.credited, OLD.compound, OLD.currency_id,
                OLD.account_id, OLD.entity_id)
        THEN
            RETURN NEW;  -- narration and reference may still be corrected
        END IF;
        RAISE EXCEPTION 'posted transaction % cannot be %', OLD.id,
            CASE TG_OP WHEN 'DELETE' THEN 'deleted' ELSE 'changed' END
            USING ERRCODE = 'restrict_violation',
                  HINT = 'Correct a posted transaction with a reversing transaction.';
    END $$;

    CREATE TRIGGER transaction_guard
        BEFORE UPDATE OR DELETE ON ledger.transaction
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_posted_transaction();

    CREATE FUNCTION ledger.guard_posted_line_item() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.transaction_id IS NULL OR NOT ledger.is_posted(OLD.transaction_id) THEN
            RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
        END IF;
        IF TG_OP = 'UPDATE'
           AND (NEW.id, NEW.quantity, NEW.amount, NEW.credited, NEW.tax_inclusive,
                NEW.account_id, NEW.transaction_id, NEW.tax_id, NEW.entity_id)
               IS NOT DISTINCT FROM
               (OLD.id, OLD.quantity, OLD.amount, OLD.credited, OLD.tax_inclusive,
                OLD.account_id, OLD.transaction_id, OLD.tax_id, OLD.entity_id)
        THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'line item % of posted transaction % cannot be %',
            OLD.id, OLD.transaction_id,
            CASE TG_OP WHEN 'DELETE' THEN 'deleted' ELSE 'changed' END
            USING ERRCODE = 'restrict_violation';
    END $$;

    CREATE TRIGGER line_item_guard
        BEFORE UPDATE OR DELETE ON ledger.line_item
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_posted_line_item();

    -- Soft deletion lives on the shared recyclable row.
    CREATE FUNCTION ledger.is_protected(p_id integer) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        SELECT EXISTS (SELECT 1 FROM ledger.ledger WHERE id = p_id)
            OR EXISTS (SELECT 1 FROM ledger.ledger WHERE transaction_id = p_id)
            OR EXISTS (SELECT 1 FROM ledger.line_item li
                         JOIN ledger.ledger l ON l.transaction_id = li.transaction_id
                        WHERE li.id = p_id)
    $$;

    CREATE FUNCTION ledger.guard_recyclable() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'UPDATE'
           AND (NEW.deleted_at, NEW.destroyed_at, NEW.recycled_type, NEW.id)
               IS NOT DISTINCT FROM
               (OLD.deleted_at, OLD.destroyed_at, OLD.recycled_type, OLD.id)
        THEN
            RETURN NEW;
        END IF;
        IF ledger.is_protected(OLD.id) THEN
            RAISE EXCEPTION 'posted record % cannot be deleted', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
    END $$;

    CREATE TRIGGER recyclable_guard
        BEFORE UPDATE OR DELETE ON ledger.recyclable
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_recyclable();

    -- 2. Reporting periods --------------------------------------------------------------

    CREATE FUNCTION ledger.guard_period() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        start_month  integer;
        period_year  integer;
        period_state ledger.status;
        txn_type     ledger.transactiontype;
    BEGIN
        SELECT coalesce(year_start, 1) INTO start_month FROM ledger.entity WHERE id = NEW.entity_id;
        period_year := extract(year FROM NEW.transaction_date)::integer
                     - CASE WHEN extract(month FROM NEW.transaction_date) >= start_month
                            THEN 0 ELSE 1 END;
        SELECT rp.status INTO period_state
          FROM ledger.reporting_period rp
          JOIN ledger.recyclable r ON r.id = rp.id
         WHERE rp.entity_id = NEW.entity_id AND rp.calendar_year = period_year
           AND r.deleted_at IS NULL AND r.destroyed_at IS NULL;
        IF period_state = 'CLOSED' THEN
            RAISE EXCEPTION 'reporting period % is closed', period_year
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF period_state = 'ADJUSTING' THEN
            SELECT transaction_type INTO txn_type FROM ledger.transaction
             WHERE id = NEW.transaction_id;
            IF txn_type IS DISTINCT FROM 'JOURNAL_ENTRY' THEN
                RAISE EXCEPTION 'reporting period % is adjusting: only journal entries may post',
                    period_year
                    USING ERRCODE = 'restrict_violation';
            END IF;
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER ledger_period_guard
        BEFORE INSERT ON ledger.ledger
        FOR EACH ROW EXECUTE FUNCTION ledger.guard_period();

    -- 3. The chain ------------------------------------------------------------------------

    CREATE TABLE ledger.chain (
        seq          bigint PRIMARY KEY CHECK (seq > 0),
        ledger_id    integer NOT NULL UNIQUE REFERENCES ledger.ledger (id),
        prev_digest  text NOT NULL,
        digest       text NOT NULL,
        sealed_at    timestamptz NOT NULL DEFAULT clock_timestamp()
    );

    COMMENT ON TABLE ledger.chain IS
        'Append-only hash chain over sealed ledger rows, in commit order. Written only by the '
        'sealing trigger; verified by ledger.verify_chain().';

    -- Every column, NULLs made explicit, so no two different rows serialise alike.
    CREATE FUNCTION ledger.row_text(l ledger.ledger) RETURNS text
    LANGUAGE sql IMMUTABLE AS $$
        SELECT format('%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s',
            l.id, to_char(l.transaction_date, 'YYYY-MM-DD"T"HH24:MI:SS.US'), l.entry_type,
            l.amount, coalesce(l.hash, '-'), l.transaction_id, l.currency_id,
            l.post_account_id, l.folio_account_id, coalesce(l.line_item_id::text, '-'),
            coalesce(l.tax_id::text, '-'), l.entity_id)
    $$;

    CREATE FUNCTION ledger.digest(prev text, l ledger.ledger) RETURNS text
    LANGUAGE sql IMMUTABLE AS $$
        SELECT encode(sha256(convert_to(prev || '|' || ledger.row_text(l), 'UTF8')), 'hex')
    $$;

    CREATE FUNCTION ledger.append_to_chain() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = ledger, pg_temp AS $$
    DECLARE
        last_seq    bigint;
        last_digest text;
    BEGIN
        -- Serialise appends until commit so the chain has one order.
        PERFORM pg_advisory_xact_lock(hashtext('upp.ledger.chain'));
        SELECT seq, digest INTO last_seq, last_digest
          FROM ledger.chain ORDER BY seq DESC LIMIT 1;
        last_seq := coalesce(last_seq, 0);
        last_digest := coalesce(last_digest, 'GENESIS');
        INSERT INTO ledger.chain (seq, ledger_id, prev_digest, digest)
        VALUES (last_seq + 1, NEW.id, last_digest, ledger.digest(last_digest, NEW));
        RETURN NULL;
    END $$;

    CREATE TRIGGER ledger_seal_to_chain
        AFTER UPDATE OF hash ON ledger.ledger
        FOR EACH ROW WHEN (OLD.hash IS NULL AND NEW.hash IS NOT NULL)
        EXECUTE FUNCTION ledger.append_to_chain();

    -- A ledger row left unsealed at commit is refused.
    CREATE FUNCTION ledger.require_seal() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM ledger.chain WHERE ledger_id = NEW.id) THEN
            RAISE EXCEPTION 'ledger row % was not sealed before commit', NEW.id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NULL;
    END $$;

    CREATE CONSTRAINT TRIGGER ledger_require_seal
        AFTER INSERT ON ledger.ledger
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION ledger.require_seal();

    CREATE FUNCTION ledger.refuse_chain_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'the ledger chain is append-only'
            USING ERRCODE = 'restrict_violation';
    END $$;

    CREATE TRIGGER chain_refuse_change
        BEFORE UPDATE OR DELETE ON ledger.chain
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_chain_change();

    CREATE FUNCTION ledger.verify_chain()
    RETURNS TABLE (seq bigint, ledger_id integer, problem text)
    LANGUAGE sql STABLE AS $$
        WITH c AS (
            SELECT c.*, lag(c.digest) OVER (ORDER BY c.seq) AS expected_prev,
                   row_number() OVER (ORDER BY c.seq) AS n
              FROM ledger.chain c
        )
        SELECT c.seq, c.ledger_id, 'sequence gap before this link'
          FROM c WHERE c.seq <> c.n
        UNION ALL
        SELECT c.seq, c.ledger_id, 'previous digest does not match the prior link'
          FROM c WHERE c.prev_digest <> coalesce(c.expected_prev, 'GENESIS')
        UNION ALL
        SELECT c.seq, c.ledger_id, 'ledger row is missing'
          FROM c LEFT JOIN ledger.ledger l ON l.id = c.ledger_id WHERE l.id IS NULL
        UNION ALL
        SELECT c.seq, c.ledger_id, 'ledger row differs from what was sealed'
          FROM c JOIN ledger.ledger l ON l.id = c.ledger_id
         WHERE ledger.digest(c.prev_digest, l) <> c.digest
        UNION ALL
        SELECT NULL, l.id, 'ledger row is not in the chain'
          FROM ledger.ledger l LEFT JOIN ledger.chain c ON c.ledger_id = l.id
         WHERE c.ledger_id IS NULL
        ORDER BY 1 NULLS LAST, 2
    $$;

    -- 4. Roles ----------------------------------------------------------------------------

    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'upp_ledger_writer') THEN
            CREATE ROLE upp_ledger_writer NOLOGIN;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'upp_app') THEN
            CREATE ROLE upp_app NOLOGIN;
        END IF;
    END $$;

    REVOKE ALL ON ALL TABLES IN SCHEMA ledger FROM PUBLIC;
    GRANT USAGE ON SCHEMA ledger, governance TO upp_app, upp_ledger_writer;
    GRANT SELECT ON ALL TABLES IN SCHEMA ledger TO upp_app, upp_ledger_writer;
    GRANT INSERT, UPDATE ON ALL TABLES IN SCHEMA ledger TO upp_ledger_writer;
    GRANT DELETE ON ledger.assignment TO upp_ledger_writer;  -- the library erases these
    REVOKE INSERT, UPDATE ON ledger.chain FROM upp_ledger_writer;
    GRANT USAGE ON ALL SEQUENCES IN SCHEMA ledger TO upp_ledger_writer;

    GRANT USAGE ON SCHEMA entity TO upp_app, upp_ledger_writer;
    GRANT SELECT ON ALL TABLES IN SCHEMA entity TO upp_app, upp_ledger_writer;
    GRANT INSERT, UPDATE ON ALL TABLES IN SCHEMA entity TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
