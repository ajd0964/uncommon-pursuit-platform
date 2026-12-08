"""Accounts payable and vendor payments by ACH or a payables network (decision 0050).

A vendor's invoice passes seven stages, in order, each recorded with who and when (Ara,
2026-12-08):

1. Receipt of invoice: logged and acknowledged to the vendor at once (D07 v68 §06:
   "Invoices acknowledged within 48 hours"), due by the agreed terms, net 30 unless agreed
   otherwise ("TIR's internal target is net-30 or faster").
2. Approval of invoice: by someone other than the person who received it, within the
   authority the governance standards hold (D02 v157 §06; D17 v94 §11: spending above the
   General Manager's authority needs the Principal).
3. Entry of invoice: coded to the books and posted to Vendor payables.
4. Request for payment: entered invoices gathered into a payment run.
5. Approval of payment: by someone other than the person who requested it.
6. Payment issued: by direct ACH (a Nacha CCD file for the bank that originates for the
   entity) or through a payables network (AvidPay-style: the network draws the run's total
   and pays each vendor by ACH, card or check). Both rails are simulated until a bank and a
   network are connected under their own D16 §03 evaluations.
7. Invoice marked paid: when the money has left the funding account.

An invoice from a purchase order's three-way match arrives with stages 1 to 3 done by the
order (received and matched, approved by the order's approval, posted at the match).

Vendor bank details are vaulted like card numbers (vault.bank_account, sealed under
UPP_VAULT_KEYS). A new or changed account is verified by a second person who calls the vendor
at the number already on the register, never one from the request, and waits a cooling
period before the first payment (Nacha's 2026 fraud monitoring rules; Nacha's guidance to
confirm a changed account through contact details already held).

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-08
"""

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Vaulted bank accounts ------------------------------------------------------------------

    CREATE TABLE vault.bank_account (
        token           text PRIMARY KEY CHECK (token ~ '^tok_b_[A-Za-z0-9_-]{22,}$'),
        party_id        uuid NOT NULL,
        routing         char(9) NOT NULL CHECK (routing ~ '^[0-9]{9}$'),
        sealed_account  bytea NOT NULL
                        CHECK (substring(sealed_account FROM 1 FOR 4) = 'UPE1'::bytea),
        fingerprint     text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
        last4           char(4) NOT NULL CHECK (last4 ~ '^[0-9]{4}$'),
        account_type    text NOT NULL CHECK (account_type IN ('checking', 'savings')),
        holder_name     text NOT NULL CHECK (btrim(holder_name) <> ''),
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        removed_at      timestamptz
    );
    CREATE INDEX bank_account_party ON vault.bank_account (party_id);
    COMMENT ON TABLE vault.bank_account IS
        'Bank account numbers, sealed under the vault key ring. Readable only by upp_vault. '
        'The routing number is public and held in the clear.';

    CREATE FUNCTION vault.bank_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a vaulted bank account is removed, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.token, NEW.party_id, NEW.routing, NEW.sealed_account, NEW.fingerprint,
            NEW.last4, NEW.account_type, NEW.holder_name, NEW.created_at)
           IS DISTINCT FROM
           (OLD.token, OLD.party_id, OLD.routing, OLD.sealed_account, OLD.fingerprint,
            OLD.last4, OLD.account_type, OLD.holder_name, OLD.created_at)
           OR (OLD.removed_at IS NOT NULL AND NEW.removed_at IS DISTINCT FROM OLD.removed_at)
        THEN
            RAISE EXCEPTION 'a vaulted bank account is sealed once; it can only be removed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER bank_change BEFORE UPDATE OR DELETE ON vault.bank_account
        FOR EACH ROW EXECUTE FUNCTION vault.bank_change();

    CREATE TABLE vault.bank_access_event (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        token     text NOT NULL REFERENCES vault.bank_account (token),
        action    text NOT NULL CHECK (action IN ('sealed', 'opened', 'removed')),
        purpose   text NOT NULL CHECK (btrim(purpose) <> ''),
        at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        by        text DEFAULT governance.current_actor()
    );
    CREATE INDEX bank_access_event_token ON vault.bank_access_event (token, at);
    CREATE TRIGGER bank_access_event_append_only BEFORE UPDATE OR DELETE
        ON vault.bank_access_event FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT, INSERT, UPDATE ON vault.bank_account TO upp_vault;
    GRANT SELECT, INSERT ON vault.bank_access_event TO upp_vault;

    CREATE FUNCTION vault.bank_facts(p_token text)
    RETURNS TABLE (party_id uuid, routing char(9), last4 char(4), account_type text,
                   holder_name text, removed boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, vault AS $$
        SELECT b.party_id, b.routing, b.last4, b.account_type, b.holder_name,
               b.removed_at IS NOT NULL
          FROM vault.bank_account b WHERE b.token = p_token
    $$;
    REVOKE ALL ON FUNCTION vault.bank_facts(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION vault.bank_facts(text) TO upp_app, upp_ledger_writer;

    -- Payables ---------------------------------------------------------------------------

    CREATE SCHEMA payables;
    GRANT USAGE ON SCHEMA payables TO upp_app, upp_ledger_writer;

    -- How each property pays its vendors: the rail, the account the money leaves from, and
    -- the identifiers its bank or network assigns. Simulated until `connected` is set, which
    -- needs the rail's own D16 §03 evaluation and the Principal's authorization.
    CREATE TABLE payables.origination (
        property_id         uuid PRIMARY KEY REFERENCES entity.entity (id),
        rail                text NOT NULL DEFAULT 'ach' CHECK (rail IN ('ach', 'network')),
        funding_account_id  uuid NOT NULL REFERENCES ledger.bank_account (id),
        odfi_routing        char(9) CHECK (odfi_routing IS NULL OR odfi_routing ~ '^[0-9]{9}$'),
        odfi_name           text,
        company_id          varchar(10)
                            CHECK (company_id IS NULL OR company_id ~ '^[0-9A-Z ]{10}$'),
        company_name        varchar(16) CHECK (company_name IS NULL OR btrim(company_name) <> ''),
        network_name        text NOT NULL DEFAULT 'AvidPay',
        network_customer_ref text,
        connected           boolean NOT NULL DEFAULT false,
        updated_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by          text DEFAULT governance.current_actor()
    );
    COMMENT ON COLUMN payables.origination.connected IS
        'False: payments are simulated and no money moves. True needs a signed agreement with '
        'the bank or network and its D16 §03 evaluation authorized by the Principal.';

    -- A vendor's agreed terms and whether it is enrolled with the payables network.
    CREATE TABLE payables.vendor_terms (
        vendor_id        uuid PRIMARY KEY REFERENCES service.vendor (id),
        net_days         smallint NOT NULL DEFAULT 30 CHECK (net_days BETWEEN 0 AND 90),
        network_enrolled boolean NOT NULL DEFAULT false,
        updated_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by       text DEFAULT governance.current_actor()
    );

    -- The vendor's bank account on file, and how it was verified.
    CREATE TABLE payables.vendor_bank (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        vendor_id         uuid NOT NULL REFERENCES service.vendor (id),
        token             text NOT NULL UNIQUE,
        source            text NOT NULL CHECK (source IN ('vendor_form', 'phone', 'email',
                              'letter', 'portal')),
        added_by_party    uuid NOT NULL REFERENCES identity.party (id),
        added_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        verified_by_party uuid REFERENCES identity.party (id),
        verified_at       timestamptz,
        verified_phone    text,
        verify_note       text,
        usable_from       timestamptz,
        retired_at        timestamptz,
        retired_why       text,
        CHECK ((verified_at IS NULL) = (verified_by_party IS NULL)),
        CHECK (verified_at IS NULL OR (verified_phone IS NOT NULL AND usable_from IS NOT NULL)),
        CHECK (verified_by_party IS NULL OR verified_by_party <> added_by_party),
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    CREATE UNIQUE INDEX vendor_bank_current ON payables.vendor_bank (vendor_id)
        WHERE retired_at IS NULL;
    COMMENT ON COLUMN payables.vendor_bank.verified_phone IS
        'The number called to confirm the account: the one on the vendor register, never one '
        'given in the request that changed it.';

    -- The seven stages every invoice passes through, in order (Ara, 2026-12-08): receipt of
    -- invoice, approval of invoice, entry of invoice, request for payment, approval of
    -- payment, payment issued, invoice marked paid. Held and voided step outside them.
    CREATE TYPE payables.bill_status AS ENUM (
        'received', 'approved', 'entered', 'requested', 'payment_approved', 'issued', 'paid',
        'held', 'voided');

    CREATE TABLE payables.bill (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id       uuid NOT NULL REFERENCES entity.entity (id),
        vendor_id         uuid NOT NULL REFERENCES service.vendor (id),
        number            text NOT NULL CHECK (btrim(number) <> ''),
        bill_date         date NOT NULL,
        received_on       date NOT NULL CHECK (received_on >= bill_date),
        due_on            date NOT NULL CHECK (due_on >= bill_date),
        amount            numeric(12, 2) NOT NULL CHECK (amount > 0),
        memo              text,
        po_invoice_id     uuid UNIQUE REFERENCES supply.vendor_invoice (id),
        status            payables.bill_status NOT NULL DEFAULT 'received',
        -- 1. Receipt of invoice
        received_by_party uuid NOT NULL REFERENCES identity.party (id),
        received_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        acknowledged_at   timestamptz,
        -- 2. Approval of invoice
        approved_by_party uuid REFERENCES identity.party (id),
        approved_at       timestamptz,
        approval_basis    text,
        -- 3. Entry of invoice (coded and posted)
        entered_by_party  uuid REFERENCES identity.party (id),
        entered_at        timestamptz,
        posted_tx         integer,
        -- 4 to 6 are recorded on the payment run that carries the bill; 7. marked paid
        paid_at           timestamptz,
        held_why          text,
        held_until        date,
        held_from         payables.bill_status,
        voided_why        text,
        UNIQUE (vendor_id, number),
        CHECK ((approved_at IS NULL) = (approved_by_party IS NULL)),
        CHECK ((entered_at IS NULL) = (entered_by_party IS NULL)),
        CHECK (entered_at IS NULL OR approved_at IS NOT NULL),
        CHECK (approved_by_party IS NULL OR approved_by_party <> received_by_party
               OR po_invoice_id IS NOT NULL),
        CHECK (status <> 'held' OR (held_why IS NOT NULL AND held_until IS NOT NULL
                                    AND held_from IS NOT NULL)),
        CHECK (status <> 'voided' OR voided_why IS NOT NULL),
        CHECK (status <> 'paid' OR paid_at IS NOT NULL)
    );
    CREATE INDEX bill_property_status ON payables.bill (property_id, status, due_on);
    COMMENT ON TABLE payables.bill IS
        'A vendor invoice through its seven stages. The vendor and its number are unique, so '
        'the same invoice cannot be entered twice. Voided, never deleted.';
    COMMENT ON COLUMN payables.bill.po_invoice_id IS
        'The purchase order invoice (three-way match) this bill came from, if any.';

    CREATE TABLE payables.bill_line (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        bill_id           uuid NOT NULL REFERENCES payables.bill (id),
        account_name      text NOT NULL CHECK (btrim(account_name) <> ''),
        description       text,
        amount            numeric(12, 2) NOT NULL CHECK (amount > 0)
    );
    CREATE INDEX bill_line_bill ON payables.bill_line (bill_id);

    -- A payment run carries stages 4 to 7 for its bills: the request for payment, its
    -- approval by someone other than the requester, the payment issued, and marked paid
    -- when the money has left the funding account.
    CREATE TYPE payables.run_status AS ENUM (
        'requested', 'approved', 'issued', 'paid', 'cancelled');

    CREATE TABLE payables.run (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id        uuid NOT NULL REFERENCES entity.entity (id),
        rail               text NOT NULL CHECK (rail IN ('ach', 'network')),
        pay_on             date NOT NULL,
        status             payables.run_status NOT NULL DEFAULT 'requested',
        requested_by_party uuid NOT NULL REFERENCES identity.party (id),
        requested_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        approved_by_party  uuid REFERENCES identity.party (id),
        approved_at        timestamptz,
        issued_by_party    uuid REFERENCES identity.party (id),
        issued_at          timestamptz,
        file_sha256        text CHECK (file_sha256 IS NULL OR file_sha256 ~ '^[0-9a-f]{64}$'),
        file_id_modifier   char(1),
        acknowledgment     text,
        paid_on            date,
        funding_tx         integer,
        cancelled_why      text,
        CHECK ((approved_at IS NULL) = (approved_by_party IS NULL)),
        CHECK ((issued_at IS NULL) = (issued_by_party IS NULL)),
        CHECK (approved_by_party IS NULL OR approved_by_party <> requested_by_party),
        CHECK (issued_at IS NULL OR approved_at IS NOT NULL),
        CHECK (status <> 'cancelled' OR cancelled_why IS NOT NULL)
    );
    CREATE INDEX run_property ON payables.run (property_id, requested_at DESC);
    COMMENT ON TABLE payables.run IS
        'A request for payment: requested by one person, approved by another, then issued. '
        'The Nacha file is never stored (it carries account numbers); its SHA-256 is, so the '
        'file sent can be proven.';

    CREATE TABLE payables.payment (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        run_id         uuid NOT NULL REFERENCES payables.run (id),
        vendor_id      uuid NOT NULL REFERENCES service.vendor (id),
        bank_id        uuid REFERENCES payables.vendor_bank (id),
        amount         numeric(12, 2) NOT NULL CHECK (amount > 0),
        method         text CHECK (method IN ('ach', 'virtual_card', 'check')),
        trace_number   char(15),
        provider_ref   text,
        status         text NOT NULL DEFAULT 'pending' CHECK (status IN (
                           'pending', 'issued', 'paid', 'returned', 'cancelled')),
        issue_tx       integer,
        return_code    char(3) CHECK (return_code IS NULL OR return_code ~ '^R[0-9]{2}$'),
        returned_at    timestamptz,
        return_tx      integer,
        UNIQUE (run_id, vendor_id),
        CHECK (status <> 'returned' OR (return_code IS NOT NULL AND returned_at IS NOT NULL))
    );

    CREATE TABLE payables.payment_bill (
        payment_id  uuid NOT NULL REFERENCES payables.payment (id),
        bill_id     uuid NOT NULL REFERENCES payables.bill (id),
        amount      numeric(12, 2) NOT NULL CHECK (amount > 0),
        PRIMARY KEY (payment_id, bill_id)
    );
    CREATE INDEX payment_bill_bill ON payables.payment_bill (bill_id);

    -- Every word sent to a vendor about its money: acknowledgment, remittance, a delay with
    -- its reason and new date (D07 v68 §05 "Payment as a Standard"), a bank change.
    CREATE TABLE payables.notice (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        vendor_id   uuid NOT NULL REFERENCES service.vendor (id),
        bill_id     uuid REFERENCES payables.bill (id),
        payment_id  uuid REFERENCES payables.payment (id),
        kind        text NOT NULL CHECK (kind IN ('acknowledged', 'remittance', 'delayed',
                        'bank_added', 'returned')),
        message_id  uuid NOT NULL REFERENCES comms.message (id),
        at          timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX notice_vendor ON payables.notice (vendor_id, at DESC);

    -- Nothing in payables is erased.
    CREATE TRIGGER origination_refuse_delete BEFORE DELETE ON payables.origination
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Payment settings are kept.');
    CREATE TRIGGER vendor_terms_refuse_delete BEFORE DELETE ON payables.vendor_terms
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Terms are kept.');
    CREATE TRIGGER vendor_bank_refuse_delete BEFORE DELETE ON payables.vendor_bank
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the account instead.');
    CREATE TRIGGER bill_refuse_delete BEFORE DELETE ON payables.bill
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Void the bill instead.');
    CREATE TRIGGER bill_line_refuse_delete BEFORE DELETE ON payables.bill_line
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('A bill keeps its lines.');
    CREATE TRIGGER run_refuse_delete BEFORE DELETE ON payables.run
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Cancel the run instead.');
    CREATE TRIGGER payment_refuse_delete BEFORE DELETE ON payables.payment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('A payment is kept.');
    CREATE TRIGGER payment_bill_refuse_change BEFORE UPDATE OR DELETE ON payables.payment_bill
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER notice_refuse_change BEFORE UPDATE OR DELETE ON payables.notice
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- A bill's amount and vendor are fixed once approved.
    CREATE FUNCTION payables.bill_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.status <> 'received' AND (NEW.amount, NEW.vendor_id, NEW.number, NEW.property_id)
           IS DISTINCT FROM (OLD.amount, OLD.vendor_id, OLD.number, OLD.property_id) THEN
            RAISE EXCEPTION 'an approved bill is fixed; void it and enter it again'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status = 'voided' AND NEW.status <> 'voided' THEN
            RAISE EXCEPTION 'a voided bill stays voided' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER bill_fixed BEFORE UPDATE ON payables.bill
        FOR EACH ROW EXECUTE FUNCTION payables.bill_fixed();

    CREATE TRIGGER origination_audit AFTER INSERT OR UPDATE ON payables.origination
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER vendor_terms_audit AFTER INSERT OR UPDATE ON payables.vendor_terms
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER vendor_bank_audit AFTER INSERT OR UPDATE ON payables.vendor_bank
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER bill_audit AFTER INSERT OR UPDATE ON payables.bill
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER run_audit AFTER INSERT OR UPDATE ON payables.run
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER payment_audit AFTER INSERT OR UPDATE ON payables.payment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The vendor payment standards, as data (decision 0005 pattern).
    INSERT INTO governance.standard (code, name, domain, response_target, response_act,
        response_before, resolution_rule, resolution_target, resolution_share,
        accountable_seat, canon_document, canon_version, canon_section, canon_text,
        effective) VALUES
    ('payables.invoice_processing', 'Vendor invoice processing', 'service_response',
     '48 hours', 'acknowledge', false, 'within', '30 days', 0.900,
     'Finance team / General Manager', 'D07', 'v68', '§06 Communication Standards; §12',
     'Invoices acknowledged within 48 hours. Payment within agreed terms: TIR''s internal '
     'target is net-30 or faster. | Invoice payment timeline: 100% within agreed terms; 90% '
     'within net-30',
     '[2026-08-27,)');

    GRANT SELECT, INSERT, UPDATE ON payables.origination, payables.vendor_terms,
        payables.vendor_bank, payables.bill, payables.run, payables.payment
        TO upp_app, upp_ledger_writer;
    GRANT SELECT, INSERT ON payables.bill_line, payables.payment_bill, payables.notice
        TO upp_app, upp_ledger_writer;
    GRANT SELECT, INSERT ON comms.message TO upp_ledger_writer;

    ALTER TABLE payables.origination ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.bill ENABLE ROW LEVEL SECURITY;
    ALTER TABLE payables.run ENABLE ROW LEVEL SECURITY;
    CREATE POLICY origination_team ON payables.origination TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY bill_team ON payables.bill TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY run_team ON payables.run TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
