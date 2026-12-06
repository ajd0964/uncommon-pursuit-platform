"""Agreement domain (enabler E04): one record for every right to occupy, serve or invest,
built first for the Kingsbrook lot lease.

- agreement.agreement: type, lifecycle status, issuing entity, property, jurisdiction.
- agreement.agreement_party: who is on it and in what role, effective-dated.
- agreement.term_version: every signing, renewal and amendment is a new version; the prior
  is kept. An agreement is active only once every lessee has signed its current version.
- agreement.signature: the evidence of each signature (F04.03).
- agreement.agreement_space: the spaces it holds, each through an occupancy claim on the
  one availability calendar, so a lot can never be leased twice for the same days.
- agreement.charge_schedule: what it bills, each line naming the ledger account it posts to.
- agreement.move_event: move-in and move-out, with the departure type D05 names.
- agreement.renewal_offer: renewal outreach against the D02 §06 clock.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-05
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TYPE agreement.agreement_type AS ENUM (
        'residential_lease', 'lot_lease', 'commercial_lease', 'reservation', 'seasonal_stay',
        'group_contract', 'home_sale', 'home_loan', 'management', 'subscription',
        'vendor_contract'
    );
    CREATE TYPE agreement.agreement_status AS ENUM (
        'draft', 'pending_signature', 'active', 'notice_given', 'ended', 'cancelled'
    );

    CREATE TABLE agreement.agreement (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        type                agreement.agreement_type NOT NULL,
        status              agreement.agreement_status NOT NULL DEFAULT 'draft',
        issuing_entity_id   uuid NOT NULL REFERENCES entity.entity (id),
        property_id         uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        jurisdiction        text NOT NULL CHECK (jurisdiction ~ '^[A-Z]{2}(-[A-Z0-9]{1,3})?$'),
        reference           text NOT NULL,
        created_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by          text DEFAULT governance.current_actor(),
        activated_at        timestamptz,
        ended_on            date,
        end_reason          text,
        UNIQUE (property_id, reference),
        CONSTRAINT agreement_end_complete CHECK (
            status NOT IN ('ended', 'cancelled') OR ended_on IS NOT NULL)
    );
    COMMENT ON TABLE agreement.agreement IS
        'Every right to occupy, serve or invest: lease, lot lease, reservation, home loan, '
        'management agreement, subscription, vendor contract. Never deleted.';
    CREATE TRIGGER agreement_refuse_delete
        BEFORE DELETE ON agreement.agreement
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Cancel or end it instead.');

    -- The lifecycle. Any other move is refused.
    CREATE FUNCTION agreement.check_transition() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.status = OLD.status THEN
            RETURN NEW;
        END IF;
        IF NOT (OLD.status, NEW.status) IN (
            ('draft', 'pending_signature'), ('draft', 'cancelled'),
            ('pending_signature', 'draft'), ('pending_signature', 'active'),
            ('pending_signature', 'cancelled'),
            ('active', 'notice_given'), ('active', 'ended'),
            ('notice_given', 'active'), ('notice_given', 'ended')) THEN
            RAISE EXCEPTION 'an agreement cannot move from % to %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'active' AND OLD.status = 'pending_signature'
           AND NOT agreement.fully_signed(NEW.id) THEN
            RAISE EXCEPTION 'agreement % is not signed by every lessee on its current terms',
                NEW.reference USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'active' AND NEW.activated_at IS NULL THEN
            NEW.activated_at := clock_timestamp();
        END IF;
        RETURN NEW;
    END $$;

    -- Parties ----------------------------------------------------------------------------

    CREATE TYPE agreement.party_role AS ENUM (
        'lessee', 'occupant', 'guarantor', 'guest', 'payer', 'billing_account',
        'owner', 'investor', 'vendor'
    );

    CREATE TABLE agreement.agreement_party (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        role          agreement.party_role NOT NULL,
        valid         daterange NOT NULL CHECK (NOT isempty(valid) AND NOT lower_inf(valid)),
        CONSTRAINT agreement_party_no_overlap EXCLUDE USING gist (
            agreement_id WITH =, party_id WITH =, role WITH =, valid WITH &&)
    );
    CREATE INDEX agreement_party_party ON agreement.agreement_party (party_id);
    CREATE TRIGGER agreement_party_refuse_delete
        BEFORE DELETE ON agreement.agreement_party
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');

    -- Terms ------------------------------------------------------------------------------

    CREATE TYPE agreement.version_kind AS ENUM ('original', 'renewal', 'amendment');

    CREATE TABLE agreement.term_version (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id     uuid NOT NULL REFERENCES agreement.agreement (id),
        version          integer NOT NULL CHECK (version >= 1),
        kind             agreement.version_kind NOT NULL,
        term             daterange NOT NULL CHECK (NOT isempty(term) AND NOT lower_inf(term)),
        month_to_month   boolean NOT NULL DEFAULT false,
        notice_days      integer CHECK (notice_days >= 0),
        document_id      uuid REFERENCES governance.document (id),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        UNIQUE (agreement_id, version),
        CONSTRAINT term_version_original_first CHECK ((version = 1) = (kind = 'original')),
        CONSTRAINT term_version_month_to_month_open CHECK (
            NOT month_to_month OR upper_inf(term))
    );
    COMMENT ON TABLE agreement.term_version IS
        'The agreement''s terms, one row per signing, renewal or amendment. A new version is '
        'added; no version is edited once signed.';

    -- Signatures -------------------------------------------------------------------------

    CREATE TABLE agreement.signature (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        term_version_id    uuid NOT NULL REFERENCES agreement.term_version (id),
        party_id           uuid NOT NULL REFERENCES identity.party (id),
        method             text NOT NULL CHECK (method IN ('electronic', 'wet_ink')),
        signed_at          timestamptz NOT NULL,
        electronic_consent uuid REFERENCES identity.consent (id),
        evidence           jsonb NOT NULL DEFAULT '{}',
        document_sha256    bytea NOT NULL CHECK (length(document_sha256) = 32),
        recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by        text DEFAULT governance.current_actor(),
        UNIQUE (term_version_id, party_id),
        CONSTRAINT signature_electronic_needs_consent CHECK (
            method <> 'electronic' OR electronic_consent IS NOT NULL)
    );
    COMMENT ON TABLE agreement.signature IS
        'Who signed which version, how and when, with the digest of the exact document signed. '
        'An electronic signature cites the signer''s consent to electronic records.';

    -- Runs with the definer's rights: a resident signing may not see the filed document row.
    CREATE FUNCTION agreement.check_signature() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        c identity.consent%ROWTYPE;
        doc bytea;
    BEGIN
        IF NEW.electronic_consent IS NOT NULL THEN
            SELECT * INTO c FROM identity.consent WHERE id = NEW.electronic_consent;
            IF c.party_id <> NEW.party_id OR NOT c.granted
               OR c.purpose <> 'electronic_records' THEN
                RAISE EXCEPTION 'electronic signature needs the signer''s own grant of consent '
                    'to electronic records' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        SELECT d.sha256 INTO doc FROM agreement.term_version v
          JOIN governance.document d ON d.id = v.document_id
         WHERE v.id = NEW.term_version_id;
        IF doc IS NULL OR doc <> NEW.document_sha256 THEN
            RAISE EXCEPTION 'the signature must be over the version''s filed document'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER signature_check
        BEFORE INSERT ON agreement.signature
        FOR EACH ROW EXECUTE FUNCTION agreement.check_signature();
    CREATE TRIGGER signature_append_only
        BEFORE UPDATE OR DELETE ON agreement.signature
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- A signed version is fixed.
    CREATE FUNCTION agreement.term_version_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM agreement.signature WHERE term_version_id = OLD.id) THEN
            RAISE EXCEPTION 'version % is signed; add a new version instead', OLD.version
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END $$;
    CREATE TRIGGER term_version_fixed
        BEFORE UPDATE OR DELETE ON agreement.term_version
        FOR EACH ROW EXECUTE FUNCTION agreement.term_version_fixed();

    CREATE FUNCTION agreement.current_version(p_agreement uuid) RETURNS agreement.term_version
    LANGUAGE sql STABLE AS $$
        SELECT * FROM agreement.term_version WHERE agreement_id = p_agreement
         ORDER BY version DESC LIMIT 1
    $$;

    -- Every lessee in force when the current version begins has signed it.
    CREATE FUNCTION agreement.fully_signed(p_agreement uuid) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        WITH v AS (SELECT * FROM agreement.current_version(p_agreement))
        SELECT EXISTS (SELECT 1 FROM v WHERE v.id IS NOT NULL)
           AND EXISTS (SELECT 1 FROM agreement.agreement_party ap, v
                        WHERE ap.agreement_id = p_agreement AND ap.role = 'lessee'
                          AND ap.valid @> lower(v.term))
           AND NOT EXISTS (
                SELECT 1 FROM agreement.agreement_party ap, v
                 WHERE ap.agreement_id = p_agreement AND ap.role = 'lessee'
                   AND ap.valid @> lower(v.term)
                   AND NOT EXISTS (SELECT 1 FROM agreement.signature s
                                    WHERE s.term_version_id = v.id
                                      AND s.party_id = ap.party_id))
    $$;

    CREATE TRIGGER agreement_transition
        BEFORE UPDATE OF status ON agreement.agreement
        FOR EACH ROW EXECUTE FUNCTION agreement.check_transition();

    -- Spaces -------------------------------------------------------------------------------

    CREATE TABLE agreement.agreement_space (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        space_id      uuid NOT NULL REFERENCES inventory.space (id),
        claim_id      uuid NOT NULL UNIQUE REFERENCES inventory.occupancy_claim (id),
        UNIQUE (agreement_id, space_id)
    );
    ALTER TABLE inventory.occupancy_claim
        ADD CONSTRAINT occupancy_claim_agreement_fk
        FOREIGN KEY (agreement_id) REFERENCES agreement.agreement (id);

    CREATE FUNCTION agreement.check_agreement_space() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        c inventory.occupancy_claim%ROWTYPE;
        a agreement.agreement%ROWTYPE;
    BEGIN
        SELECT * INTO c FROM inventory.occupancy_claim WHERE id = NEW.claim_id;
        SELECT * INTO a FROM agreement.agreement WHERE id = NEW.agreement_id;
        IF c.space_id <> NEW.space_id OR c.agreement_id IS DISTINCT FROM NEW.agreement_id THEN
            RAISE EXCEPTION 'the claim must be this agreement''s claim on this space'
                USING ERRCODE = 'check_violation';
        END IF;
        IF (SELECT property_id FROM inventory.space WHERE id = NEW.space_id) <> a.property_id THEN
            RAISE EXCEPTION 'the space is not at the agreement''s property'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER agreement_space_check
        BEFORE INSERT OR UPDATE ON agreement.agreement_space
        FOR EACH ROW EXECUTE FUNCTION agreement.check_agreement_space();

    -- Charges ------------------------------------------------------------------------------

    CREATE TYPE agreement.charge_frequency AS ENUM ('monthly', 'one_time', 'nightly');

    CREATE TABLE agreement.charge_schedule (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id    uuid NOT NULL REFERENCES agreement.agreement (id),
        code            text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_]*$'),
        description     text NOT NULL CHECK (btrim(description) <> ''),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        frequency       agreement.charge_frequency NOT NULL,
        due_day         integer CHECK (due_day BETWEEN 1 AND 28),
        ledger_account  text NOT NULL CHECK (btrim(ledger_account) <> ''),
        tax_treatment   text NOT NULL DEFAULT 'exempt'
                            CHECK (tax_treatment IN ('exempt', 'taxable')),
        effective       daterange NOT NULL CHECK (NOT isempty(effective)
                                                  AND NOT lower_inf(effective)),
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        CONSTRAINT charge_schedule_one_in_force EXCLUDE USING gist (
            agreement_id WITH =, code WITH =, effective WITH &&),
        CONSTRAINT charge_schedule_monthly_due_day CHECK (
            frequency <> 'monthly' OR due_day IS NOT NULL)
    );
    COMMENT ON TABLE agreement.charge_schedule IS
        'What an agreement bills and to which ledger account. A rate change closes the line '
        'and adds a new one, so every past bill can be traced to the rate in force.';
    CREATE TRIGGER charge_schedule_refuse_delete
        BEFORE DELETE ON agreement.charge_schedule
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the range instead.');

    -- Moves (F04.11, F04.12) ---------------------------------------------------------------

    -- D05 v73 §03, The Departure Types.
    CREATE TYPE agreement.departure_type AS ENUM (
        'voluntary', 'non_renewal_conduct', 'non_renewal_repositioning',
        'lease_enforcement', 'transfer', 'death'
    );

    CREATE TABLE agreement.move_event (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id    uuid NOT NULL REFERENCES agreement.agreement (id),
        kind            text NOT NULL CHECK (kind IN ('notice', 'move_in', 'move_out')),
        occurs_on       date NOT NULL,
        departure_type  agreement.departure_type,
        given_by        uuid REFERENCES identity.party (id),
        note            text,
        recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by     text DEFAULT governance.current_actor(),
        CONSTRAINT move_event_departure_typed CHECK (
            (kind = 'move_in') = (departure_type IS NULL)),
        CONSTRAINT move_event_one_each UNIQUE (agreement_id, kind)
    );
    CREATE TRIGGER move_event_refuse_delete
        BEFORE DELETE ON agreement.move_event
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();

    -- Renewal outreach (F04.05) against D02 §06: outreach 90 days before expiration,
    -- decision by 60 days before.
    CREATE TABLE agreement.renewal_offer (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id     uuid NOT NULL REFERENCES agreement.agreement (id),
        expires_on       date NOT NULL,
        outreach_due     date NOT NULL,
        decision_due     date NOT NULL,
        offered_on       date,
        decision         text CHECK (decision IN ('renewed', 'declined', 'not_offered')),
        decided_on       date,
        term_version_id  uuid REFERENCES agreement.term_version (id),
        CHECK ((decision IS NULL) = (decided_on IS NULL)),
        CHECK (decision IS DISTINCT FROM 'renewed' OR term_version_id IS NOT NULL),
        UNIQUE (agreement_id, expires_on)
    );

    -- Standards this domain reads, from D05 v73.
    INSERT INTO governance.standard (code, name, domain, response_target, response_act,
        accountable_seat, canon_document, canon_version, canon_section, canon_text, effective)
    VALUES ('departure.move_out_guide', 'Move-out guide provided after the Notice Conversation',
     'service_response', '24 hours', 'complete', 'General Manager', 'D05', 'v73', '§04',
     'The move-out guide is provided within 24 hours of the Notice Conversation, not in the '
     'conversation itself.', '[2026-08-29,)');

    -- Audit and access ------------------------------------------------------------------------

    CREATE TRIGGER agreement_audit AFTER INSERT OR UPDATE ON agreement.agreement
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER agreement_party_audit AFTER INSERT OR UPDATE ON agreement.agreement_party
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER term_version_audit AFTER INSERT OR UPDATE ON agreement.term_version
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER signature_audit AFTER INSERT ON agreement.signature
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER charge_schedule_audit AFTER INSERT OR UPDATE ON agreement.charge_schedule
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER move_event_audit AFTER INSERT ON agreement.move_event
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT USAGE ON SCHEMA agreement TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA agreement TO upp_app;
    REVOKE UPDATE ON agreement.signature FROM upp_app;

    CREATE FUNCTION agreement.in_scope(p_agreement uuid, p_scope uuid[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM agreement.agreement a
                        WHERE a.id = p_agreement AND a.property_id = ANY (p_scope))
    $$;

    -- A party on an agreement sees it (a resident sees their own lease); a team sees its
    -- properties' agreements.
    CREATE FUNCTION agreement.party_on(p_agreement uuid, p_party uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT p_party IS NOT NULL AND EXISTS (
            SELECT 1 FROM agreement.agreement_party ap
             WHERE ap.agreement_id = p_agreement AND ap.party_id = p_party)
    $$;

    ALTER TABLE agreement.agreement ENABLE ROW LEVEL SECURITY;
    CREATE POLICY agreement_read ON agreement.agreement FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[])
               OR agreement.party_on(id, (SELECT governance.actor_party())));
    CREATE POLICY agreement_write ON agreement.agreement FOR INSERT TO upp_app
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY agreement_update ON agreement.agreement FOR UPDATE TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )
    for table in (
        "agreement_party",
        "term_version",
        "agreement_space",
        "charge_schedule",
        "move_event",
        "renewal_offer",
    ):
        op.execute(
            f"""
        ALTER TABLE agreement.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_read ON agreement.{table} FOR SELECT TO upp_app
            USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[])
                   OR agreement.party_on(agreement_id, (SELECT governance.actor_party())));
        CREATE POLICY {table}_insert ON agreement.{table} FOR INSERT TO upp_app
            WITH CHECK (agreement.in_scope(agreement_id,
                                           (SELECT governance.team_entities())::uuid[]));
        CREATE POLICY {table}_update ON agreement.{table} FOR UPDATE TO upp_app
            USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]))
            WITH CHECK (agreement.in_scope(agreement_id,
                                           (SELECT governance.team_entities())::uuid[]));
        """
        )
    op.execute(
        """
    ALTER TABLE agreement.signature ENABLE ROW LEVEL SECURITY;
    -- A signer records their own signature; a team records wet-ink signatures it witnessed.
    CREATE POLICY signature_read ON agreement.signature FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party())
               OR EXISTS (SELECT 1 FROM agreement.term_version v WHERE v.id = term_version_id));
    CREATE POLICY signature_insert ON agreement.signature FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party())
                    OR (method = 'wet_ink' AND EXISTS (
                        SELECT 1 FROM agreement.term_version v
                         WHERE v.id = term_version_id
                           AND agreement.in_scope(v.agreement_id,
                                   (SELECT governance.team_entities())::uuid[]))));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
