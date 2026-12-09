"""Scale to 100,000 units (decision 0070): the ledger's tables indexed for their lookups,
and the hash chain sharded by entity.

1. Indexes. The accounting library's tables carry no index on any foreign key, so every
   lookup of a transaction's ledger rows, an entity's transactions of one type (which the
   library counts to number each new transaction) or an account's postings read the whole
   table. At 100,000 units that is a full scan of millions of rows inside every posting,
   and posting time grows with the size of the portfolio's history. Each lookup the
   library, the integrity triggers, the journal view and the platform make now has its
   index.
2. One chain per entity. Every sealed ledger row was appended to one chain under one lock
   held to commit, so every posting in the portfolio queued behind every other: a ceiling
   on postings per second that no hardware lifts, and a close or ledger page that verified
   the whole portfolio's chain to vouch for one property. From here each entity's ledger
   rows form their own chain (entity_seq 1, 2, 3 ...) under that entity's own lock. Links
   written before this migration stay exactly as sealed: they are the trunk, verified in
   their global order as before, and every entity's chain starts from a genesis digest that
   commits to the trunk's head, so nothing written before can be changed or dropped without
   breaking every chain written after. Nothing in the chain is rewritten.
3. Verification by entity. ledger.verify_chain(entities) verifies only the named entities'
   chains (all of them, and the trunk, when called with none); ledger.chain_head(entity) is
   the head a close certifies.

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-09
"""

from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- 1. Indexes ----------------------------------------------------------------------------

    CREATE INDEX ledger_transaction ON ledger.ledger (transaction_id);
    CREATE INDEX ledger_entity_account_date
        ON ledger.ledger (entity_id, post_account_id, transaction_date);
    CREATE INDEX ledger_post_account ON ledger.ledger (post_account_id, transaction_date);
    CREATE INDEX ledger_folio_account ON ledger.ledger (folio_account_id);
    CREATE INDEX ledger_line_item ON ledger.ledger (line_item_id);
    CREATE INDEX transaction_entity_type_date
        ON ledger.transaction (entity_id, transaction_type, transaction_date);
    CREATE INDEX transaction_account ON ledger.transaction (account_id);
    CREATE INDEX line_item_transaction ON ledger.line_item (transaction_id);
    CREATE INDEX line_item_account ON ledger.line_item (account_id);
    CREATE INDEX account_entity ON ledger.account (entity_id, account_type);
    CREATE INDEX assignment_transaction ON ledger.assignment (transaction_id);
    CREATE INDEX assignment_assigned ON ledger.assignment (assigned_id, assigned_type);
    CREATE INDEX balance_account ON ledger.balance (account_id);
    CREATE INDEX balance_entity ON ledger.balance (entity_id, reporting_period_id);
    CREATE INDEX posting_context_property ON ledger.posting_context (property_id, subledger);
    CREATE INDEX charge_property_due ON ledger.charge (property_id, due_on);
    CREATE INDEX charge_party ON ledger.charge (party_id);
    CREATE INDEX charge_credit_transaction ON ledger.charge_credit (transaction_id);
    CREATE INDEX posting_context_space ON ledger.posting_context (space_id);
    CREATE INDEX posting_context_counterpart
        ON ledger.posting_context (counterpart_transaction_id);
    CREATE INDEX payment_agreement ON ledger.payment (agreement_id);
    CREATE INDEX payment_party ON ledger.payment (party_id);
    CREATE INDEX payment_property ON ledger.payment (property_id);
    CREATE INDEX payment_application_charge ON ledger.payment_application (charge_id);
    CREATE INDEX payment_application_transaction
        ON ledger.payment_application (transaction_id);
    CREATE INDEX deposit_agreement ON ledger.deposit (agreement_id);
    CREATE INDEX deposit_party ON ledger.deposit (party_id);
    CREATE INDEX deposit_deduction_deposit ON ledger.deposit_deduction (deposit_id);
    CREATE INDEX deposit_deduction_charge ON ledger.deposit_deduction (charge_id);
    CREATE INDEX bank_line_statement ON ledger.bank_line (statement_id);
    CREATE INDEX bank_match_line ON ledger.bank_match (bank_line_id);
    CREATE INDEX bank_match_transaction ON ledger.bank_match (transaction_id);

    -- 2. One chain per entity ---------------------------------------------------------------

    ALTER TABLE ledger.chain
        ADD COLUMN entity_id integer,
        ADD COLUMN entity_seq bigint,
        ADD CONSTRAINT chain_link_whole CHECK ((entity_id IS NULL) = (entity_seq IS NULL)),
        ADD CONSTRAINT chain_entity_seq_positive CHECK (entity_seq > 0);
    CREATE UNIQUE INDEX chain_entity_seq ON ledger.chain (entity_id, entity_seq)
        WHERE entity_id IS NOT NULL;

    COMMENT ON COLUMN ledger.chain.entity_id IS
        'The ledger entity whose chain this link belongs to; NULL for the trunk, the single '
        'chain sealed before decision 0070.';

    -- seq stays unique and ordered by sealing; it comes from a sequence, so a rolled-back
    -- posting may leave a gap in it. Gaps are checked in entity_seq, which is gap-free.
    CREATE SEQUENCE ledger.chain_seq OWNED BY ledger.chain.seq;
    SELECT setval('ledger.chain_seq', coalesce((SELECT max(seq) FROM ledger.chain), 0) + 1,
                  false);

    -- The trunk's head when the chain was sharded. One row, written here, never changed.
    CREATE TABLE ledger.chain_trunk (
        one          boolean PRIMARY KEY DEFAULT true CHECK (one),
        head_seq     bigint NOT NULL,
        head_digest  text NOT NULL,
        sharded_at   timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    INSERT INTO ledger.chain_trunk (head_seq, head_digest)
    SELECT coalesce(max(seq), 0),
           coalesce((SELECT digest FROM ledger.chain ORDER BY seq DESC LIMIT 1), 'GENESIS')
      FROM ledger.chain;
    CREATE TRIGGER chain_trunk_refuse_change
        BEFORE UPDATE OR DELETE ON ledger.chain_trunk
        FOR EACH ROW EXECUTE FUNCTION ledger.refuse_chain_change();

    -- Where an entity's chain starts: a digest of the entity and the trunk's head.
    CREATE FUNCTION ledger.shard_genesis(p_entity integer) RETURNS text
    LANGUAGE sql STABLE AS $$
        SELECT encode(sha256(convert_to('GENESIS|' || p_entity || '|' || t.head_digest,
                                        'UTF8')), 'hex')
          FROM ledger.chain_trunk t
    $$;

    CREATE OR REPLACE FUNCTION ledger.append_to_chain() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = ledger, pg_temp AS $$
    DECLARE
        last_seq    bigint;
        last_digest text;
    BEGIN
        -- Serialise appends to this entity's chain until commit; other entities post freely.
        PERFORM pg_advisory_xact_lock(hashtext('upp.ledger.chain'), NEW.entity_id);
        SELECT c.entity_seq, c.digest INTO last_seq, last_digest
          FROM ledger.chain c
         WHERE c.entity_id = NEW.entity_id
         ORDER BY c.entity_seq DESC LIMIT 1;
        last_seq := coalesce(last_seq, 0);
        last_digest := coalesce(last_digest, ledger.shard_genesis(NEW.entity_id));
        INSERT INTO ledger.chain (seq, ledger_id, prev_digest, digest, entity_id, entity_seq)
        VALUES (nextval('ledger.chain_seq'), NEW.id, last_digest,
                ledger.digest(last_digest, NEW), NEW.entity_id, last_seq + 1);
        RETURN NULL;
    END $$;

    -- The head a close certifies: the entity's last link, or the trunk's where it has none.
    CREATE FUNCTION ledger.chain_head(p_entity integer)
    RETURNS TABLE (seq bigint, digest text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT * FROM (
            SELECT c.seq, c.digest FROM ledger.chain c
             WHERE c.entity_id = p_entity
             ORDER BY c.entity_seq DESC LIMIT 1
        ) shard
        UNION ALL
        SELECT t.head_seq, t.head_digest FROM ledger.chain_trunk t
         WHERE NOT EXISTS (SELECT 1 FROM ledger.chain c WHERE c.entity_id = p_entity)
        LIMIT 1
    $$;

    -- 3. Verification by entity ---------------------------------------------------------------

    -- The entities' own chains. A plain filter on the entities, with no "all of them"
    -- branch, so the plan uses the indexes and the cost follows the entities' own history.
    CREATE FUNCTION ledger.verify_entity_chains(p_entities integer[])
    RETURNS TABLE (seq bigint, ledger_id integer, problem text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        WITH shard AS (
            SELECT c.seq, c.ledger_id, c.prev_digest, c.digest, c.entity_id, c.entity_seq,
                   lag(c.digest) OVER (PARTITION BY c.entity_id ORDER BY c.entity_seq)
                       AS expected_prev,
                   row_number() OVER (PARTITION BY c.entity_id ORDER BY c.entity_seq) AS n,
                   r.present, r.row_entity, r.recomputed
              FROM ledger.chain c
              -- Each link's own row by its key, so the cost is the entities' links alone.
              LEFT JOIN LATERAL (
                  SELECT true AS present, l.entity_id AS row_entity,
                         ledger.digest(c.prev_digest, l) AS recomputed
                    FROM ledger.ledger l WHERE l.id = c.ledger_id
              ) r ON true
             WHERE c.entity_id = ANY (p_entities)
        )
        SELECT s.seq, s.ledger_id, 'sequence gap before this link'
          FROM shard s WHERE s.entity_seq <> s.n
        UNION ALL
        SELECT s.seq, s.ledger_id, 'previous digest does not match the prior link'
          FROM shard s
         WHERE s.prev_digest <> coalesce(s.expected_prev, ledger.shard_genesis(s.entity_id))
        UNION ALL
        SELECT s.seq, s.ledger_id, 'ledger row is missing' FROM shard s WHERE s.present IS NULL
        UNION ALL
        SELECT s.seq, s.ledger_id, 'ledger row differs from what was sealed'
          FROM shard s WHERE s.recomputed <> s.digest
        UNION ALL
        SELECT s.seq, s.ledger_id, 'link is in another entity''s chain'
          FROM shard s WHERE s.row_entity <> s.entity_id
        UNION ALL
        SELECT NULL, l.id, 'ledger row is not in the chain'
          FROM ledger.ledger l LEFT JOIN ledger.chain c ON c.ledger_id = l.id
         WHERE c.ledger_id IS NULL AND l.entity_id = ANY (p_entities)
    $$;

    -- The trunk, in its one global order, as verified before decision 0070.
    CREATE FUNCTION ledger.verify_trunk()
    RETURNS TABLE (seq bigint, ledger_id integer, problem text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        WITH trunk AS (
            SELECT c.seq, c.ledger_id, c.prev_digest, c.digest,
                   lag(c.digest) OVER (ORDER BY c.seq) AS expected_prev,
                   row_number() OVER (ORDER BY c.seq) AS n
              FROM ledger.chain c
             WHERE c.entity_id IS NULL
        )
        SELECT t.seq, t.ledger_id, 'sequence gap before this link'
          FROM trunk t WHERE t.seq <> t.n
        UNION ALL
        SELECT t.seq, t.ledger_id, 'previous digest does not match the prior link'
          FROM trunk t WHERE t.prev_digest <> coalesce(t.expected_prev, 'GENESIS')
        UNION ALL
        SELECT t.seq, t.ledger_id, 'ledger row is missing'
          FROM trunk t LEFT JOIN ledger.ledger l ON l.id = t.ledger_id WHERE l.id IS NULL
        UNION ALL
        SELECT t.seq, t.ledger_id, 'ledger row differs from what was sealed'
          FROM trunk t JOIN ledger.ledger l ON l.id = t.ledger_id
         WHERE ledger.digest(t.prev_digest, l) <> t.digest
    $$;

    -- The named entities' chains; with none named, the trunk and every entity's chain.
    DROP FUNCTION ledger.verify_chain();
    CREATE FUNCTION ledger.verify_chain(p_entities integer[] DEFAULT NULL)
    RETURNS TABLE (seq bigint, ledger_id integer, problem text)
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF p_entities IS NULL THEN
            RETURN QUERY
            SELECT * FROM (
                SELECT * FROM ledger.verify_trunk()
                UNION ALL
                SELECT * FROM ledger.verify_entity_chains(
                    ARRAY(SELECT e.id FROM ledger.entity e))
            ) v ORDER BY 1 NULLS LAST, 2;
        ELSE
            RETURN QUERY
            SELECT * FROM ledger.verify_entity_chains(p_entities) v ORDER BY 1 NULLS LAST, 2;
        END IF;
    END $$;

    GRANT EXECUTE ON FUNCTION ledger.verify_chain(integer[]), ledger.chain_head(integer)
        TO upp_app, upp_ledger_writer;
    REVOKE EXECUTE ON FUNCTION ledger.verify_entity_chains(integer[]), ledger.verify_trunk()
        FROM PUBLIC;
    GRANT SELECT ON ledger.chain_trunk TO upp_app, upp_ledger_writer;

    -- A close certifies its own entity's head, not the whole portfolio's.
    CREATE OR REPLACE FUNCTION close.certify(p_run uuid, p_party uuid, p_note text, p_digest text,
                                  p_document uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        r close.run;
        waiting integer;
        unlocked integer;
        lent integer;
        seq bigint;
        dig text;
    BEGIN
        SELECT * INTO r FROM close.run WHERE id = p_run FOR UPDATE;
        IF r.id IS NULL THEN
            RAISE EXCEPTION 'no such close' USING ERRCODE = 'no_data_found';
        END IF;
        IF r.state = 'certified' THEN
            RAISE EXCEPTION 'this close is already certified' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT close.is_person(p_party) THEN
            RAISE EXCEPTION 'a close is certified by a person' USING ERRCODE = 'check_violation';
        END IF;
        IF btrim(coalesce(p_note, '')) = '' THEN
            RAISE EXCEPTION 'a certification carries its note' USING ERRCODE = 'check_violation';
        END IF;
        SELECT count(*) INTO waiting FROM close.task
         WHERE run_id = p_run AND state NOT IN ('signed_off', 'not_applicable');
        IF waiting > 0 THEN
            RAISE EXCEPTION '% task(s) are not signed off', waiting
                USING ERRCODE = 'check_violation';
        END IF;
        IF r.kind = 'month' THEN
            IF close.month_state(r.entity_id, r.month) <> 'soft_closed' THEN
                RAISE EXCEPTION 'soft close the month before it is certified'
                    USING ERRCODE = 'check_violation';
            END IF;
            PERFORM close._move(r.entity_id, r.month, 'locked', p_party,
                                'Certified: ' || btrim(p_note), p_run);
        ELSE
            SELECT count(*) INTO unlocked FROM close.fiscal_year_months(r.month) m
             WHERE close.month_state(r.entity_id, m) <> 'locked';
            IF unlocked > 0 THEN
                RAISE EXCEPTION '% month(s) of the fiscal year are not locked', unlocked
                    USING ERRCODE = 'check_violation';
            END IF;
            SELECT ledger_entity_id INTO lent FROM ledger.entity_book WHERE entity_id = r.entity_id;
            UPDATE ledger.reporting_period SET status = 'CLOSED'
             WHERE entity_id = lent AND calendar_year = extract(year FROM r.month)::integer;
        END IF;
        -- The head of this entity's own chain (decision 0070), or of the trunk where the
        -- entity has posted nothing since the chain was sharded.
        SELECT ledger_entity_id INTO lent FROM ledger.entity_book WHERE entity_id = r.entity_id;
        SELECT h.seq, h.digest INTO seq, dig FROM ledger.chain_head(lent) h;
        INSERT INTO close.certification (run_id, act, by_party, note, package_digest,
                                         package_document, chain_seq, chain_digest)
        VALUES (p_run, 'certified', p_party, btrim(p_note), p_digest, p_document, seq, dig);
        UPDATE close.run SET state = 'certified' WHERE id = p_run;
    END $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
