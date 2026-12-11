"""Row-level security on the vendor bank and payment tables (decision 0077).

QA finding M6 (decision 0072): payables.vendor_terms, vendor_bank, payment, payment_bill,
bill_line and notice had no row-level security, so the application role read every
property's rows and only each route's own check kept them apart; and vault.bank_facts,
which runs with the vault's rights, answered for any token.

1. Each table follows the record it belongs to, as payables.ach_authorization already did:
   a vendor's terms, bank accounts and notices are visible where the vendor is; a payment
   where its payment request is; a bill's lines and its payment links where the bill is.
2. The ledger writer, which posts the books for every property, keeps its full reach, as it
   has on close.task and payables.ach_authorization.
3. vault.bank_facts answers the application role only for a bank account on a vendor the
   caller can see (team scope) or on one of the signed-in contact's own vendors (the vendor
   door). The ledger writer is unchanged.

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-10
"""

from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
    ALTER TABLE payables.vendor_terms ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.vendor_bank ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.notice ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.payment ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.payment_bill ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.bill_line ENABLE ROW LEVEL SECURITY;

    CREATE POLICY vendor_terms_team ON payables.vendor_terms TO upp_app
        USING (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id));
    CREATE POLICY vendor_bank_team ON payables.vendor_bank TO upp_app
        USING (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id));
    CREATE POLICY notice_team ON payables.notice TO upp_app
        USING (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id));
    CREATE POLICY payment_team ON payables.payment TO upp_app
        USING (EXISTS (SELECT 1 FROM payables.run r WHERE r.id = run_id))
        WITH CHECK (EXISTS (SELECT 1 FROM payables.run r WHERE r.id = run_id));
    CREATE POLICY payment_bill_team ON payables.payment_bill TO upp_app
        USING (EXISTS (SELECT 1 FROM payables.bill b WHERE b.id = bill_id))
        WITH CHECK (EXISTS (SELECT 1 FROM payables.bill b WHERE b.id = bill_id));
    CREATE POLICY bill_line_team ON payables.bill_line TO upp_app
        USING (EXISTS (SELECT 1 FROM payables.bill b WHERE b.id = bill_id))
        WITH CHECK (EXISTS (SELECT 1 FROM payables.bill b WHERE b.id = bill_id));

    CREATE POLICY vendor_terms_ledger ON payables.vendor_terms TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY vendor_bank_ledger ON payables.vendor_bank TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY notice_ledger ON payables.notice TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY payment_ledger ON payables.payment TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY payment_bill_ledger ON payables.payment_bill TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY bill_line_ledger ON payables.bill_line TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- The vault's bank lookup answers the application role only for an account it may see.
    CREATE OR REPLACE FUNCTION vault.bank_facts(p_token text)
    RETURNS TABLE (party_id uuid, routing char(9), last4 char(4), account_type text,
                   holder_name text, removed boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, vault AS $$
        SELECT b.party_id, b.routing, b.last4, b.account_type, b.holder_name,
               b.removed_at IS NOT NULL
          FROM vault.bank_account b
         WHERE b.token = p_token
           AND (coalesce(current_setting('role', true), 'none') <> 'upp_app'
                OR EXISTS (
                    SELECT 1 FROM payables.vendor_bank vb
                      JOIN service.vendor v ON v.id = vb.vendor_id
                     WHERE vb.token = p_token
                       AND (v.home_property_id = ANY (governance.team_entities())
                            OR EXISTS (SELECT 1 FROM service.vendor_property vp
                                        WHERE vp.vendor_id = v.id
                                          AND vp.property_id = ANY (governance.team_entities()))
                            OR v.id IN (SELECT m.vendor_id FROM payables.my_vendors() m))))
    $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
