"""Household bank accounts, ACH debits and autopay (decision 0053).

Ara, 2026-12-09: "we need to be able to securely store credit card, debit card and bank
account info for auto payments." Cards are already vaulted (decision 0034). This adds:

- Household bank accounts on file. The account number is sealed in vault.bank_account under
  the vault's own key ring, exactly as vendor accounts are (decision 0050). payments.bank_method
  ties the token to the household and the community and carries its validation. Nacha requires
  a WEB debit's account to be validated before its first use and before any change to it
  (Supplementing Fraud Detection Standards for WEB Debits, effective 2021-03-19; nacha.org,
  read 2026-12-09). Validation is by micro-entries: two credits under $1 with the company
  entry description ACCTVERIFY (Nacha Micro-Entries rule, phase 1 2022-09-16; read
  2026-12-09). The amounts are kept only as a keyed hash; three wrong answers fail the account.
- ACH debits from a household's account (payments.ach_debit), each in a Nacha file whose text
  is never stored, only its SHA-256 (payments.ach_file). A return reopens the balance.
- Autopay (payments.autopay): the household's own authorization, kept word for word with its
  SHA-256, who signed it, when and from where, as Regulation E requires for preauthorized
  transfers (12 CFR 1005.10(b): "authorized only by a writing signed or similarly
  authenticated by the consumer", with a copy to the consumer). It is ended, never edited or
  deleted, so the record outlives it (Nacha: kept two years after it ends). Each month's run
  is one row in payments.autopay_run, so a month can never be drawn twice.

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-09
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Household bank accounts on file ---------------------------------------------------------

    CREATE TABLE payments.bank_method (
        token        text PRIMARY KEY REFERENCES vault.bank_account (token),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        method       text NOT NULL DEFAULT 'micro_entries' CHECK (method IN ('micro_entries')),
        check_hash   text NOT NULL CHECK (check_hash ~ '^[0-9a-f]{64}$'),
        sent_on      date NOT NULL,
        attempts     smallint NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
        status       text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'verified', 'failed', 'removed')),
        decided_at   timestamptz,
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX bank_method_party ON payments.bank_method (party_id);
    COMMENT ON TABLE payments.bank_method IS
        'A household bank account on file: the vault token, its community and its validation '
        'by micro-entries. The amounts sent are kept only as a keyed hash.';

    CREATE FUNCTION payments.bank_method_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a bank account on file is removed, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.token, NEW.property_id, NEW.party_id, NEW.method, NEW.check_hash, NEW.sent_on,
            NEW.created_at) IS DISTINCT FROM
           (OLD.token, OLD.property_id, OLD.party_id, OLD.method, OLD.check_hash, OLD.sent_on,
            OLD.created_at)
           OR NEW.attempts < OLD.attempts
           OR (NEW.status <> OLD.status AND NOT (
                (OLD.status = 'pending' AND NEW.status IN ('verified', 'failed', 'removed'))
             OR (OLD.status IN ('verified', 'failed') AND NEW.status = 'removed')))
           OR (OLD.status = 'removed' AND NEW IS DISTINCT FROM OLD)
        THEN
            RAISE EXCEPTION 'a bank account on file moves only forward: pending, then verified '
                'or failed, then removed' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER bank_method_change BEFORE UPDATE OR DELETE ON payments.bank_method
        FOR EACH ROW EXECUTE FUNCTION payments.bank_method_change();
    CREATE TRIGGER bank_method_audit AFTER INSERT OR UPDATE ON payments.bank_method
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- ACH debits and the files that carried them ---------------------------------------------

    CREATE TABLE payments.ach_file (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        effective_on  date NOT NULL,
        entries       integer NOT NULL CHECK (entries > 0),
        total         numeric(14, 2) NOT NULL CHECK (total > 0),
        sha256        char(64) NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
        bank          text NOT NULL,
        acknowledgment text,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor()
    );
    CREATE TRIGGER ach_file_append_only BEFORE UPDATE OR DELETE ON payments.ach_file
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    COMMENT ON TABLE payments.ach_file IS
        'A Nacha file of household debits. The text carries account numbers and is never '
        'stored; its SHA-256 proves which file was sent.';

    CREATE TABLE payments.ach_debit (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id         uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id        uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id            uuid NOT NULL REFERENCES identity.party (id),
        token               text NOT NULL REFERENCES payments.bank_method (token),
        amount              numeric(12, 2) NOT NULL CHECK (amount > 0),
        sec                 char(3) NOT NULL DEFAULT 'WEB' CHECK (sec IN ('WEB', 'PPD')),
        recurring           boolean NOT NULL DEFAULT false,
        created_on          date NOT NULL,
        status              text NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'sent', 'settled', 'returned')),
        payment_id          uuid NOT NULL UNIQUE REFERENCES ledger.payment (id),
        file_id             uuid REFERENCES payments.ach_file (id),
        trace               char(15),
        settled_on          date,
        return_code         char(3) CHECK (return_code IS NULL OR return_code ~ '^R[0-9]{2}$'),
        returned_on         date,
        returned_charge_id  uuid REFERENCES ledger.charge (id),
        created_at          timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX ach_debit_property ON payments.ach_debit (property_id, status);
    CREATE INDEX ach_debit_agreement ON payments.ach_debit (agreement_id);

    CREATE FUNCTION payments.ach_debit_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'an ACH debit is never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.id, NEW.property_id, NEW.agreement_id, NEW.party_id, NEW.token, NEW.amount,
            NEW.sec, NEW.recurring, NEW.created_on, NEW.payment_id, NEW.created_at)
           IS DISTINCT FROM
           (OLD.id, OLD.property_id, OLD.agreement_id, OLD.party_id, OLD.token, OLD.amount,
            OLD.sec, OLD.recurring, OLD.created_on, OLD.payment_id, OLD.created_at)
           OR (NEW.status <> OLD.status AND NOT (
                (OLD.status = 'pending' AND NEW.status = 'sent')
             OR (OLD.status = 'sent' AND NEW.status IN ('settled', 'returned'))
             OR (OLD.status = 'settled' AND NEW.status = 'returned')))
           OR (OLD.file_id IS NOT NULL AND NEW.file_id IS DISTINCT FROM OLD.file_id)
           OR (OLD.status = 'returned' AND NEW IS DISTINCT FROM OLD)
        THEN
            RAISE EXCEPTION 'an ACH debit moves only forward: pending, sent, then settled or '
                'returned' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER ach_debit_change BEFORE UPDATE OR DELETE ON payments.ach_debit
        FOR EACH ROW EXECUTE FUNCTION payments.ach_debit_change();
    CREATE TRIGGER ach_debit_audit AFTER INSERT OR UPDATE ON payments.ach_debit
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Autopay ---------------------------------------------------------------------------------

    CREATE TABLE payments.autopay (
        id                   uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id          uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id         uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id             uuid NOT NULL REFERENCES identity.party (id),
        method_kind          text NOT NULL CHECK (method_kind IN ('card', 'bank')),
        token                text NOT NULL CHECK (token ~ '^tok_[vb]_'),
        method_words         text NOT NULL CHECK (btrim(method_words) <> ''),
        rule                 text NOT NULL CHECK (rule IN ('balance', 'fixed')),
        limit_amount         numeric(12, 2) NOT NULL CHECK (limit_amount > 0),
        pay_day              smallint NOT NULL CHECK (pay_day BETWEEN 1 AND 28),
        starts_on            date NOT NULL,
        authorization_text   text NOT NULL CHECK (btrim(authorization_text) <> ''),
        authorization_sha256 char(64) NOT NULL CHECK (authorization_sha256 ~ '^[0-9a-f]{64}$'),
        signed_name          text NOT NULL CHECK (btrim(signed_name) <> ''),
        authorized_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        authorized_from      text,
        authorized_agent     text,
        status               text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'ended')),
        ended_at             timestamptz,
        ended_by             text,
        end_reason           text,
        CHECK ((status = 'active') = (ended_at IS NULL)),
        CHECK (status = 'active' OR btrim(coalesce(end_reason, '')) <> '')
    );
    CREATE UNIQUE INDEX autopay_one_per_home ON payments.autopay (agreement_id)
        WHERE status = 'active';
    CREATE INDEX autopay_property ON payments.autopay (property_id, status);
    COMMENT ON TABLE payments.autopay IS
        'A household''s authorization to draw its account or card each month, kept word for '
        'word. Ended, never edited or deleted (Regulation E 1005.10(b); Nacha retention).';

    CREATE FUNCTION payments.autopay_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'an autopay authorization is ended, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status = 'ended'
           OR (NEW.id, NEW.property_id, NEW.agreement_id, NEW.party_id, NEW.method_kind,
               NEW.token, NEW.method_words, NEW.rule, NEW.limit_amount, NEW.pay_day,
               NEW.starts_on, NEW.authorization_text, NEW.authorization_sha256,
               NEW.signed_name, NEW.authorized_at, NEW.authorized_from, NEW.authorized_agent)
              IS DISTINCT FROM
              (OLD.id, OLD.property_id, OLD.agreement_id, OLD.party_id, OLD.method_kind,
               OLD.token, OLD.method_words, OLD.rule, OLD.limit_amount, OLD.pay_day,
               OLD.starts_on, OLD.authorization_text, OLD.authorization_sha256,
               OLD.signed_name, OLD.authorized_at, OLD.authorized_from, OLD.authorized_agent)
        THEN
            RAISE EXCEPTION 'an autopay authorization is never changed; end it and sign a new one'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER autopay_change BEFORE UPDATE OR DELETE ON payments.autopay
        FOR EACH ROW EXECUTE FUNCTION payments.autopay_change();
    CREATE TRIGGER autopay_audit AFTER INSERT OR UPDATE ON payments.autopay
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE payments.autopay_run (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        autopay_id    uuid NOT NULL REFERENCES payments.autopay (id),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        period        date NOT NULL CHECK (extract(day FROM period) = 1),
        run_on        date NOT NULL,
        balance       numeric(12, 2) NOT NULL,
        amount        numeric(12, 2) NOT NULL CHECK (amount >= 0),
        outcome       text NOT NULL CHECK (outcome IN ('paid', 'nothing_owed', 'failed')),
        detail        text,
        intent_id     uuid REFERENCES payments.intent (id),
        ach_debit_id  uuid REFERENCES payments.ach_debit (id),
        at            timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (autopay_id, period),
        CHECK ((outcome = 'paid') = (amount > 0))
    );
    CREATE INDEX autopay_run_property ON payments.autopay_run (property_id, run_on);
    CREATE TRIGGER autopay_run_append_only BEFORE UPDATE OR DELETE ON payments.autopay_run
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    COMMENT ON TABLE payments.autopay_run IS
        'One month of one autopay: what was owed, what was drawn and how it went. One row per '
        'month, so a month is never drawn twice.';

    CREATE TABLE payments.autopay_notice (
        autopay_id  uuid NOT NULL REFERENCES payments.autopay (id),
        period      date NOT NULL,
        kind        text NOT NULL CHECK (kind IN ('upcoming')),
        message_id  uuid,
        at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (autopay_id, period, kind)
    );
    CREATE TRIGGER autopay_notice_append_only BEFORE UPDATE OR DELETE ON payments.autopay_notice
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- What happened to each, in order, for the office and the household -----------------------

    CREATE TABLE payments.method_event (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        subject      text NOT NULL CHECK (subject IN ('bank', 'card', 'autopay', 'debit')),
        ref          text NOT NULL,
        kind         text NOT NULL CHECK (btrim(kind) <> ''),
        detail       text,
        at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        by           text DEFAULT governance.current_actor()
    );
    CREATE INDEX method_event_party ON payments.method_event (party_id, at);
    CREATE TRIGGER method_event_append_only BEFORE UPDATE OR DELETE ON payments.method_event
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- Where to send a household its autopay copy, receipts and notices: the newest email on
    -- file, and whether the household's own preferences allow it for that purpose (comms
    -- decision 0029: notices the law requires, purpose 'legal', are never suppressed).
    CREATE FUNCTION payments.household_email(p_party uuid, p_purpose text)
    RETURNS TABLE (email text, allowed boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT (SELECT c.value FROM identity.contact_point c WHERE c.party_id = p_party
                   AND c.channel = 'email' AND c.retired_at IS NULL
                 ORDER BY c.created_at DESC LIMIT 1),
               comms.may_reach(p_party, p_purpose, 'email'::identity.channel)
    $$;
    REVOKE ALL ON FUNCTION payments.household_email(uuid, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION payments.household_email(uuid, text) TO upp_ledger_writer;

    GRANT SELECT ON payments.bank_method, payments.ach_file, payments.ach_debit,
        payments.autopay, payments.autopay_run, payments.autopay_notice, payments.method_event
        TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON payments.bank_method, payments.ach_debit, payments.autopay
        TO upp_ledger_writer;
    GRANT SELECT, INSERT ON payments.ach_file, payments.autopay_run, payments.autopay_notice,
        payments.method_event TO upp_ledger_writer;
    GRANT SELECT, INSERT, UPDATE ON vault.bank_account TO upp_vault;
    """
    )
    team = "property_id = ANY ((SELECT governance.team_entities())::uuid[])"
    for table, own in (
        ("bank_method", True),
        ("ach_debit", True),
        ("autopay", True),
        ("autopay_run", True),
        ("method_event", True),
        ("ach_file", False),
    ):
        extra = " OR party_id = (SELECT governance.actor_party())" if own else ""
        op.execute(
            f"""
        ALTER TABLE payments.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON payments.{table} FOR SELECT TO upp_app
            USING ({team}{extra});
        CREATE POLICY {table}_writer ON payments.{table} TO upp_ledger_writer
            USING (true) WITH CHECK (true);
        """
        )
    op.execute(
        """
    ALTER TABLE payments.autopay_notice ENABLE ROW LEVEL SECURITY;
    CREATE POLICY autopay_notice_read ON payments.autopay_notice FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM payments.autopay a WHERE a.id = autopay_id));
    CREATE POLICY autopay_notice_writer ON payments.autopay_notice TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
