"""Service domain (enabler E05): one record for every need, with the canon's clocks.

- service.service_issue: any request, complaint, incident or rights request from any
  channel, with the resident's own words, and its response and resolution clocks computed
  from the D02 v157 §06 standard in force when it was reported (F06.01, F06.02, F01.08).
- service.issue_event: the issue's timeline, append-only.
- service.work_order: the physical work, with the resident-facing description and a vendor's
  access bounded to the work order (F06.04; D24 v15 §09).
- service.recovery_case: the five-step Recovery Sequence (D02 v157 §06), complete only when
  the person confirms the resolution landed, reviewed at the next Daily Lineup (F06.03).
- service.gesture and service.daily_log_entry: the Authority Principle as data. A gesture
  over the role's guideline is never refused; it must carry its judgment, which is written
  to the daily log in the same act (D02 v157 §06).
- service.inspection: move-in punch list (48 hours prior, 100% before keys), move-in,
  move-out and turns (F06.07). Keys are refused until the punch list is complete.
- service.incident: incidents with their report clocks (D02 v157 §18, §22) (F06.12).
- service.daily_lineup: the five-element Daily Lineup with the shift's senior designee
  (D02 v157 §02, §06) (F06.11).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Issues --------------------------------------------------------------------------------

    CREATE TABLE service.issue_category (
        code           text PRIMARY KEY,
        name           text NOT NULL,
        standard_code  text,   -- governance.standard code; NULL where no clock applies
        CHECK (code ~ '^[a-z][a-z_]*$')
    );
    INSERT INTO service.issue_category VALUES
        ('emergency_maintenance', 'Emergency maintenance', 'service.emergency_maintenance'),
        ('routine_maintenance', 'Routine maintenance', 'service.routine_maintenance'),
        ('resident_inquiry', 'Resident inquiry', 'service.resident_inquiry'),
        ('package', 'Package delivery', 'service.package_notification'),
        ('noise_neighbor', 'Noise or neighbor concern', 'service.noise_neighbor'),
        ('online_review', 'Online review', 'service.online_review'),
        ('tour_request', 'Tour request', 'service.tour_request'),
        ('rights_access', 'Request for what is held about me', 'rights.access_summary'),
        ('rights_correction', 'Request to correct what is held', 'rights.correction'),
        ('other', 'Other', NULL);

    CREATE TYPE service.channel AS ENUM (
        'phone', 'in_person', 'text', 'email', 'app', 'portal', 'voicemail', 'letter',
        'review_site', 'staff_observed'
    );
    CREATE TYPE service.issue_status AS ENUM (
        'open', 'responded', 'resolved', 'closed', 'cancelled'
    );

    CREATE TABLE service.service_issue (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        space_id         uuid REFERENCES inventory.space (id),
        party_id         uuid REFERENCES identity.party (id),
        agreement_id     uuid REFERENCES agreement.agreement (id),
        category         text NOT NULL REFERENCES service.issue_category (code),
        channel          service.channel NOT NULL,
        summary          text NOT NULL CHECK (btrim(summary) <> ''),
        their_words      text,
        reported_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        standard_code    text,
        response_due     timestamptz,
        resolution_due   timestamptz,
        resolution_share numeric(4, 3),
        status           service.issue_status NOT NULL DEFAULT 'open',
        responded_at     timestamptz,
        resolved_at      timestamptz,
        assigned_to      uuid REFERENCES identity.party (id),
        recorded_by      text DEFAULT governance.current_actor(),
        CHECK (responded_at IS NULL OR responded_at >= reported_at),
        CHECK (resolved_at IS NULL OR resolved_at >= reported_at)
    );
    CREATE INDEX service_issue_open ON service.service_issue (property_id, status, response_due);
    COMMENT ON TABLE service.service_issue IS
        'Every need, from any channel, recorded the same way. Clocks come from the canon '
        'standard in force when it was reported; their_words keeps the person''s own language.';

    -- The end of the local day of an instant, in the property's time zone.
    CREATE FUNCTION service.end_of_local_day(p_at timestamptz, p_tz text) RETURNS timestamptz
    LANGUAGE sql IMMUTABLE AS $$
        SELECT ((p_at AT TIME ZONE p_tz)::date + 1)::timestamp AT TIME ZONE p_tz
    $$;

    -- A property's time zone, for clocks computed on behalf of a resident who cannot read
    -- the property profile itself.
    CREATE FUNCTION service.property_time_zone(p_property uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT time_zone FROM inventory.property_profile WHERE entity_id = p_property
    $$;

    -- Set the standard and both clocks from the category, once, at reporting.
    CREATE FUNCTION service.set_clocks() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        std governance.standard;
        tz text;
    BEGIN
        SELECT standard_code INTO NEW.standard_code
          FROM service.issue_category WHERE code = NEW.category;
        IF NEW.standard_code IS NULL THEN
            RETURN NEW;
        END IF;
        tz := service.property_time_zone(NEW.property_id);
        std := governance.standard_at(NEW.standard_code, (NEW.reported_at AT TIME ZONE tz)::date);
        NEW.response_due := NEW.reported_at + std.response_target;
        NEW.resolution_share := std.resolution_share;
        NEW.resolution_due := CASE std.resolution_rule
            WHEN 'within' THEN NEW.reported_at + std.resolution_target
            WHEN 'same_day' THEN service.end_of_local_day(NEW.reported_at, tz)
            WHEN 'same_evening' THEN service.end_of_local_day(NEW.reported_at, tz)
            ELSE NULL END;
        RETURN NEW;
    END $$;
    CREATE TRIGGER service_issue_clocks
        BEFORE INSERT ON service.service_issue
        FOR EACH ROW EXECUTE FUNCTION service.set_clocks();

    -- The clocks and the reporting time are the record once set.
    CREATE FUNCTION service.clocks_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.reported_at, NEW.standard_code, NEW.response_due, NEW.resolution_due)
           IS DISTINCT FROM
           (OLD.reported_at, OLD.standard_code, OLD.response_due, OLD.resolution_due) THEN
            RAISE EXCEPTION 'an issue''s reporting time and clocks cannot be changed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER service_issue_clocks_fixed
        BEFORE UPDATE ON service.service_issue
        FOR EACH ROW EXECUTE FUNCTION service.clocks_fixed();
    CREATE TRIGGER service_issue_refuse_delete
        BEFORE DELETE ON service.service_issue
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Cancel it instead.');

    CREATE VIEW service.issue_clock WITH (security_invoker = true) AS
    SELECT i.id, i.property_id, i.category, i.status, i.reported_at, i.response_due,
           i.responded_at, i.resolution_due, i.resolved_at,
           (i.response_due IS NOT NULL
            AND coalesce(i.responded_at, clock_timestamp()) > i.response_due) AS response_late,
           (i.resolution_due IS NOT NULL
            AND coalesce(i.resolved_at, clock_timestamp()) > i.resolution_due) AS resolution_late
      FROM service.service_issue i;

    CREATE TABLE service.issue_event (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id    uuid NOT NULL REFERENCES service.service_issue (id),
        kind        text NOT NULL CHECK (kind IN (
                        'acknowledged', 'responded', 'assigned', 'update', 'resolved',
                        'reopened', 'cancelled')),
        note        text,
        at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party    uuid REFERENCES identity.party (id),
        recorded_by text DEFAULT governance.current_actor()
    );
    CREATE TRIGGER issue_event_append_only
        BEFORE UPDATE OR DELETE ON service.issue_event
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- Work orders ---------------------------------------------------------------------------

    CREATE TABLE service.work_order (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id          uuid NOT NULL REFERENCES service.service_issue (id),
        assignee          uuid NOT NULL REFERENCES identity.party (id),
        assignee_kind     text NOT NULL CHECK (assignee_kind IN ('team_member', 'vendor')),
        scheduled         tstzrange,
        resident_summary  text NOT NULL CHECK (btrim(resident_summary) <> ''),
        internal_notes    text,
        completed_at      timestamptz,
        vendor_access     tstzrange,
        created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by        text DEFAULT governance.current_actor(),
        CONSTRAINT work_order_vendor_access_bounded CHECK (
            assignee_kind <> 'vendor' OR (vendor_access IS NOT NULL
                                          AND NOT upper_inf(vendor_access)))
    );
    COMMENT ON COLUMN service.work_order.resident_summary IS
        'What the resident sees ("your kitchen faucet, a technician Tuesday at 10"), never a '
        'work order number (core data model v05, Domain 6).';
    COMMENT ON COLUMN service.work_order.vendor_access IS
        'A vendor sees the work order only within this window, bounded to the work (D24 §09).';

    -- The Recovery Sequence (D02 v157 §06) ---------------------------------------------------

    CREATE TABLE service.recovery_case (
        id                     uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id               uuid NOT NULL REFERENCES service.service_issue (id),
        opened_at              timestamptz NOT NULL DEFAULT clock_timestamp(),
        -- 1. Acknowledge without defense
        acknowledged_at        timestamptz,
        -- 2. Apologize with specificity
        apologized_at          timestamptz,
        apology_specifics      text,
        -- 3. Act immediately: name the person, give a timeline
        owner_party            uuid REFERENCES identity.party (id),
        committed_by           timestamptz,
        acted_at               timestamptz,
        -- 4. Leave something behind
        gesture_id             uuid,
        -- 5. Follow through and confirm satisfaction
        satisfaction_confirmed_at timestamptz,
        their_confirmation     text,
        lineup_reviewed_on     date,
        CONSTRAINT recovery_apology_specific CHECK (
            apologized_at IS NULL OR length(btrim(coalesce(apology_specifics, ''))) >= 10),
        CONSTRAINT recovery_names_owner_and_timeline CHECK (
            acted_at IS NULL OR (owner_party IS NOT NULL AND committed_by IS NOT NULL)),
        CONSTRAINT recovery_confirmed_in_their_words CHECK (
            satisfaction_confirmed_at IS NULL OR btrim(coalesce(their_confirmation, '')) <> '')
    );

    -- The steps happen in order; the chain is not complete until the person confirms.
    CREATE FUNCTION service.check_recovery_order() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.apologized_at IS NOT NULL AND NEW.acknowledged_at IS NULL)
           OR (NEW.acted_at IS NOT NULL AND NEW.apologized_at IS NULL)
           OR (NEW.gesture_id IS NOT NULL AND NEW.acted_at IS NULL)
           OR (NEW.satisfaction_confirmed_at IS NOT NULL AND NEW.gesture_id IS NULL) THEN
            RAISE EXCEPTION 'the Recovery Sequence runs in order: acknowledge, apologize, act, '
                'leave something behind, confirm satisfaction' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.lineup_reviewed_on IS NOT NULL AND NEW.satisfaction_confirmed_at IS NULL THEN
            RAISE EXCEPTION 'a recovery is reviewed at the Lineup after the person confirms'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER recovery_case_order
        BEFORE INSERT OR UPDATE ON service.recovery_case
        FOR EACH ROW EXECUTE FUNCTION service.check_recovery_order();

    -- Gestures and the daily log (the Authority Principle, D02 v157 §06) ----------------------

    CREATE TABLE service.daily_log_entry (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        shift_date    date NOT NULL,
        kind          text NOT NULL CHECK (kind IN (
                          'visitor', 'decision', 'incident', 'authority_overage',
                          'absence_action', 'senior_designation', 'threatening_interaction',
                          'note')),
        body          text NOT NULL CHECK (length(btrim(body)) >= 5),
        about_party   uuid REFERENCES identity.party (id),
        by_party      uuid REFERENCES identity.party (id),
        recorded_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by   text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE service.daily_log_entry IS
        'The daily log the canon names (D02 §02, §06, §22), held in the platform in place of '
        'Rent Manager''s log book. Append-only; reviewed weekly by the General Manager.';
    CREATE TRIGGER daily_log_entry_append_only
        BEFORE UPDATE OR DELETE ON service.daily_log_entry
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    CREATE TABLE service.gesture (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id     uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        issue_id        uuid REFERENCES service.service_issue (id),
        for_party       uuid REFERENCES identity.party (id),
        by_party        uuid NOT NULL REFERENCES identity.party (id),
        authority_code  text NOT NULL CHECK (authority_code IN (
                            'authority.front_desk', 'authority.maintenance_technician',
                            'authority.general_manager', 'authority.on_call_emergency')),
        description     text NOT NULL CHECK (length(btrim(description)) >= 5),
        amount          numeric(12, 2) NOT NULL CHECK (amount >= 0),
        guideline       numeric(12, 2),
        over_guideline  boolean,
        judgment        text,
        log_entry_id    uuid REFERENCES service.daily_log_entry (id),
        given_at        timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    COMMENT ON TABLE service.gesture IS
        'Leave Something Behind. A gesture above the role''s guideline is never refused (a '
        'guideline is a documentation trigger, not an authorization gate); it must state its '
        'judgment, which is written to the daily log in the same act.';

    CREATE FUNCTION service.document_gesture() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        std governance.standard;
        tz text;
        entry uuid;
    BEGIN
        tz := service.property_time_zone(NEW.property_id);
        std := governance.standard_at(NEW.authority_code, (NEW.given_at AT TIME ZONE tz)::date);
        NEW.guideline := std.amount;
        NEW.over_guideline := NEW.amount > std.amount;
        IF NEW.over_guideline THEN
            IF length(btrim(coalesce(NEW.judgment, ''))) < 10 THEN
                RAISE EXCEPTION 'a gesture above the % guideline of % records the judgment '
                    'behind it (D02 §06)', NEW.authority_code, std.amount
                    USING ERRCODE = 'check_violation';
            END IF;
            INSERT INTO service.daily_log_entry (property_id, shift_date, kind, body,
                about_party, by_party)
            VALUES (NEW.property_id, (NEW.given_at AT TIME ZONE tz)::date, 'authority_overage',
                    format('%s: $%s against a $%s guideline. Judgment: %s', NEW.description,
                           NEW.amount, std.amount, NEW.judgment),
                    NEW.for_party, NEW.by_party)
            RETURNING id INTO entry;
            NEW.log_entry_id := entry;
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER gesture_document
        BEFORE INSERT ON service.gesture
        FOR EACH ROW EXECUTE FUNCTION service.document_gesture();
    CREATE TRIGGER gesture_append_only
        BEFORE UPDATE OR DELETE ON service.gesture
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    ALTER TABLE service.recovery_case ADD CONSTRAINT recovery_case_gesture_fk
        FOREIGN KEY (gesture_id) REFERENCES service.gesture (id);

    -- Inspections (F06.07) -----------------------------------------------------------------------

    CREATE TABLE service.inspection (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id        uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        space_id           uuid NOT NULL REFERENCES inventory.space (id),
        agreement_id       uuid REFERENCES agreement.agreement (id),
        kind               text NOT NULL CHECK (kind IN (
                               'move_in_punch_list', 'move_in', 'pre_move_out', 'move_out',
                               'turn', 'setting_audit')),
        due_by             timestamptz,
        completed_at       timestamptz,
        items_total        integer NOT NULL DEFAULT 0 CHECK (items_total >= 0),
        items_complete     integer NOT NULL DEFAULT 0 CHECK (items_complete >= 0),
        resident_present   boolean,
        report_document    uuid REFERENCES governance.document (id),
        by_party           uuid REFERENCES identity.party (id),
        CHECK (items_complete <= items_total)
    );

    -- D02 §06: move-in punch list inspected 48 hours prior; 100% before keys.
    CREATE FUNCTION service.keys_after_punch_list() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.kind = 'move_in' AND NOT EXISTS (
            SELECT 1 FROM service.inspection i
             WHERE i.agreement_id = NEW.agreement_id AND i.kind = 'move_in_punch_list'
               AND i.completed_at IS NOT NULL AND i.items_total > 0
               AND i.items_complete = i.items_total) THEN
            RAISE EXCEPTION 'keys are handed over only after the move-in punch list is 100%% '
                'complete (D02 §06)' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER move_event_keys_after_punch_list
        BEFORE INSERT ON agreement.move_event
        FOR EACH ROW EXECUTE FUNCTION service.keys_after_punch_list();

    -- Incidents (F06.12) ----------------------------------------------------------------------

    CREATE TABLE service.incident (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        issue_id         uuid REFERENCES service.service_issue (id),
        kind             text NOT NULL CHECK (kind IN (
                             'injury', 'property_damage', 'law_enforcement', 'legal_exposure',
                             'data_breach', 'threatening_interaction', 'major_emergency')),
        summary          text NOT NULL CHECK (btrim(summary) <> ''),
        occurred_at      timestamptz,
        discovered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        standard_code    text NOT NULL,
        report_due       timestamptz NOT NULL,
        reported_at      timestamptz,
        report_document  uuid REFERENCES governance.document (id),
        counsel_notified_at timestamptz,
        recorded_by      text DEFAULT governance.current_actor()
    );
    COMMENT ON COLUMN service.incident.discovered_at IS
        'For a suspected data breach every clock runs from discovery, not confirmation '
        '(D24 v15 §08, pending the statutory provision owed by the Principal with counsel).';

    CREATE FUNCTION service.set_incident_clock() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        std governance.standard;
        tz text;
    BEGIN
        NEW.standard_code := CASE NEW.kind
            WHEN 'data_breach' THEN 'incident.data_breach_report'
            WHEN 'threatening_interaction' THEN 'incident.threatening_interaction_notice'
            WHEN 'major_emergency' THEN 'crisis.post_crisis_check_in'
            ELSE 'incident.written_report' END;
        tz := service.property_time_zone(NEW.property_id);
        std := governance.standard_at(NEW.standard_code, (NEW.discovered_at AT TIME ZONE tz)::date);
        NEW.report_due := NEW.discovered_at + std.response_target;
        RETURN NEW;
    END $$;
    CREATE TRIGGER incident_clock
        BEFORE INSERT ON service.incident
        FOR EACH ROW EXECUTE FUNCTION service.set_incident_clock();
    CREATE TRIGGER incident_refuse_delete
        BEFORE DELETE ON service.incident
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete();

    -- The Daily Lineup (D02 v157 §02) ------------------------------------------------------------

    CREATE TABLE service.daily_lineup (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id         uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        shift_date          date NOT NULL,
        shift               text NOT NULL DEFAULT 'day',
        led_by              uuid NOT NULL REFERENCES identity.party (id),
        single_staffed      boolean NOT NULL DEFAULT false,
        senior_designee     uuid REFERENCES identity.party (id),
        recognition_round   text NOT NULL CHECK (btrim(recognition_round) <> ''),
        standard_of_the_day smallint NOT NULL CHECK (standard_of_the_day BETWEEN 1 AND 7),
        story               text NOT NULL CHECK (btrim(story) <> ''),
        anticipation_check  text NOT NULL CHECK (btrim(anticipation_check) <> ''),
        operational_notes   text NOT NULL DEFAULT '',
        minutes             smallint CHECK (minutes > 0),
        held_at             timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (property_id, shift_date, shift)
    );
    COMMENT ON TABLE service.daily_lineup IS
        'Every shift at every property: Recognition Round, Standard of the Day (S1 to S7 in '
        'rotation), the Story, the Anticipation Check, Operational Notes; ten minutes maximum. '
        'The senior team member on shift is designated here (D02 §06).';

    CREATE TABLE service.seven_standards (
        number  smallint PRIMARY KEY CHECK (number BETWEEN 1 AND 7),
        name    text NOT NULL UNIQUE
    );
    INSERT INTO service.seven_standards VALUES
        (1, 'The Person Comes First'), (2, 'Notice, Recognize, Respect'),
        (3, 'This Place Runs Like a Clock'), (4, 'Intention Over Default'),
        (5, 'Own It Completely'), (6, 'Make It Home'), (7, 'Create a Mutual Impression');

    -- A designation at the Lineup is recorded in the daily log, as D02 §06 requires.
    CREATE FUNCTION service.log_designation() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.senior_designee IS NOT NULL THEN
            INSERT INTO service.daily_log_entry (property_id, shift_date, kind, body,
                about_party, by_party)
            VALUES (NEW.property_id, NEW.shift_date, 'senior_designation',
                    format('Senior team member on shift (%s) designated at the Daily Lineup.',
                           NEW.shift), NEW.senior_designee, NEW.led_by);
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER daily_lineup_designation
        AFTER INSERT ON service.daily_lineup
        FOR EACH ROW EXECUTE FUNCTION service.log_designation();

    -- Audit, grants, row-level security ----------------------------------------------------------

    CREATE TRIGGER service_issue_audit AFTER INSERT OR UPDATE ON service.service_issue
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER work_order_audit AFTER INSERT OR UPDATE ON service.work_order
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER recovery_case_audit AFTER INSERT OR UPDATE ON service.recovery_case
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER incident_audit AFTER INSERT OR UPDATE ON service.incident
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT USAGE ON SCHEMA service TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA service TO upp_app;
    REVOKE INSERT, UPDATE ON service.issue_category, service.seven_standards FROM upp_app;
    """
    )
    for table in (
        "service_issue",
        "daily_log_entry",
        "gesture",
        "inspection",
        "incident",
        "daily_lineup",
    ):
        op.execute(
            f"""
        ALTER TABLE service.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_team ON service.{table} TO upp_app
            USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
            WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
        """
        )
    op.execute(
        """
    -- A resident sees the issues they reported, through the projection the door renders.
    CREATE POLICY service_issue_reporter ON service.service_issue FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));
    CREATE POLICY service_issue_reporter_insert ON service.service_issue FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party())
                    AND channel IN ('app', 'portal')
                    -- a resident's report is stamped when it arrives; it cannot be backdated
                    AND reported_at >= clock_timestamp() - interval '1 minute');

    CREATE FUNCTION service.issue_in_scope(p_issue uuid, p_scope uuid[]) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT EXISTS (SELECT 1 FROM service.service_issue i
                        WHERE i.id = p_issue AND i.property_id = ANY (p_scope))
    $$;
    """
    )
    for table in ("issue_event", "work_order", "recovery_case"):
        op.execute(
            f"""
        ALTER TABLE service.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY {table}_team ON service.{table} TO upp_app
            USING (service.issue_in_scope(issue_id, (SELECT governance.team_entities())::uuid[]))
            WITH CHECK (service.issue_in_scope(issue_id,
                                               (SELECT governance.team_entities())::uuid[]));
        """
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
