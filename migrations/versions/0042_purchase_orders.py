"""Purchase orders (decision 0047).

"Spending above the General Manager's authority requires the Principal's approval before
purchase is made, not after" (D17 v94 §14, Financial Operations Procedures). "Every purchase
requires a receipt" (D02 v157 §16). "All invoices route to the central accounting lead the
same day received" (D17 v94 §14).

- supply.purchase_order: an order to a vendor from the register, numbered per property, for
  parts to stock or for work, optionally for a service request. Its approval level is set
  when it is submitted, from the authority figures in governance.standard (D02 v157 §22).
- supply.po_line: what is ordered: a part from the catalog, or a described item.
- supply.po_approval: each approval or decline, append-only.
- supply.receipt, supply.receipt_line: what arrived, into which stockroom, with the packing
  slip; each stocked line is a receipt movement in supply.movement.
- supply.vendor_invoice: the vendor's invoice against the order, the three-way match of
  order, receipt and invoice, and when it went to accounting.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-08
"""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE supply.purchase_order (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id     uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        number          text NOT NULL CHECK (number ~ '^PO-[A-Z0-9]{1,4}-[0-9]{4,}$'),
        vendor_id       uuid NOT NULL REFERENCES service.vendor (id),
        issue_id        uuid REFERENCES service.service_issue (id),
        emergency       boolean NOT NULL DEFAULT false,
        needed_by       date,
        note            text,
        status          text NOT NULL DEFAULT 'draft' CHECK (status IN (
                            'draft', 'pending', 'approved', 'ordered', 'received',
                            'closed', 'declined', 'cancelled')),
        approval_level  text CHECK (approval_level IN ('within_authority', 'general_manager',
                                                       'principal')),
        approval_basis  text,
        total           numeric(14, 2) NOT NULL DEFAULT 0 CHECK (total >= 0),
        requested_by    uuid REFERENCES identity.party (id),
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        submitted_at    timestamptz,
        approved_at     timestamptz,
        ordered_at      timestamptz,
        closed_at       timestamptz,
        cancelled_at    timestamptz,
        cancelled_why   text,
        UNIQUE (property_id, number),
        CHECK ((cancelled_at IS NULL) = (cancelled_why IS NULL)),
        CHECK (status = 'draft' OR submitted_at IS NOT NULL OR status = 'cancelled'),
        CHECK (status NOT IN ('approved', 'ordered', 'received', 'closed')
               OR approved_at IS NOT NULL),
        CHECK (status NOT IN ('ordered', 'received', 'closed') OR ordered_at IS NOT NULL)
    );
    COMMENT ON COLUMN supply.purchase_order.approval_basis IS
        'The authority figure and its canon citation the approval level was set from.';

    CREATE TABLE supply.po_line (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        po_id        uuid NOT NULL REFERENCES supply.purchase_order (id),
        position     integer NOT NULL CHECK (position > 0),
        part_id      uuid REFERENCES supply.part (id),
        stockroom_id uuid REFERENCES supply.stockroom (id),
        description  text NOT NULL CHECK (btrim(description) <> ''),
        quantity     numeric(12, 3) NOT NULL CHECK (quantity > 0),
        unit_cost    numeric(12, 4) NOT NULL CHECK (unit_cost >= 0),
        UNIQUE (po_id, position),
        CHECK ((part_id IS NULL) = (stockroom_id IS NULL))
    );
    COMMENT ON TABLE supply.po_line IS
        'A part to stock (part and stockroom) or a described item expensed when received.';

    CREATE FUNCTION supply.po_line_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        po supply.purchase_order;
    BEGIN
        SELECT * INTO po FROM supply.purchase_order WHERE id = NEW.po_id;
        IF po.status <> 'draft' THEN
            RAISE EXCEPTION 'lines change only while the order is a draft'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.part_id IS NOT NULL AND (
            (SELECT property_id FROM supply.part WHERE id = NEW.part_id) <> po.property_id
            OR (SELECT property_id FROM supply.stockroom WHERE id = NEW.stockroom_id)
               <> po.property_id) THEN
            RAISE EXCEPTION 'an order stocks its own property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER po_line_fits BEFORE INSERT OR UPDATE ON supply.po_line
        FOR EACH ROW EXECUTE FUNCTION supply.po_line_fits();
    CREATE FUNCTION supply.po_line_frozen() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (SELECT status FROM supply.purchase_order WHERE id = OLD.po_id) <> 'draft' THEN
            RAISE EXCEPTION 'lines change only while the order is a draft'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END $$;
    CREATE TRIGGER po_line_frozen BEFORE DELETE ON supply.po_line
        FOR EACH ROW EXECUTE FUNCTION supply.po_line_frozen();

    CREATE FUNCTION supply.po_vendor_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM service.vendor v WHERE v.id = NEW.vendor_id
             AND (v.home_property_id = NEW.property_id OR EXISTS (
                  SELECT 1 FROM service.vendor_property vp WHERE vp.vendor_id = v.id
                     AND vp.property_id = NEW.property_id))) THEN
            RAISE EXCEPTION 'the vendor serves this property'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.issue_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM service.service_issue i
             WHERE i.id = NEW.issue_id AND i.property_id = NEW.property_id) THEN
            RAISE EXCEPTION 'the request is at this property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER po_vendor_fits BEFORE INSERT OR UPDATE OF vendor_id, issue_id
        ON supply.purchase_order FOR EACH ROW EXECUTE FUNCTION supply.po_vendor_fits();

    CREATE TABLE supply.po_approval (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        po_id     uuid NOT NULL REFERENCES supply.purchase_order (id),
        level     text NOT NULL CHECK (level IN ('general_manager', 'principal')),
        decision  text NOT NULL CHECK (decision IN ('approved', 'declined')),
        by_party  uuid NOT NULL REFERENCES identity.party (id),
        note      text,
        at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (decision = 'approved' OR length(btrim(coalesce(note, ''))) >= 3)
    );
    CREATE TRIGGER po_approval_append_only BEFORE UPDATE OR DELETE ON supply.po_approval
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- Receiving --------------------------------------------------------------------------

    CREATE TABLE supply.receipt (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        po_id         uuid NOT NULL REFERENCES supply.purchase_order (id),
        packing_slip  text,
        received_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party      uuid REFERENCES identity.party (id),
        value         numeric(14, 2) NOT NULL DEFAULT 0,
        transaction_id bigint
    );
    CREATE TABLE supply.receipt_line (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        receipt_id   uuid NOT NULL REFERENCES supply.receipt (id),
        po_line_id   uuid NOT NULL REFERENCES supply.po_line (id),
        quantity     numeric(12, 3) NOT NULL CHECK (quantity > 0),
        value        numeric(14, 2) NOT NULL CHECK (value >= 0),
        movement_id  uuid REFERENCES supply.movement (id)
    );

    CREATE FUNCTION supply.receipt_line_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        ordered numeric;
        received numeric;
    BEGIN
        IF (SELECT po_id FROM supply.po_line WHERE id = NEW.po_line_id)
           <> (SELECT po_id FROM supply.receipt WHERE id = NEW.receipt_id) THEN
            RAISE EXCEPTION 'a receipt line is for its own order'
                USING ERRCODE = 'check_violation';
        END IF;
        IF (SELECT o.status FROM supply.purchase_order o JOIN supply.receipt r
              ON r.po_id = o.id WHERE r.id = NEW.receipt_id) <> 'ordered' THEN
            RAISE EXCEPTION 'only an order that was placed is received'
                USING ERRCODE = 'check_violation';
        END IF;
        PERFORM pg_advisory_xact_lock(hashtext(NEW.po_line_id::text));
        SELECT quantity INTO ordered FROM supply.po_line WHERE id = NEW.po_line_id;
        SELECT coalesce(sum(quantity), 0) INTO received FROM supply.receipt_line
         WHERE po_line_id = NEW.po_line_id;
        IF received + NEW.quantity > ordered THEN
            RAISE EXCEPTION 'more received than ordered: % of % already in', received, ordered
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER receipt_line_fits BEFORE INSERT ON supply.receipt_line
        FOR EACH ROW EXECUTE FUNCTION supply.receipt_line_fits();
    CREATE TRIGGER receipt_line_append_only BEFORE UPDATE OR DELETE ON supply.receipt_line
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER receipt_refuse_delete BEFORE DELETE ON supply.receipt
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('A receipt is kept.');

    -- Invoices ---------------------------------------------------------------------------

    CREATE TABLE supply.vendor_invoice (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        po_id               uuid NOT NULL REFERENCES supply.purchase_order (id),
        invoice_number      text NOT NULL CHECK (btrim(invoice_number) <> ''),
        invoice_date        date NOT NULL,
        amount              numeric(14, 2) NOT NULL CHECK (amount >= 0),
        received_on         date NOT NULL DEFAULT current_date,
        ordered_value       numeric(14, 2) NOT NULL,
        received_value      numeric(14, 2) NOT NULL,
        variance            numeric(14, 2) NOT NULL,
        match               text NOT NULL CHECK (match IN ('matched', 'variance')),
        accepted_at         timestamptz,
        accepted_by         uuid REFERENCES identity.party (id),
        accepted_why        text,
        transaction_id      bigint,
        sent_to_accounting_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by         text DEFAULT governance.current_actor(),
        UNIQUE (po_id, invoice_number),
        CHECK (match = 'matched' OR accepted_at IS NULL OR length(btrim(coalesce(
            accepted_why, ''))) >= 3)
    );
    COMMENT ON TABLE supply.vendor_invoice IS
        'The three-way match: what was ordered, what was received and what was invoiced. '
        'An invoice that matches posts at once; one with a variance waits for acceptance.';
    CREATE TRIGGER vendor_invoice_refuse_delete BEFORE DELETE ON supply.vendor_invoice
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('An invoice is kept.');

    CREATE TRIGGER purchase_order_refuse_delete BEFORE DELETE ON supply.purchase_order
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Cancel it instead.');
    CREATE TRIGGER purchase_order_audit AFTER INSERT OR UPDATE ON supply.purchase_order
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER po_approval_audit AFTER INSERT ON supply.po_approval
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER receipt_audit AFTER INSERT ON supply.receipt
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER vendor_invoice_audit AFTER INSERT OR UPDATE ON supply.vendor_invoice
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON supply.purchase_order, supply.vendor_invoice TO upp_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON supply.po_line TO upp_app;
    GRANT SELECT, INSERT ON supply.po_approval, supply.receipt, supply.receipt_line TO upp_app;
    ALTER TABLE supply.purchase_order ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.po_line ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.po_approval ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.receipt ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.receipt_line ENABLE ROW LEVEL SECURITY;
    ALTER TABLE supply.vendor_invoice ENABLE ROW LEVEL SECURITY;
    CREATE POLICY purchase_order_team ON supply.purchase_order TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY po_line_team ON supply.po_line TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id));
    CREATE POLICY po_approval_team ON supply.po_approval TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id));
    CREATE POLICY receipt_team ON supply.receipt TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id));
    CREATE POLICY receipt_line_team ON supply.receipt_line TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.receipt r WHERE r.id = receipt_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.receipt r WHERE r.id = receipt_id));
    CREATE POLICY vendor_invoice_team ON supply.vendor_invoice TO upp_app
        USING (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id))
        WITH CHECK (EXISTS (SELECT 1 FROM supply.purchase_order o WHERE o.id = po_id));
    """
    )
    # Purchase Orders joins the feature catalog (F05.11) and the starting roles that carry it.
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "service.purchasing")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
