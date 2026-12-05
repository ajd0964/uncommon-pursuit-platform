"""Governance: canon standards as data, retention classes, the jurisdiction rules library,
the audit trail, documents filed under shortcodes, legal holds and the records-status log.

Every value seeded here is copied from the canon document named on its row, read from the
governing edition at 00_Canon/Artifacts on 2026-12-05:

- D02, The Uncommon Pursuit Playbook, v157 (2026-08-29): §06 Response Time Standards and
  the Authority Principle; §08 Post-Crisis Resident Recovery; §18 resident data; §22
  incident documentation.
- D17, Property Operating Supplements, v94 (2026-08-29): §14 Record Retention Schedule.
- D24, Information Stewardship Standard, v15 (2026-08-27): §07 access and correction;
  §08 retention and lifecycle.

A change to a standard is a new row with a new effective range; the old row is closed,
never edited, so the platform's behaviour on any past date can be traced to the canon line
that governed it. Decision 0005 records the design.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-05
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- 1. Canon standards ------------------------------------------------------------------

    CREATE TABLE governance.standard (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        code               text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$'),
        name               text NOT NULL CHECK (btrim(name) <> ''),
        domain             text NOT NULL CHECK (domain IN (
                               'service_response', 'authority', 'incident',
                               'information_rights', 'retention')),
        -- first clock: how soon the first act is owed, and what that act is
        response_target    interval,
        response_act       text CHECK (response_act IN (
                               'on_site', 'acknowledge', 'respond', 'notify', 'inspect',
                               'outreach', 'report', 'check_in', 'complete')),
        -- a response measured before an event (move-in, lease expiry) rather than after one
        response_before    boolean NOT NULL DEFAULT false,
        -- second clock: resolution
        resolution_rule    text CHECK (resolution_rule IN (
                               'within', 'same_day', 'same_evening', 'before_keys',
                               'before_event', 'none')),
        resolution_target  interval,
        resolution_share   numeric(4, 3) CHECK (resolution_share > 0 AND resolution_share <= 1),
        amount             numeric(12, 2) CHECK (amount >= 0),
        accountable_seat   text,
        canon_document     text NOT NULL CHECK (canon_document ~ '^(D[0-9]{2}|FC|TE_[A-Za-z]+)$'),
        canon_version      text NOT NULL CHECK (canon_version ~ '^v[0-9]+$'),
        canon_section      text NOT NULL CHECK (btrim(canon_section) <> ''),
        canon_text         text NOT NULL CHECK (btrim(canon_text) <> ''),
        effective          daterange NOT NULL CHECK (NOT isempty(effective)
                                                     AND NOT lower_inf(effective)),
        note               text,
        recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by        text DEFAULT governance.current_actor(),
        CONSTRAINT standard_one_in_force EXCLUDE USING gist (code WITH =, effective WITH &&),
        CONSTRAINT standard_resolution_complete CHECK (
            resolution_rule IS DISTINCT FROM 'within' OR resolution_target IS NOT NULL)
    );

    COMMENT ON TABLE governance.standard IS
        'Each canon-set target the platform enforces, with the document, version, section '
        'and words it comes from. Changed by closing the row and adding a new one.';

    -- Only the end of the effective range may change; everything else is the record.
    CREATE FUNCTION governance.standard_only_closes() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (to_jsonb(NEW) - 'effective') <> (to_jsonb(OLD) - 'effective')
           OR lower(NEW.effective) <> lower(OLD.effective) THEN
            RAISE EXCEPTION 'a standard is changed by closing it and adding a new row'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER standard_only_closes
        BEFORE UPDATE ON governance.standard
        FOR EACH ROW EXECUTE FUNCTION governance.standard_only_closes();
    CREATE TRIGGER standard_refuse_delete
        BEFORE DELETE ON governance.standard
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the effective range.');

    CREATE FUNCTION governance.standard_at(p_code text, p_on date DEFAULT current_date)
    RETURNS governance.standard LANGUAGE plpgsql STABLE AS $$
    DECLARE
        s governance.standard;
    BEGIN
        SELECT * INTO s FROM governance.standard WHERE code = p_code AND effective @> p_on;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'no standard % in force on %', p_code, p_on
                USING ERRCODE = 'no_data_found';
        END IF;
        RETURN s;
    END $$;

    -- D02 v157 §06 Response Time Standards (table: service category, response target,
    -- resolution target, accountability).
    INSERT INTO governance.standard (code, name, domain, response_target, response_act,
        response_before, resolution_rule, resolution_target, resolution_share,
        accountable_seat, canon_document, canon_version, canon_section, canon_text,
        effective) VALUES
    ('service.emergency_maintenance', 'Emergency maintenance', 'service_response',
     '60 minutes', 'on_site', false, 'same_day', NULL, NULL, 'On-call technician',
     'D02', 'v157', '§06 Response Time Standards',
     'Emergency maintenance | On-site within 60 min | Same day | On-call technician',
     '[2026-08-29,)'),
    ('service.routine_maintenance', 'Routine maintenance', 'service_response',
     '4 hours', 'acknowledge', false, 'within', '24 hours', 0.900, 'Maintenance lead',
     'D02', 'v157', '§06 Response Time Standards',
     'Routine maintenance | Acknowledgment under 4 hrs | 90% within 24 hrs | Maintenance lead',
     '[2026-08-29,)'),
    ('service.resident_inquiry', 'Resident inquiry (email/phone)', 'service_response',
     '4 hours', 'respond', false, 'within', '24 hours', NULL, 'General Manager',
     'D02', 'v157', '§06 Response Time Standards',
     'Resident inquiry (email/phone) | Response within 4 hrs | Resolution within 24 hrs | '
     'General Manager', '[2026-08-29,)'),
    ('service.package_notification', 'Package delivery notification', 'service_response',
     '30 minutes', 'notify', false, 'none', NULL, NULL, 'Concierge/office team member',
     'D02', 'v157', '§06 Response Time Standards',
     'Package delivery notification | Within 30 min of receipt | N/A | '
     'Concierge/office team member', '[2026-08-29,)'),
    ('service.noise_neighbor', 'Noise or neighbor concern', 'service_response',
     '30 minutes', 'acknowledge', false, 'same_evening', NULL, NULL, 'On-duty team member',
     'D02', 'v157', '§06 Response Time Standards',
     'Noise or neighbor concern | Acknowledgment under 30 min | Same evening | '
     'On-duty team member', '[2026-08-29,)'),
    ('service.move_in_punch_list', 'Move-in punch list', 'service_response',
     '48 hours', 'inspect', true, 'before_keys', NULL, 1.000, 'Maintenance lead',
     'D02', 'v157', '§06 Response Time Standards',
     'Move-in punch list | Inspection 48 hrs prior | 100% before keys | Maintenance lead',
     '[2026-08-29,)'),
    ('service.online_review', 'Online review (any platform)', 'service_response',
     '24 hours', 'respond', false, 'within', '48 hours', NULL, 'General Manager',
     'D02', 'v157', '§06 Response Time Standards',
     'Online review (any platform) | Response within 24 hrs | Issue triage within 48 hrs | '
     'General Manager', '[2026-08-29,)'),
    ('service.renewal_outreach', 'Lease/site renewal outreach', 'service_response',
     '90 days', 'outreach', true, 'before_event', '60 days', NULL, 'General Manager',
     'D02', 'v157', '§06 Response Time Standards',
     'Lease/site renewal outreach | 90 days before expiration | Decision by 60 days | '
     'General Manager', '[2026-08-29,)'),
    ('service.tour_request', 'Tour request response', 'service_response',
     '60 minutes', 'respond', false, 'within', '48 hours', NULL, 'Leasing team',
     'D02', 'v157', '§06 Response Time Standards',
     'Tour request response | Within 60 min | Tour within 48 hrs | Leasing team',
     '[2026-08-29,)');

    -- D02 v157 §06 The Authority Principle. A guideline is a documentation trigger, not an
    -- authorization gate (§06 Escalation Response Standard): the platform never blocks a
    -- gesture for exceeding it; it requires the daily-log entry.
    INSERT INTO governance.standard (code, name, domain, amount, accountable_seat,
        canon_document, canon_version, canon_section, canon_text, effective, note) VALUES
    ('authority.front_desk', 'Front desk / community office per-incident guideline',
     'authority', 100, 'Front desk / community office team member', 'D02', 'v157',
     '§06 The Authority Principle',
     'Front desk / community office team member: $100 per-incident guideline.',
     '[2026-08-29,)', 'Documentation trigger, not an authorization gate.'),
    ('authority.maintenance_technician', 'Maintenance technician per-incident guideline',
     'authority', 250, 'Maintenance technician', 'D02', 'v157', '§06 The Authority Principle',
     'Maintenance technician: $250 per-incident guideline.', '[2026-08-29,)',
     'Documentation trigger, not an authorization gate.'),
    ('authority.general_manager', 'General Manager per-incident guideline', 'authority', 500,
     'General Manager', 'D02', 'v157', '§06 The Authority Principle',
     'General Manager: $500 per-incident guideline.', '[2026-08-29,)',
     'Documentation trigger, not an authorization gate. Superseded inside a formal '
     'Recovery Conversation by the D13 tier authority.'),
    ('authority.on_call_emergency', 'On-call emergency per-incident guideline', 'authority',
     1000, 'On-call team member', 'D02', 'v157', '§06 The Authority Principle',
     'On-call team member emergency authority: $1,000 per-incident guideline. Applies when '
     'the General Manager is not immediately reachable (not reachable within five minutes '
     'of the incident becoming known) and emergency action is required to protect resident '
     'safety or comfort.', '[2026-08-29,)', 'Documentation trigger, not an authorization gate.');

    INSERT INTO governance.standard (code, name, domain, response_target, response_act,
        accountable_seat, canon_document, canon_version, canon_section, canon_text,
        effective) VALUES
    ('authority.on_call_trigger', 'General Manager unreachable: on-call emergency authority',
     'authority', '5 minutes', 'respond', 'On-call team member', 'D02', 'v157',
     '§06 The Authority Principle',
     'not reachable within five minutes of the incident becoming known', '[2026-08-29,)'),
    ('authority.absence_transfer', 'General Manager absence: authority transfers to senior '
     'team member on shift', 'authority', '15 minutes', 'respond', 'Senior team member on shift',
     'D02', 'v157', '§06 Authority in the General Manager''s Absence',
     'When the General Manager is unavailable (in transit, off-site, or unreachable within '
     'fifteen minutes) the senior team member on shift assumes the General Manager''s '
     'operational authority for the duration of the absence.', '[2026-08-29,)'),
    ('crisis.post_crisis_check_in', 'Post-crisis personal check-in with every affected resident',
     'incident', '48 hours', 'check_in', 'General Manager', 'D02', 'v157',
     '§08 Post-Crisis Resident Recovery',
     'After any major emergency, the General Manager conducts a personal check-in with every '
     'affected resident within 48 hours.', '[2026-08-29,)'),
    ('incident.data_breach_report', 'Suspected data breach reported to the General Manager and '
     'the Principal', 'incident', '2 hours', 'report', 'General Manager', 'D02', 'v157', '§18',
     'Any suspected data breach (unauthorized access, lost device, compromised credentials) '
     'is reported to the General Manager and the Principal within 2 hours and documented as '
     'an incident.', '[2026-08-29,)'),
    ('incident.written_report', 'Written incident report', 'incident', '24 hours', 'report',
     'General Manager', 'D02', 'v157', '§22',
     'Any incident involving injury, property damage exceeding $1,000, law enforcement '
     'involvement, or potential legal exposure must be documented in a written incident '
     'report within 24 hours.', '[2026-08-29,)'),
    ('incident.threatening_interaction_notice', 'Threatening or unsafe interaction: General '
     'Manager notified', 'incident', '2 hours', 'notify', 'General Manager', 'D02', 'v157',
     '§22', 'The General Manager is notified within two hours.', '[2026-08-29,)'),
    ('incident.damage_claim_escalation', 'Damage claim above the General Manager''s authority '
     'presented to executive leadership and the Principal', 'incident', '24 hours', 'report',
     'General Manager', 'D02', 'v157', '§22',
     'the General Manager presents the claim to executive leadership and the Principal within '
     '24 hours.', '[2026-08-29,)'),
    ('rights.access_summary', 'Dossier access summary to the resident', 'information_rights',
     '30 days', 'complete', 'General Manager', 'D24', 'v15', '§07 Access',
     'The summary is provided within 30 days, in writing, by the General Manager.',
     '[2026-08-27,)'),
    ('rights.correction', 'Dossier correction', 'information_rights', '7 days', 'complete',
     'General Manager', 'D24', 'v15', '§07 Correction',
     'The correction is made within seven days. The General Manager confirms the correction '
     'in writing.', '[2026-08-27,)'),
    ('rights.inactivation_at_departure', 'Operational dossier categories made inactive after '
     'departure', 'information_rights', '90 days', 'complete', 'General Manager', 'D24', 'v15',
     '§08 At lease termination',
     'Operational categories that supported active service are made inactive within 90 days '
     'of departure, with access restricted to the General Manager and the Principal.',
     '[2026-08-27,)'),
    ('rights.alumni_period', 'Alumni dossier review after departure', 'information_rights',
     '7 years', 'complete', 'General Manager', 'D24', 'v15', '§08 Alumni period',
     'Information retained for the alumni relationship is bounded to seven years '
     'post-departure', '[2026-08-27,)');

    -- 2. Retention classes (D17 v94 §14) ---------------------------------------------------

    CREATE TABLE governance.retention_class (
        code             text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]*$'),
        category         text NOT NULL UNIQUE,
        period           interval,              -- NULL with permanent or a rule
        permanent        boolean NOT NULL DEFAULT false,
        starts_at        text NOT NULL CHECK (starts_at IN (
                             'lease_termination', 'separation', 'completion', 'closure',
                             'matter_closed', 'creation', 'last_contact', 'none')),
        rule_text        text NOT NULL,
        canon_document   text NOT NULL,
        canon_version    text NOT NULL,
        canon_section    text NOT NULL,
        CHECK (permanent OR period IS NOT NULL OR starts_at = 'none')
    );
    COMMENT ON TABLE governance.retention_class IS
        'Minimum retention by document category. At the end of a period a record is made '
        'inactive and access-restricted with the Principal''s approval, never destroyed '
        '(D17 §14).';

    INSERT INTO governance.retention_class
        (code, category, period, permanent, starts_at, rule_text, canon_document,
         canon_version, canon_section) VALUES
    ('lease_agreement', 'Lease agreements', '7 years', false, 'lease_termination',
     '7 years after lease termination', 'D17', 'v94', '§14'),
    ('condition_report', 'Move-in / move-out condition reports', '7 years', false,
     'lease_termination', '7 years after lease termination', 'D17', 'v94', '§14'),
    ('payment_history', 'Payment histories', '7 years', false, 'lease_termination',
     '7 years after lease termination', 'D17', 'v94', '§14'),
    ('service_record', 'Service and maintenance records', '7 years', false,
     'lease_termination', '7 years after lease termination', 'D17', 'v94', '§14'),
    ('security_deposit', 'Security deposit documentation', '7 years', false,
     'lease_termination', '7 years after lease termination', 'D17', 'v94', '§14'),
    ('personnel', 'Training and personnel files', '7 years', false, 'separation',
     '7 years after separation', 'D17', 'v94', '§14'),
    ('environmental', 'Environmental and remediation records', '10 years', false,
     'completion', '10 years after completion', 'D17', 'v94', '§14'),
    ('insurance_claim', 'Insurance claims', '10 years', false, 'closure',
     '10 years after closure', 'D17', 'v94', '§14'),
    ('legal_correspondence', 'Legal correspondence', '10 years', false, 'matter_closed',
     '10 years after matter closes', 'D17', 'v94', '§14'),
    ('incident_report', 'Incident and safety reports', '10 years', false, 'creation',
     '10 years', 'D17', 'v94', '§14'),
    ('financial_statement', 'Financial statements', NULL, true, 'none', 'Permanent',
     'D17', 'v94', '§14'),
    ('tax_record', 'Tax records', NULL, true, 'none', 'Permanent', 'D17', 'v94', '§14'),
    ('acquisition', 'Acquisition documents', NULL, true, 'none', 'Permanent',
     'D17', 'v94', '§14'),
    ('resident_dossier', 'Resident Intelligence Dossier', '90 days', false,
     'lease_termination',
     'Made inactive within 90 days of lease termination (alumni record exception: retained '
     'until five-year sequence completes or resident opts out)', 'D17', 'v94', '§14'),
    ('prospect_inquiry', 'Prospect inquiry data', '12 months', false, 'last_contact',
     'Made inactive within 12 months of last contact, retained; never used for purposes '
     'other than leasing follow-up', 'D17', 'v94', '§14');

    -- 3. Jurisdiction rules library (F13.06) -----------------------------------------------

    CREATE TABLE governance.jurisdiction_rule (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        jurisdiction    text NOT NULL CHECK (jurisdiction ~ '^[A-Z]{2}(-[A-Z0-9]{1,3})?$'),
        topic           text NOT NULL CHECK (topic ~ '^[a-z][a-z0-9_.]*$'),
        applies_to      text[] NOT NULL DEFAULT '{}',   -- agreement types; empty = all
        rule_text       text NOT NULL CHECK (btrim(rule_text) <> ''),
        value           jsonb NOT NULL DEFAULT '{}',
        source_citation text NOT NULL CHECK (btrim(source_citation) <> ''),
        source_url      text CHECK (source_url ~ '^https://'),
        verified_on     date NOT NULL,
        confidence      text NOT NULL CHECK (confidence IN ('confirmed', 'inferred')),
        counsel_review  text NOT NULL DEFAULT 'pending'
                            CHECK (counsel_review IN ('pending', 'reviewed')),
        effective       daterange NOT NULL CHECK (NOT isempty(effective)),
        recorded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by     text DEFAULT governance.current_actor(),
        CONSTRAINT jurisdiction_rule_one_in_force
            EXCLUDE USING gist (jurisdiction WITH =, topic WITH =, effective WITH &&)
    );
    COMMENT ON TABLE governance.jurisdiction_rule IS
        'Local law that varies by property (deposit limits, notice periods, return deadlines), '
        'each with its public source, the date it was verified and whether it is confirmed '
        'from the source or inferred. The regulation is the floor; the canon may exceed it.';
    CREATE TRIGGER jurisdiction_rule_refuse_delete
        BEFORE DELETE ON governance.jurisdiction_rule
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Close the effective range.');

    -- 4. The audit trail (F01.13) -----------------------------------------------------------

    CREATE TABLE governance.audit_event (
        id            uuid NOT NULL DEFAULT governance.uuid_v7(),
        occurred_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        action        text NOT NULL CHECK (action IN (
                          'insert', 'update', 'delete', 'view', 'export', 'agent_action')),
        table_name    text NOT NULL,
        record_id     uuid,
        actor         text,
        actor_party   uuid,
        db_role       text NOT NULL DEFAULT current_user,
        reason        text,
        purpose       text,
        standard_code text,
        columns       text[],
        PRIMARY KEY (id, occurred_at)
    ) PARTITION BY RANGE (occurred_at);
    CREATE TABLE governance.audit_event_default PARTITION OF governance.audit_event DEFAULT;
    CREATE INDEX audit_event_record ON governance.audit_event (table_name, record_id);

    COMMENT ON TABLE governance.audit_event IS
        'Every change to an audited table and every logged view of restricted data, by month. '
        'Records which columns changed, never their values, so the trail holds no personal '
        'data of its own. Append-only.';

    CREATE FUNCTION governance.refuse_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END $$;
    CREATE TRIGGER audit_event_append_only
        BEFORE UPDATE OR DELETE ON governance.audit_event
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- Monthly partitions, created ahead by a scheduled job (and here for the first months).
    CREATE FUNCTION governance.ensure_audit_partitions(p_months_ahead integer DEFAULT 3)
    RETURNS void LANGUAGE plpgsql AS $$
    DECLARE
        m date := date_trunc('month', now())::date;
        name text;
    BEGIN
        FOR i IN 0..p_months_ahead LOOP
            name := format('audit_event_%s', to_char(m, 'YYYY_MM'));
            IF to_regclass('governance.' || name) IS NULL THEN
                EXECUTE format(
                    'CREATE TABLE governance.%I PARTITION OF governance.audit_event '
                    'FOR VALUES FROM (%L) TO (%L)', name, m, (m + interval '1 month')::date);
            END IF;
            m := (m + interval '1 month')::date;
        END LOOP;
    END $$;
    SELECT governance.ensure_audit_partitions(3);

    CREATE FUNCTION governance.log_event(
        p_action text, p_table text, p_record uuid, p_purpose text DEFAULT NULL,
        p_standard text DEFAULT NULL, p_columns text[] DEFAULT NULL
    ) RETURNS void
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        INSERT INTO governance.audit_event (action, table_name, record_id, actor, actor_party,
            db_role, reason, purpose, standard_code, columns)
        VALUES (p_action, p_table, p_record, governance.current_actor(),
                governance.actor_party(), session_user::text,
                nullif(current_setting('upp.change_reason', true), ''),
                p_purpose, p_standard, p_columns)
    $$;
    GRANT EXECUTE ON FUNCTION governance.log_event(text, text, uuid, text, text, text[])
        TO upp_app, upp_auth;

    -- Row trigger: which columns changed, never their values.
    CREATE FUNCTION governance.audit_row() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        cols text[];
        rec  jsonb := to_jsonb(coalesce(NEW, OLD));
    BEGIN
        IF TG_OP = 'UPDATE' THEN
            SELECT array_agg(n.key ORDER BY n.key) INTO cols
              FROM jsonb_each(to_jsonb(NEW)) n
              JOIN jsonb_each(to_jsonb(OLD)) o USING (key)
             WHERE n.value IS DISTINCT FROM o.value;
            IF cols IS NULL THEN
                RETURN NEW;
            END IF;
        END IF;
        INSERT INTO governance.audit_event (action, table_name, record_id, actor, actor_party,
            db_role, reason, columns)
        VALUES (lower(TG_OP), TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME,
                (rec ->> 'id')::uuid, governance.current_actor(), governance.actor_party(),
                session_user::text, nullif(current_setting('upp.change_reason', true), ''),
                cols);
        RETURN coalesce(NEW, OLD);
    END $$;

    -- 5. Documents filed under shortcodes (F01.12) -------------------------------------------

    CREATE TYPE governance.record_status AS ENUM ('active', 'inactive', 'erased');

    CREATE TABLE governance.document (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        entity_id          uuid NOT NULL REFERENCES entity.entity (id),
        shortcode          text NOT NULL,
        title              text NOT NULL CHECK (btrim(title) <> ''),
        media_type         text NOT NULL CHECK (media_type ~ '^[a-z]+/[a-z0-9.+-]+$'),
        byte_size          bigint NOT NULL CHECK (byte_size >= 0),
        sha256             bytea NOT NULL CHECK (length(sha256) = 32),
        storage_key        text NOT NULL UNIQUE,
        retention_class    text NOT NULL REFERENCES governance.retention_class (code),
        retention_starts   date,
        status             governance.record_status NOT NULL DEFAULT 'active',
        filed_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        filed_by           text DEFAULT governance.current_actor(),
        CONSTRAINT document_filed_under_shortcode CHECK (storage_key LIKE shortcode || '/%')
    );
    COMMENT ON TABLE governance.document IS
        'Every file the platform holds, filed under the shortcode its entity carried when it '
        'was filed. The bytes live in object storage at storage_key; the row is the record.';

    -- The shortcode is the entity's live one at filing, and never changes after.
    CREATE FUNCTION governance.document_shortcode() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        live text;
    BEGIN
        SELECT shortcode INTO live FROM entity.shortcode_assignment
         WHERE entity_id = NEW.entity_id AND retired_at IS NULL;
        IF TG_OP = 'INSERT' THEN
            IF live IS NULL THEN
                RAISE EXCEPTION 'entity % has no live shortcode to file under', NEW.entity_id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.shortcode IS DISTINCT FROM live THEN
                RAISE EXCEPTION 'document must be filed under the entity''s live shortcode %',
                    live USING ERRCODE = 'check_violation';
            END IF;
        ELSIF (NEW.entity_id, NEW.shortcode, NEW.storage_key, NEW.sha256, NEW.filed_at)
              IS DISTINCT FROM (OLD.entity_id, OLD.shortcode, OLD.storage_key, OLD.sha256,
                                OLD.filed_at) THEN
            RAISE EXCEPTION 'a filed document''s entity, shortcode, location and content are fixed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER document_shortcode
        BEFORE INSERT OR UPDATE ON governance.document
        FOR EACH ROW EXECUTE FUNCTION governance.document_shortcode();
    CREATE TRIGGER document_refuse_delete
        BEFORE DELETE ON governance.document
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete(
            'Records are made inactive, never destroyed (D17 §14).');

    CREATE TABLE governance.document_link (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        document_id  uuid NOT NULL REFERENCES governance.document (id),
        table_name   text NOT NULL CHECK (table_name ~ '^[a-z_]+\.[a-z_]+$'),
        record_id    uuid NOT NULL,
        linked_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (document_id, table_name, record_id)
    );
    CREATE INDEX document_link_record ON governance.document_link (table_name, record_id);

    -- 6. Legal holds (F13.04) ---------------------------------------------------------------

    CREATE TABLE governance.legal_hold (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        matter          text NOT NULL CHECK (btrim(matter) <> ''),
        basis           text NOT NULL CHECK (basis IN (
                            'litigation', 'anticipated_litigation', 'subpoena',
                            'regulatory_inquiry', 'insurance_claim', 'other_preservation')),
        opened_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        opened_by       text NOT NULL,
        released_at     timestamptz,
        released_by     text,
        release_reason  text,
        CHECK ((released_at IS NULL) = (released_by IS NULL)),
        CHECK (released_at IS NULL OR coalesce(btrim(release_reason), '') <> '')
    );
    CREATE TRIGGER legal_hold_refuse_delete
        BEFORE DELETE ON governance.legal_hold
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Release the hold instead.');

    CREATE TABLE governance.legal_hold_scope (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        hold_id   uuid NOT NULL REFERENCES governance.legal_hold (id),
        kind      text NOT NULL CHECK (kind IN ('entity', 'party', 'document', 'record')),
        target    uuid NOT NULL,
        UNIQUE (hold_id, kind, target)
    );
    CREATE INDEX legal_hold_scope_target ON governance.legal_hold_scope (kind, target);
    CREATE TRIGGER legal_hold_scope_refuse_delete
        BEFORE DELETE ON governance.legal_hold_scope
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Release the hold instead.');

    CREATE FUNCTION governance.party_under_hold(p_party uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (
            SELECT 1 FROM governance.legal_hold h
              JOIN governance.legal_hold_scope sc ON sc.hold_id = h.id
             WHERE h.released_at IS NULL
               AND ((sc.kind = 'party' AND sc.target = p_party)
                 OR (sc.kind = 'entity' AND EXISTS (
                        SELECT 1 FROM identity.party_role r
                         WHERE r.party_id = p_party AND r.entity_id = sc.target))))
    $$;

    CREATE FUNCTION governance.document_under_hold(p_document uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (
            SELECT 1 FROM governance.legal_hold h
              JOIN governance.legal_hold_scope sc ON sc.hold_id = h.id
              JOIN governance.document d ON d.id = p_document
             WHERE h.released_at IS NULL
               AND ((sc.kind = 'document' AND sc.target = d.id)
                 OR (sc.kind = 'entity' AND sc.target = d.entity_id)
                 OR (sc.kind = 'record' AND EXISTS (
                        SELECT 1 FROM governance.document_link l
                         WHERE l.document_id = d.id AND l.record_id = sc.target))))
            OR EXISTS (
                SELECT 1 FROM governance.document_link l
                 WHERE l.document_id = p_document AND l.table_name = 'identity.party'
                   AND governance.party_under_hold(l.record_id))
    $$;

    -- Erasure (by law, or of inappropriate-category information) never overrides a hold
    -- (D17 §14; D24 §08).
    CREATE FUNCTION governance.document_hold_guard() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.status = 'erased' AND OLD.status <> 'erased'
           AND governance.document_under_hold(NEW.id) THEN
            RAISE EXCEPTION 'document % is under a legal hold and cannot be erased', NEW.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status = 'erased' AND NEW.status <> 'erased' THEN
            RAISE EXCEPTION 'an erased document cannot be restored'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER document_hold_guard
        BEFORE UPDATE OF status ON governance.document
        FOR EACH ROW EXECUTE FUNCTION governance.document_hold_guard();

    CREATE FUNCTION identity.dossier_hold_guard() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF governance.party_under_hold(OLD.party_id) THEN
            RAISE EXCEPTION 'dossier entries of party % are under a legal hold', OLD.party_id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN OLD;
    END $$;
    CREATE TRIGGER dossier_entry_hold_guard
        BEFORE DELETE ON identity.dossier_entry
        FOR EACH ROW EXECUTE FUNCTION identity.dossier_hold_guard();

    -- 7. Records-status log (D17 §14) -------------------------------------------------------

    CREATE TABLE governance.record_status_change (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        table_name    text NOT NULL,
        record_id     uuid NOT NULL,
        from_status   governance.record_status NOT NULL,
        to_status     governance.record_status NOT NULL,
        reason        text NOT NULL CHECK (btrim(reason) <> ''),
        approved_by   text NOT NULL CHECK (btrim(approved_by) <> ''),
        approval_ref  text,
        changed_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        changed_by    text DEFAULT governance.current_actor(),
        CHECK (from_status <> to_status)
    );
    CREATE TRIGGER record_status_change_append_only
        BEFORE UPDATE OR DELETE ON governance.record_status_change
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- A document's status changes only alongside its log entry, in the same transaction.
    CREATE FUNCTION governance.document_status_logged() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM governance.record_status_change c
                        WHERE c.table_name = 'governance.document' AND c.record_id = NEW.id
                          AND c.from_status = OLD.status AND c.to_status = NEW.status
                          AND c.changed_at >= now()) THEN
            RAISE EXCEPTION 'record the status change in governance.record_status_change, '
                'with its approval, before changing the document'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE CONSTRAINT TRIGGER document_status_logged
        AFTER UPDATE OF status ON governance.document
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
        EXECUTE FUNCTION governance.document_status_logged();

    -- 8. Audit triggers on the tables that hold people and places ---------------------------

    CREATE TRIGGER party_audit AFTER INSERT OR UPDATE ON identity.party
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER party_role_audit AFTER INSERT OR UPDATE ON identity.party_role
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER contact_point_audit AFTER INSERT OR UPDATE ON identity.contact_point
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER consent_audit AFTER INSERT ON identity.consent
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER dossier_entry_audit AFTER INSERT OR UPDATE OR DELETE ON identity.dossier_entry
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER user_account_audit AFTER INSERT OR UPDATE ON identity.user_account
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER authenticator_audit AFTER INSERT OR UPDATE ON identity.authenticator
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER occupancy_claim_audit AFTER INSERT OR UPDATE ON inventory.occupancy_claim
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER home_audit AFTER INSERT OR UPDATE ON inventory.home
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER document_audit AFTER INSERT OR UPDATE ON governance.document
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER legal_hold_audit AFTER INSERT OR UPDATE ON governance.legal_hold
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- A dossier read through the doors is logged with its purpose.
    CREATE FUNCTION identity.read_dossier(p_party uuid, p_purpose text)
    RETURNS SETOF identity.dossier_entry LANGUAGE plpgsql VOLATILE AS $$
    BEGIN
        IF coalesce(btrim(p_purpose), '') = '' THEN
            RAISE EXCEPTION 'a dossier is read for a stated purpose'
                USING ERRCODE = 'check_violation';
        END IF;
        PERFORM governance.log_event('view', 'identity.dossier_entry', p_party, p_purpose);
        RETURN QUERY SELECT * FROM identity.dossier_entry
                      WHERE party_id = p_party AND inactivated_at IS NULL;
    END $$;

    -- 9. Grants and row-level security --------------------------------------------------------

    GRANT SELECT ON governance.standard, governance.retention_class,
        governance.jurisdiction_rule TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON governance.document, governance.document_link TO upp_app;
    GRANT SELECT, INSERT ON governance.record_status_change TO upp_app;
    -- Legal holds are opened and released by counsel's instruction through the system role;
    -- the doors cannot see that a hold exists.

    ALTER TABLE governance.document ENABLE ROW LEVEL SECURITY;
    CREATE POLICY document_team ON governance.document TO upp_app
        USING (entity_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (entity_id = ANY ((SELECT governance.team_entities())::uuid[]));

    ALTER TABLE governance.document_link ENABLE ROW LEVEL SECURITY;
    CREATE POLICY document_link_team ON governance.document_link TO upp_app
        USING (EXISTS (SELECT 1 FROM governance.document d WHERE d.id = document_id))
        WITH CHECK (EXISTS (SELECT 1 FROM governance.document d WHERE d.id = document_id));

    ALTER TABLE governance.record_status_change ENABLE ROW LEVEL SECURITY;
    CREATE POLICY record_status_change_team ON governance.record_status_change TO upp_app
        USING (table_name <> 'governance.document'
               OR EXISTS (SELECT 1 FROM governance.document d WHERE d.id = record_id))
        WITH CHECK (table_name <> 'governance.document'
               OR EXISTS (SELECT 1 FROM governance.document d WHERE d.id = record_id));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
