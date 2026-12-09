"""The vendor portal: vendors set up electronic payment themselves (decision 0061).

A vendor's own people sign in to the vendor door by invitation from the team, with a password
and an authenticator code. There they put a bank account on file for direct deposit and agree
to the ACH credit authorization in their own words of record. Nothing about our control
changes: the account is sealed in the vault, a second person on our team still confirms it by
calling the number on the vendor register, it waits 72 hours, and every payment is still
requested and approved by two people (decision 0050).

- service.vendor_contact: the people who act for a vendor, and whether they manage payments.
- identity.invitation: a one-time link that lets an invited person set a password and an
  authenticator; only its SHA-256 is kept.
- payables.ach_authorization: the authorization the vendor agreed to, word for word, with the
  account it covers. Append-only.
- payables.portal_*(): what the vendor door may read, for the signed-in contact's own vendor
  only (SECURITY DEFINER; the doors' role reads no payables table directly).

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-09
"""

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
    CREATE TABLE service.vendor_contact (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        vendor_id         uuid NOT NULL REFERENCES service.vendor (id),
        party_id          uuid NOT NULL REFERENCES identity.party (id),
        manages_payments  boolean NOT NULL DEFAULT true,
        added_by_party    uuid REFERENCES identity.party (id),
        added_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        ended_at          timestamptz,
        ended_why         text,
        CHECK ((ended_at IS NULL) = (ended_why IS NULL))
    );
    CREATE UNIQUE INDEX vendor_contact_current ON service.vendor_contact (vendor_id, party_id)
        WHERE ended_at IS NULL;
    CREATE INDEX vendor_contact_party ON service.vendor_contact (party_id);
    COMMENT ON TABLE service.vendor_contact IS
        'A person who acts for a vendor in the vendor portal. Ended, never deleted.';
    CREATE TRIGGER vendor_contact_refuse_delete BEFORE DELETE ON service.vendor_contact
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('End the contact instead.');
    CREATE TRIGGER vendor_contact_audit AFTER INSERT OR UPDATE ON service.vendor_contact
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT, UPDATE ON service.vendor_contact TO upp_app;
    GRANT SELECT ON service.vendor_contact TO upp_ledger_writer;
    ALTER TABLE service.vendor_contact ENABLE ROW LEVEL SECURITY;
    CREATE POLICY vendor_contact_team ON service.vendor_contact TO upp_app
        USING (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id));
    CREATE POLICY vendor_contact_ledger ON service.vendor_contact TO upp_ledger_writer
        USING (true);

    CREATE TABLE identity.invitation (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        user_account_id   uuid NOT NULL REFERENCES identity.user_account (id),
        door              text NOT NULL CHECK (door IN ('vendor')),
        token_hash        bytea NOT NULL UNIQUE,
        invited_by_party  uuid REFERENCES identity.party (id),
        created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at        timestamptz NOT NULL,
        used_at           timestamptz,
        CHECK (expires_at > created_at)
    );
    COMMENT ON TABLE identity.invitation IS
        'A one-time link to set a password and an authenticator. Only the SHA-256 of the '
        'token is kept; the token itself is sent once, to the invited person.';
    CREATE TRIGGER invitation_refuse_delete BEFORE DELETE ON identity.invitation
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Invitations are kept.');
    GRANT SELECT, INSERT ON identity.invitation TO upp_app;
    GRANT SELECT, UPDATE (used_at) ON identity.invitation TO upp_auth;
    GRANT INSERT ON identity.authenticator TO upp_auth;
    ALTER TABLE identity.invitation ENABLE ROW LEVEL SECURITY;
    CREATE POLICY invitation_team ON identity.invitation TO upp_app
        USING (EXISTS (SELECT 1 FROM identity.user_account a WHERE a.id = user_account_id))
        WITH CHECK (EXISTS (SELECT 1 FROM identity.user_account a WHERE a.id = user_account_id));
    CREATE POLICY invitation_auth ON identity.invitation TO upp_auth USING (true)
        WITH CHECK (true);

    CREATE TABLE payables.ach_authorization (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        vendor_id       uuid NOT NULL REFERENCES service.vendor (id),
        bank_id         uuid NOT NULL UNIQUE REFERENCES payables.vendor_bank (id),
        by_party        uuid NOT NULL REFERENCES identity.party (id),
        wording_version text NOT NULL,
        wording         text NOT NULL CHECK (length(wording) > 40),
        agreed_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        from_address    text
    );
    COMMENT ON TABLE payables.ach_authorization IS
        'The ACH credit authorization a vendor agreed to in the portal, word for word, for '
        'the account it covers. Kept for the life of the relationship. Append-only.';
    CREATE TRIGGER ach_authorization_append_only BEFORE UPDATE OR DELETE
        ON payables.ach_authorization FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    GRANT SELECT, INSERT ON payables.ach_authorization TO upp_ledger_writer;
    GRANT SELECT ON payables.ach_authorization TO upp_app;
    ALTER TABLE payables.ach_authorization ENABLE ROW LEVEL SECURITY;
    CREATE POLICY ach_authorization_team ON payables.ach_authorization TO upp_app
        USING (EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = vendor_id));
    CREATE POLICY ach_authorization_ledger ON payables.ach_authorization TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- What the vendor door reads: only the signed-in contact's own vendors.
    CREATE FUNCTION payables.my_vendors()
    RETURNS TABLE (vendor_id uuid, party_id uuid, name text, phone text, email text,
                   property_id uuid, property_name text, manages_payments boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT v.id, v.party_id, p.organization_name, v.phone, v.email, v.home_property_id,
               coalesce(e.display_name, e.legal_name), c.manages_payments
          FROM service.vendor_contact c
          JOIN service.vendor v ON v.id = c.vendor_id
          JOIN identity.party p ON p.id = v.party_id
          JOIN entity.entity e ON e.id = v.home_property_id
         WHERE c.party_id = governance.actor_party() AND c.ended_at IS NULL
           AND v.retired_at IS NULL
         ORDER BY p.organization_name
    $$;

    CREATE FUNCTION payables.portal_bank(p_vendor uuid)
    RETURNS TABLE (last4 char(4), routing char(9), account_type text, holder_name text,
                   source text, added_at timestamptz, verified_at timestamptz,
                   usable_from timestamptz, authorized_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT f.last4, f.routing, f.account_type, f.holder_name, b.source, b.added_at,
               b.verified_at, b.usable_from, a.agreed_at
          FROM payables.vendor_bank b
          CROSS JOIN LATERAL vault.bank_facts(b.token) f
          LEFT JOIN payables.ach_authorization a ON a.bank_id = b.id
         WHERE b.vendor_id = p_vendor AND b.retired_at IS NULL
           AND p_vendor IN (SELECT m.vendor_id FROM payables.my_vendors() m)
    $$;

    CREATE FUNCTION payables.portal_bills(p_vendor uuid)
    RETURNS TABLE (id uuid, number text, bill_date date, due_on date, amount numeric,
                   status text, held_why text, held_until date, paid_at timestamptz,
                   pay_on date, method text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT b.id, b.number, b.bill_date, b.due_on, b.amount, b.status::text, b.held_why,
               b.held_until, b.paid_at, r.pay_on, pm.method
          FROM payables.bill b
          LEFT JOIN LATERAL (
              SELECT pm.method, pm.run_id FROM payables.payment_bill pb
                JOIN payables.payment pm ON pm.id = pb.payment_id
               WHERE pb.bill_id = b.id AND pm.status <> 'cancelled' AND pm.status <> 'returned'
               ORDER BY pm.id DESC LIMIT 1) pm ON true
          LEFT JOIN payables.run r ON r.id = pm.run_id
         WHERE b.vendor_id = p_vendor AND b.status <> 'voided'
           AND p_vendor IN (SELECT m.vendor_id FROM payables.my_vendors() m)
         ORDER BY b.bill_date DESC
         LIMIT 100
    $$;

    CREATE FUNCTION payables.portal_payments(p_vendor uuid)
    RETURNS TABLE (id uuid, pay_on date, amount numeric, method text, trace_number text,
                   status text, last4 char(4), invoices text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT pm.id, r.pay_on, pm.amount, pm.method, pm.trace_number, pm.status,
               (SELECT f.last4 FROM payables.vendor_bank vb
                  CROSS JOIN LATERAL vault.bank_facts(vb.token) f WHERE vb.id = pm.bank_id),
               (SELECT string_agg(b.number, ', ' ORDER BY b.number)
                  FROM payables.payment_bill pb JOIN payables.bill b ON b.id = pb.bill_id
                 WHERE pb.payment_id = pm.id)
          FROM payables.payment pm JOIN payables.run r ON r.id = pm.run_id
         WHERE pm.vendor_id = p_vendor AND pm.status IN ('issued', 'paid', 'returned')
           AND p_vendor IN (SELECT m.vendor_id FROM payables.my_vendors() m)
         ORDER BY r.pay_on DESC
         LIMIT 50
    $$;

    REVOKE ALL ON FUNCTION payables.my_vendors(), payables.portal_bank(uuid),
        payables.portal_bills(uuid), payables.portal_payments(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION payables.my_vendors(), payables.portal_bank(uuid),
        payables.portal_bills(uuid), payables.portal_payments(uuid) TO upp_app;
    """
    )
    # The portal joins the access catalog (decision 0040 convention): the team feature to
    # invite and end contacts, and Edit on the vendor door's payments for direct deposit.
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "acct.vendor_portal")
    conn.exec_driver_sql(
        "UPDATE access.grant g SET can_edit = true FROM access.role r WHERE r.id = g.role_id "
        "AND r.seeded AND r.key = 'vendor' AND g.feature_key = 'vendor.payments'"
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
