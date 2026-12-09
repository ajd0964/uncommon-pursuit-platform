"""Scale to 100,000 units, the read side (decision 0070): row-level security that costs a
comparison per row, not a function call.

The tables under an agreement, a space or a service request were scoped by calling a
SECURITY DEFINER function for every row they returned (agreement.in_scope,
inventory.space_in_scope, service.issue_in_scope), each running its own lookup of the parent.
Over the 100,000-unit benchmark that is half a second for every 92,000 rows read, thirty to
a hundred times the cost of reading them, on every query a portfolio page makes.

Each such table now carries its parent's property, filled by the database from the parent
on every insert and never set by a writer, and the parent's property can no longer change.
The read policies compare that column with the team's properties, as the parent tables'
own policies already do. Who sees what is unchanged: the column is the very value the
function looked up. Write checks are left as they were.

Balances by account and day: ledger.account_day holds, for every ledger entity, account
and day, the signed total of the ledger rows posted to it, kept by the database
as each row is inserted (ledger rows are never updated in amount or deleted). Portfolio
pages and benchmarks read year-to-date and trailing twelve-month figures, cash, deposits
and the receivable trend from it instead of summing every journal line in view.

What each lease owes: ledger.agreement_receivable holds each agreement's receivable balance,
kept by the database whichever of a posting's ledger rows and its context arrives second, so
open balances by property are read from one row per lease instead of every receivable line.

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-09
"""

from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

# (table, column naming the parent, parent table, function the policies called)
CHILDREN = [
    ("agreement.agreement_party", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.agreement_space", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.charge_schedule", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.late_fee_policy", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.legal_matter", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.move_event", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.promise_to_pay", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.renewal_offer", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.term_version", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("agreement.welcome_moment", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("ledger.deposit", "agreement_id", "agreement.agreement", "agreement.in_scope"),
    ("inventory.occupancy_claim", "space_id", "inventory.space", "inventory.space_in_scope"),
    ("inventory.home_placement", "lot_id", "inventory.space", "inventory.space_in_scope"),
    ("service.issue_access", "issue_id", "service.service_issue", "service.issue_in_scope"),
    ("service.issue_event", "issue_id", "service.service_issue", "service.issue_in_scope"),
    ("service.issue_photo", "issue_id", "service.service_issue", "service.issue_in_scope"),
    ("service.issue_voice", "issue_id", "service.service_issue", "service.issue_in_scope"),
    ("service.recovery_case", "issue_id", "service.service_issue", "service.issue_in_scope"),
    ("service.work_order", "issue_id", "service.service_issue", "service.issue_in_scope"),
]

# Tables read in the hundreds of thousands of rows, indexed on the new column.
INDEXED = {
    "agreement.agreement_party",
    "agreement.agreement_space",
    "agreement.charge_schedule",
    "inventory.occupancy_claim",
}

# The team's properties as PostgreSQL prints the subquery in a stored policy.
TEAM = "( SELECT governance.team_entities() AS team_entities)"

PARENTS = ["agreement.agreement", "inventory.space", "service.service_issue"]


def upgrade() -> None:
    _account_day()
    _agreement_receivable()
    op.execute(
        r"""
    CREATE FUNCTION governance.refuse_property_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.property_id IS DISTINCT FROM OLD.property_id THEN
            RAISE EXCEPTION '% % belongs to its property for good', TG_TABLE_NAME, OLD.id
                USING ERRCODE = 'restrict_violation',
                      HINT = 'Records under it carry its property (decision 0070).';
        END IF;
        RETURN NEW;
    END $$;
    """
    )
    for parent in PARENTS:
        name = parent.split(".")[1]
        op.execute(
            f"CREATE TRIGGER {name}_property_fixed BEFORE UPDATE OF property_id ON {parent} "
            "FOR EACH ROW EXECUTE FUNCTION governance.refuse_property_change()"
        )

    for table, column, parent, function in CHILDREN:
        schema, name = table.split(".")
        fn = f"{schema}.{name}_take_property"
        op.execute(
            f"""
        ALTER TABLE {table} ADD COLUMN property_id uuid;
        CREATE FUNCTION {fn}() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            NEW.property_id := (SELECT p.property_id FROM {parent} p WHERE p.id = NEW.{column});
            RETURN NEW;
        END $$;
        CREATE TRIGGER {name}_take_property BEFORE INSERT OR UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION {fn}();
        ALTER TABLE {table} DISABLE TRIGGER USER;
        UPDATE {table} t SET property_id = p.property_id FROM {parent} p WHERE p.id = t.{column};
        ALTER TABLE {table} ENABLE TRIGGER USER;
        COMMENT ON COLUMN {table}.property_id IS
            'The property of its {parent.split(".")[1].replace("_", " ")}, set by the database '
            '(decision 0070); row-level security compares it with the team''s properties.';
        """
        )
        if table in INDEXED:
            op.execute(f"CREATE INDEX {name}_property ON {table} (property_id)")
        # Every read policy that called the function for this table's parent now compares
        # the column; write checks keep the function.
        op.execute(
            f"""
        DO $$
        DECLARE
            pol record;
            call text := '{function}({column}, {TEAM})';
            cmp  text := '(property_id = ANY ({TEAM}::uuid[]))';
        BEGIN
            FOR pol IN SELECT policyname, qual FROM pg_policies
                        WHERE schemaname = '{schema}' AND tablename = '{name}'
                          AND position(call IN qual) > 0
            LOOP
                EXECUTE format('ALTER POLICY %I ON {table} USING (%s)', pol.policyname,
                               replace(pol.qual, call, cmp));
            END LOOP;
        END $$;
        """
        )


def _account_day() -> None:
    op.execute(
        """
    CREATE TABLE ledger.account_day (
        ledger_entity_id integer NOT NULL REFERENCES ledger.entity (id),
        account_id       integer NOT NULL REFERENCES ledger.account (id),
        day              date    NOT NULL,
        amount           numeric(19, 4) NOT NULL,
        PRIMARY KEY (ledger_entity_id, account_id, day)
    );
    CREATE INDEX account_day_account ON ledger.account_day (account_id);
    COMMENT ON TABLE ledger.account_day IS
        'Signed (debit positive) total of ledger rows by ledger entity, account and day, '
        'kept by the database on every ledger insert (decision 0070). Never written by hand.';

    CREATE FUNCTION ledger.roll_account_day() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ledger AS $$
    BEGIN
        INSERT INTO ledger.account_day AS m (ledger_entity_id, account_id, day, amount)
        VALUES (NEW.entity_id, NEW.post_account_id,
                NEW.transaction_date::date,
                CASE NEW.entry_type WHEN 'DEBIT' THEN NEW.amount ELSE -NEW.amount END)
        ON CONFLICT (ledger_entity_id, account_id, day)
        DO UPDATE SET amount = m.amount + EXCLUDED.amount;
        RETURN NULL;
    END $$;
    REVOKE ALL ON FUNCTION ledger.roll_account_day() FROM PUBLIC;
    CREATE TRIGGER ledger_roll_account_day AFTER INSERT ON ledger.ledger
        FOR EACH ROW EXECUTE FUNCTION ledger.roll_account_day();

    INSERT INTO ledger.account_day (ledger_entity_id, account_id, day, amount)
    SELECT entity_id, post_account_id, transaction_date::date,
           sum(CASE entry_type WHEN 'DEBIT' THEN amount ELSE -amount END)
      FROM ledger.ledger GROUP BY 1, 2, 3;

    ALTER TABLE ledger.account_day ENABLE ROW LEVEL SECURITY;
    CREATE POLICY account_day_team ON ledger.account_day FOR SELECT USING
        (ledger_entity_id = ANY (
            ( SELECT ledger.team_ledger_entities() AS team_ledger_entities)::integer[]));
    GRANT SELECT ON ledger.account_day TO upp_app, upp_ledger_writer;
    """
    )


def _agreement_receivable() -> None:
    op.execute(
        """
    CREATE TABLE ledger.agreement_receivable (
        agreement_id uuid    PRIMARY KEY,
        property_id  uuid    NOT NULL,
        balance      numeric(19, 4) NOT NULL
    );
    CREATE INDEX agreement_receivable_property ON ledger.agreement_receivable (property_id);
    COMMENT ON TABLE ledger.agreement_receivable IS
        'Each agreement''s receivable balance (debit positive), kept by the database as its '
        'postings land (decision 0070). Never written by hand.';

    CREATE FUNCTION ledger.add_agreement_receivable(p_agreement uuid, p_property uuid,
                                                    p_amount numeric) RETURNS void
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, ledger AS $$
        INSERT INTO ledger.agreement_receivable AS r (agreement_id, property_id, balance)
        VALUES (p_agreement, p_property, p_amount)
        ON CONFLICT (agreement_id) DO UPDATE SET balance = r.balance + EXCLUDED.balance;
    $$;
    REVOKE ALL ON FUNCTION ledger.add_agreement_receivable(uuid, uuid, numeric) FROM PUBLIC;

    -- A ledger row counts once: when it lands after its transaction's context, here ...
    CREATE FUNCTION ledger.receivable_from_row() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ledger AS $$
    DECLARE c record;
    BEGIN
        IF (SELECT a.account_type FROM ledger.account a WHERE a.id = NEW.post_account_id)
           <> 'RECEIVABLE' THEN
            RETURN NULL;
        END IF;
        SELECT pc.agreement_id, pc.property_id INTO c FROM ledger.posting_context pc
         WHERE pc.transaction_id = NEW.transaction_id;
        IF c.agreement_id IS NOT NULL AND c.property_id IS NOT NULL THEN
            PERFORM ledger.add_agreement_receivable(c.agreement_id, c.property_id,
                CASE NEW.entry_type WHEN 'DEBIT' THEN NEW.amount ELSE -NEW.amount END);
        END IF;
        RETURN NULL;
    END $$;
    REVOKE ALL ON FUNCTION ledger.receivable_from_row() FROM PUBLIC;
    CREATE TRIGGER ledger_receivable_from_row AFTER INSERT ON ledger.ledger
        FOR EACH ROW EXECUTE FUNCTION ledger.receivable_from_row();

    -- ... and when the context lands after the rows, here. A context cannot change once
    -- its transaction has rows (ledger.guard_posting_context), so inserts are enough.
    CREATE FUNCTION ledger.receivable_from_context() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ledger AS $$
    DECLARE total numeric;
    BEGIN
        IF NEW.agreement_id IS NULL OR NEW.property_id IS NULL THEN
            RETURN NULL;
        END IF;
        SELECT sum(CASE l.entry_type WHEN 'DEBIT' THEN l.amount ELSE -l.amount END) INTO total
          FROM ledger.ledger l JOIN ledger.account a ON a.id = l.post_account_id
         WHERE l.transaction_id = NEW.transaction_id AND a.account_type = 'RECEIVABLE';
        IF total IS NOT NULL THEN
            PERFORM ledger.add_agreement_receivable(NEW.agreement_id, NEW.property_id, total);
        END IF;
        RETURN NULL;
    END $$;
    REVOKE ALL ON FUNCTION ledger.receivable_from_context() FROM PUBLIC;
    CREATE TRIGGER posting_context_receivable AFTER INSERT ON ledger.posting_context
        FOR EACH ROW EXECUTE FUNCTION ledger.receivable_from_context();

    INSERT INTO ledger.agreement_receivable (agreement_id, property_id, balance)
    SELECT agreement_id, min(property_id::text)::uuid, sum(signed_amount)
      FROM ledger.journal_line
     WHERE account_type = 'RECEIVABLE' AND agreement_id IS NOT NULL AND property_id IS NOT NULL
     GROUP BY agreement_id;

    ALTER TABLE ledger.agreement_receivable ENABLE ROW LEVEL SECURITY;
    CREATE POLICY agreement_receivable_team ON ledger.agreement_receivable FOR SELECT USING
        (property_id = ANY (( SELECT governance.team_entities() AS team_entities)::uuid[]));
    GRANT SELECT ON ledger.agreement_receivable TO upp_app, upp_ledger_writer;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
