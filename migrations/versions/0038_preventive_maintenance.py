"""Preventive maintenance (decision 0042).

The canon asks for maintenance that is "not only reactive": seasonal system checks and
inspections that prevent failures before they reach the resident (D02 v157 §15), kept as a
12-month calendar by system and frequency in each property's supplement, with each system's
maintenance schedule "per manufacturer recommendation" (D17 v94 S-04, S-09). This migration
makes that calendar data.

- inventory.equipment gains what D17 S-04 asks each system entry to carry and what a
  replacement forecast needs: shut-off location, preferred vendor, expected life,
  replacement cost and the unit of its meter, if it has one. New kinds cover community
  plant (boilers, generators, wells, lift stations, water treatment, irrigation, fire and
  life safety, roofs).
- inventory.equipment_life: planning life by kind, from InterNACHI's published chart.
- inventory.meter_reading: run hours, cycles or gallons, append-only, never decreasing.
- service.pm_template and service.pm_step: what to do and how often, by time, by meter or
  by season, for a kind of equipment and optionally one manufacturer, with its source.
- service.pm_plan: a template applied at a property to one piece or to every piece of a
  kind, with who does the work.
- service.pm_occurrence: one generated piece of preventive work. Each is a service request
  (category preventive_maintenance, channel scheduled), so it reaches the Service queue and
  the field phone like any other request.
- service.pm_check: the checklist, one mark per step, append-only.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-08
"""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- New kinds of equipment. Nothing in this migration uses them (a new enum value cannot
    -- be used in the transaction that adds it), so templates name kinds as text.
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'boiler';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'generator';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'well_pump';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'lift_station';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'water_treatment';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'irrigation';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'fire_safety';
    ALTER TYPE inventory.equipment_kind ADD VALUE IF NOT EXISTS 'roof';

    ALTER TABLE inventory.equipment
        ADD COLUMN shut_off_location   text CHECK (shut_off_location IS NULL
                                                   OR btrim(shut_off_location) <> ''),
        ADD COLUMN preferred_vendor_id uuid REFERENCES service.vendor (id),
        ADD COLUMN expected_life_years numeric(4, 1) CHECK (expected_life_years IS NULL
                                       OR expected_life_years BETWEEN 0.5 AND 100),
        ADD COLUMN replacement_cost    numeric(12, 2) CHECK (replacement_cost IS NULL
                                                             OR replacement_cost >= 0),
        ADD COLUMN meter_unit          text CHECK (meter_unit IS NULL OR meter_unit IN (
                                           'hours', 'cycles', 'gallons', 'miles', 'starts'));
    COMMENT ON COLUMN inventory.equipment.expected_life_years IS
        'This piece''s own expected life. When empty, the kind''s planning life in '
        'inventory.equipment_life is used.';

    -- Planning life by kind. Source: InterNACHI, Standard Estimated Life Expectancy Chart
    -- for Homes, nachi.org/life-expectancy.html, read 2026-12-08 (the page carries no
    -- revision date). Planning life is the midpoint of the published range (decision 0042).
    CREATE TABLE inventory.equipment_life (
        kind            text PRIMARY KEY CHECK (kind ~ '^[a-z][a-z_]*$'),
        low_years       numeric(4, 1) NOT NULL,
        high_years      numeric(4, 1) NOT NULL,
        planning_years  numeric(4, 1) GENERATED ALWAYS AS ((low_years + high_years) / 2) STORED,
        source_entry    text NOT NULL,
        source          text NOT NULL,
        read_on         date NOT NULL,
        CHECK (high_years >= low_years AND low_years > 0)
    );
    INSERT INTO inventory.equipment_life (kind, low_years, high_years, source_entry, source,
                                          read_on)
    SELECT k, lo, hi, entry, 'InterNACHI Standard Estimated Life Expectancy Chart for Homes, '
           'nachi.org/life-expectancy.html', DATE '2026-12-08'
      FROM (VALUES
        ('furnace', 15, 25, 'Furnace'),
        ('heat_pump', 10, 15, 'Heat pump'),
        ('air_conditioner', 7, 15, 'Central air conditioner'),
        ('water_heater', 6, 12, 'Water Heater (conventional)'),
        ('washer', 5, 15, 'Washing Machine'),
        ('dryer', 13, 13, 'Dryer (clothes)'),
        ('refrigerator', 9, 13, 'Refrigerator'),
        ('range', 13, 15, 'Electric Range'),
        ('dishwasher', 9, 9, 'Dishwasher'),
        ('pool_equipment', 10, 10, 'Filter and Pump'),
        ('boiler', 40, 40, 'Boiler'),
        ('generator', 12, 12, 'Residential Propane Backup Generators'),
        ('well_pump', 15, 15, 'Well Pump'),
        ('roof', 20, 30, 'Asphalt Shingles (3-tab) to Asphalt (architectural)')
      ) AS v(k, lo, hi, entry);
    GRANT SELECT ON inventory.equipment_life TO upp_app;

    -- Meter readings ----------------------------------------------------------------------

    CREATE TABLE inventory.meter_reading (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        equipment_id  uuid NOT NULL REFERENCES inventory.equipment (id),
        reading       numeric(14, 1) NOT NULL CHECK (reading >= 0),
        read_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party      uuid REFERENCES identity.party (id),
        recorded_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX meter_reading_latest ON inventory.meter_reading (equipment_id, read_at DESC);
    CREATE FUNCTION inventory.meter_never_back() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        unit text;
    BEGIN
        SELECT meter_unit INTO unit FROM inventory.equipment WHERE id = NEW.equipment_id;
        IF unit IS NULL THEN
            RAISE EXCEPTION 'this equipment has no meter' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM inventory.meter_reading r
                    WHERE r.equipment_id = NEW.equipment_id AND r.read_at <= NEW.read_at
                      AND r.reading > NEW.reading) THEN
            RAISE EXCEPTION 'a meter reading is never lower than an earlier one'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER meter_reading_never_back BEFORE INSERT ON inventory.meter_reading
        FOR EACH ROW EXECUTE FUNCTION inventory.meter_never_back();
    CREATE TRIGGER meter_reading_append_only BEFORE UPDATE OR DELETE ON inventory.meter_reading
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    GRANT SELECT, INSERT ON inventory.meter_reading TO upp_app;
    ALTER TABLE inventory.meter_reading ENABLE ROW LEVEL SECURITY;
    CREATE POLICY meter_reading_team ON inventory.meter_reading TO upp_app
        USING (EXISTS (SELECT 1 FROM inventory.equipment e WHERE e.id = equipment_id))
        WITH CHECK (EXISTS (SELECT 1 FROM inventory.equipment e WHERE e.id = equipment_id));

    -- Preventive work arrives as a service request of its own category and channel. It has
    -- no response clock: its clock is the due date.
    INSERT INTO service.issue_category (code, name, standard_code)
        VALUES ('preventive_maintenance', 'Preventive maintenance', NULL);
    ALTER TYPE service.channel ADD VALUE IF NOT EXISTS 'scheduled';

    -- Templates ---------------------------------------------------------------------------

    CREATE TABLE service.pm_template (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid REFERENCES entity.entity (id),
        name         text NOT NULL CHECK (btrim(name) <> ''),
        kind         text NOT NULL CHECK (kind ~ '^[a-z][a-z_]*$'),
        make         text CHECK (make IS NULL OR btrim(make) <> ''),
        trigger      text NOT NULL CHECK (trigger IN ('time', 'meter', 'season')),
        every        interval,
        every_meter  numeric(14, 1) CHECK (every_meter IS NULL OR every_meter > 0),
        season       text CHECK (season IS NULL OR season IN ('spring', 'summer', 'fall',
                                                                'winter')),
        lead_days    integer NOT NULL DEFAULT 7 CHECK (lead_days BETWEEN 0 AND 60),
        est_minutes  integer CHECK (est_minutes IS NULL OR est_minutes BETWEEN 1 AND 2880),
        source       text NOT NULL CHECK (length(btrim(source)) >= 5),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor(),
        retired_at   timestamptz,
        retired_why  text,
        CHECK ((retired_at IS NULL) = (retired_why IS NULL)),
        CHECK ((trigger = 'time') = (every IS NOT NULL)),
        CHECK ((trigger = 'meter') = (every_meter IS NOT NULL)),
        CHECK ((trigger = 'season') = (season IS NOT NULL)),
        CHECK (every IS NULL OR every >= interval '1 day')
    );
    COMMENT ON TABLE service.pm_template IS
        'What to do and how often. A template with no property is the platform library; a '
        'property''s own templates carry its id. Make, when set, limits it to one '
        'manufacturer. Source names where the schedule comes from (a manufacturer manual, '
        'the canon, a code).';
    CREATE TABLE service.pm_step (
        template_id    uuid NOT NULL REFERENCES service.pm_template (id),
        position       integer NOT NULL CHECK (position BETWEEN 1 AND 100),
        instruction    text NOT NULL CHECK (btrim(instruction) <> ''),
        needs_photo    boolean NOT NULL DEFAULT false,
        needs_reading  text CHECK (needs_reading IS NULL OR btrim(needs_reading) <> ''),
        PRIMARY KEY (template_id, position)
    );
    COMMENT ON COLUMN service.pm_step.needs_reading IS
        'When set, the step asks for a figure in this unit (for example "°F supply air").';
    CREATE TRIGGER pm_template_refuse_delete BEFORE DELETE ON service.pm_template
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the template instead.');
    CREATE TRIGGER pm_step_refuse_delete BEFORE DELETE ON service.pm_step
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete(
            'A template keeps its steps; retire it and write a new one.');
    CREATE TRIGGER pm_template_audit AFTER INSERT OR UPDATE ON service.pm_template
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The platform library: schedules the canon itself names (D17 v94 S-09, Seasonal
    -- Operations; D02 v157 §15). Manufacturer schedules are added per property with their
    -- manual as the source.
    WITH t (name, kind, season, minutes, src, steps) AS (VALUES
      ('Heating Pre-Season Service', 'furnace', 'fall', 60,
       'D17 v94 S-09, Fall: heating system pre-season service; D02 v157 §15',
       ARRAY['Replace or clean the filter', 'Inspect the burners and flame',
             'Test the ignition and the safety controls', 'Check the flue and venting',
             'Run a full heating cycle and record the supply air temperature']),
      ('Heating Pre-Season Service', 'heat_pump', 'fall', 60,
       'D17 v94 S-09, Fall: heating system pre-season service; D02 v157 §15',
       ARRAY['Replace or clean the filter', 'Clear the outdoor unit of leaves and debris',
             'Test the reversing valve and the defrost cycle',
             'Run a full heating cycle and record the supply air temperature']),
      ('Heating Pre-Season Service', 'boiler', 'fall', 90,
       'D17 v94 S-09, Fall: heating system pre-season service; D02 v157 §15',
       ARRAY['Inspect the burner and the combustion chamber',
             'Test the low-water cutoff and the relief valve',
             'Check the pressure and the expansion tank', 'Check the flue and venting',
             'Run a full cycle and record the operating pressure']),
      ('Cooling Transition', 'air_conditioner', 'spring', 60,
       'D17 v94 S-09, Spring: HVAC transition from heating to cooling; D02 v157 §15',
       ARRAY['Replace or clean the filter', 'Clean the condenser coil',
             'Clear the condensate drain', 'Check the refrigerant lines and insulation',
             'Run a full cooling cycle and record the supply air temperature']),
      ('Cooling Transition', 'heat_pump', 'spring', 60,
       'D17 v94 S-09, Spring: HVAC transition from heating to cooling; D02 v157 §15',
       ARRAY['Replace or clean the filter', 'Clean the outdoor coil',
             'Clear the condensate drain',
             'Run a full cooling cycle and record the supply air temperature']),
      ('Emergency Generator Test', 'generator', 'winter', 45,
       'D17 v94 S-09, Winter: emergency generator testing; D13 emergency preparedness',
       ARRAY['Check the fuel level and the battery', 'Run under load',
             'Confirm the transfer switch takes the load',
             'Record the run hours']),
      ('Irrigation Activation', 'irrigation', 'spring', 90,
       'D17 v94 S-09, Spring: irrigation system activation',
       ARRAY['Open the supply slowly and check the backflow device',
             'Run each zone and look for broken heads and leaks',
             'Set the controller for the season']),
      ('Irrigation Winterization', 'irrigation', 'fall', 90,
       'D17 v94 S-09, Fall: winterization preparation',
       ARRAY['Shut off the supply', 'Drain or blow out each zone',
             'Protect the backflow device', 'Set the controller off for the season']),
      ('Pool Season Opening', 'pool_equipment', 'summer', 120,
       'D17 v94 S-09, Summer: pool or outdoor amenity operations',
       ARRAY['Inspect the pump and the filter', 'Check the drain covers and the safety gear',
             'Balance and record the water chemistry', 'Confirm the posted rules and hours'])
    ), ins AS (
      INSERT INTO service.pm_template (name, kind, trigger, season, lead_days, est_minutes,
                                       source)
      SELECT name, kind, 'season', season, 14, minutes, src FROM t
      RETURNING id, kind, season, name
    )
    INSERT INTO service.pm_step (template_id, position, instruction, needs_photo,
                                 needs_reading)
    SELECT ins.id, s.n, s.step,
           s.n = array_length(t.steps, 1),
           CASE WHEN s.step LIKE '%record the supply air%' THEN '°F supply air'
                WHEN s.step LIKE '%record the operating pressure%' THEN 'psi'
                WHEN s.step LIKE '%Record the run hours%' THEN 'hours'
                WHEN s.step LIKE '%record the water chemistry%' THEN 'ppm free chlorine'
                ELSE NULL END
      FROM ins JOIN t ON t.kind = ins.kind AND t.season = ins.season AND t.name = ins.name
      CROSS JOIN LATERAL unnest(t.steps) WITH ORDINALITY AS s(step, n);

    -- Plans -------------------------------------------------------------------------------

    CREATE TABLE service.pm_plan (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id    uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        template_id    uuid NOT NULL REFERENCES service.pm_template (id),
        equipment_id   uuid REFERENCES inventory.equipment (id),
        kind           text CHECK (kind IS NULL OR kind ~ '^[a-z][a-z_]*$'),
        assignee       uuid REFERENCES identity.party (id),
        assignee_kind  text CHECK (assignee_kind IS NULL
                                   OR assignee_kind IN ('team_member', 'vendor')),
        starts_on      date NOT NULL,
        created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by     text DEFAULT governance.current_actor(),
        retired_at     timestamptz,
        retired_why    text,
        CHECK (num_nonnulls(equipment_id, kind) = 1),
        CHECK ((assignee IS NULL) = (assignee_kind IS NULL)),
        CHECK ((retired_at IS NULL) = (retired_why IS NULL))
    );
    COMMENT ON TABLE service.pm_plan IS
        'A template applied at a property: to one piece of equipment, or to every piece of '
        'a kind there (the class plan). Retired, never deleted.';
    CREATE UNIQUE INDEX pm_plan_once ON service.pm_plan (template_id, property_id,
        coalesce(equipment_id::text, kind)) WHERE retired_at IS NULL;

    CREATE FUNCTION service.pm_plan_fits() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        t service.pm_template;
        e inventory.equipment;
    BEGIN
        IF TG_OP = 'UPDATE' AND OLD.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'a retired plan stays as it was' USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT * INTO t FROM service.pm_template WHERE id = NEW.template_id;
        IF t.property_id IS NOT NULL AND t.property_id <> NEW.property_id THEN
            RAISE EXCEPTION 'a plan uses the library or its own property''s templates'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.equipment_id IS NOT NULL THEN
            SELECT * INTO e FROM inventory.equipment WHERE id = NEW.equipment_id;
            IF e.property_id <> NEW.property_id THEN
                RAISE EXCEPTION 'a plan covers equipment of its own property'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF e.kind::text <> t.kind THEN
                RAISE EXCEPTION 'the template is for another kind of equipment'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF t.make IS NOT NULL AND lower(coalesce(e.make, '')) <> lower(t.make) THEN
                RAISE EXCEPTION 'the template is for another manufacturer'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.kind <> t.kind THEN
            RAISE EXCEPTION 'the template is for another kind of equipment'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER pm_plan_fits BEFORE INSERT OR UPDATE ON service.pm_plan
        FOR EACH ROW EXECUTE FUNCTION service.pm_plan_fits();
    CREATE TRIGGER pm_plan_refuse_delete BEFORE DELETE ON service.pm_plan
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the plan instead.');
    CREATE TRIGGER pm_plan_audit AFTER INSERT OR UPDATE ON service.pm_plan
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Occurrences: each generated piece of preventive work is a service request ------------

    CREATE TABLE service.pm_occurrence (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        plan_id        uuid NOT NULL REFERENCES service.pm_plan (id),
        equipment_id   uuid NOT NULL REFERENCES inventory.equipment (id),
        due_on         date NOT NULL,
        due_meter      numeric(14, 1),
        issue_id       uuid NOT NULL UNIQUE REFERENCES service.service_issue (id),
        work_order_id  uuid REFERENCES service.work_order (id),
        generated_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        completed_at   timestamptz,
        completed_by   uuid REFERENCES identity.party (id),
        minutes        integer CHECK (minutes IS NULL OR minutes BETWEEN 1 AND 2880),
        skipped_at     timestamptz,
        skipped_why    text,
        CHECK (num_nulls(completed_at, skipped_at) >= 1),
        CHECK ((skipped_at IS NULL) = (skipped_why IS NULL)),
        UNIQUE (plan_id, equipment_id, due_on)
    );
    CREATE INDEX pm_occurrence_open ON service.pm_occurrence (equipment_id, due_on)
        WHERE completed_at IS NULL AND skipped_at IS NULL;
    -- One open occurrence per plan and piece: work does not stack up behind itself.
    CREATE UNIQUE INDEX pm_occurrence_one_open ON service.pm_occurrence (plan_id, equipment_id)
        WHERE completed_at IS NULL AND skipped_at IS NULL;
    CREATE FUNCTION service.pm_occurrence_fixed() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.plan_id, NEW.equipment_id, NEW.due_on, NEW.due_meter, NEW.issue_id,
            NEW.generated_at) IS DISTINCT FROM
           (OLD.plan_id, OLD.equipment_id, OLD.due_on, OLD.due_meter, OLD.issue_id,
            OLD.generated_at) THEN
            RAISE EXCEPTION 'what was due, and when, is the record'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.completed_at IS NOT NULL OR OLD.skipped_at IS NOT NULL THEN
            RAISE EXCEPTION 'finished preventive work stays as it was'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER pm_occurrence_fixed BEFORE UPDATE ON service.pm_occurrence
        FOR EACH ROW EXECUTE FUNCTION service.pm_occurrence_fixed();
    CREATE TRIGGER pm_occurrence_refuse_delete BEFORE DELETE ON service.pm_occurrence
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Skip it with a reason instead.');
    CREATE TRIGGER pm_occurrence_audit AFTER INSERT OR UPDATE ON service.pm_occurrence
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE service.pm_check (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        occurrence_id  uuid NOT NULL REFERENCES service.pm_occurrence (id),
        position       integer NOT NULL,
        result         text NOT NULL CHECK (result IN ('ok', 'attention', 'failed',
                                                       'not_applicable')),
        note           text,
        reading        numeric(14, 2),
        photo_id       uuid REFERENCES service.issue_photo (id),
        at             timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party       uuid REFERENCES identity.party (id),
        recorded_by    text DEFAULT governance.current_actor(),
        UNIQUE (occurrence_id, position),
        CONSTRAINT pm_check_says_why CHECK (
            result IN ('ok', 'not_applicable') OR length(btrim(coalesce(note, ''))) >= 3)
    );
    CREATE TRIGGER pm_check_append_only BEFORE UPDATE OR DELETE ON service.pm_check
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    -- A corrective request found on preventive work points back to it.
    ALTER TABLE service.service_issue ADD COLUMN found_on_pm uuid
        REFERENCES service.pm_occurrence (id);

    -- Access ------------------------------------------------------------------------------

    GRANT SELECT, INSERT, UPDATE ON service.pm_template, service.pm_plan,
        service.pm_occurrence TO upp_app;
    GRANT SELECT, INSERT ON service.pm_step, service.pm_check TO upp_app;
    ALTER TABLE service.pm_template ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service.pm_step ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service.pm_plan ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service.pm_occurrence ENABLE ROW LEVEL SECURITY;
    ALTER TABLE service.pm_check ENABLE ROW LEVEL SECURITY;
    CREATE POLICY pm_template_read ON service.pm_template FOR SELECT TO upp_app
        USING (property_id IS NULL
               OR property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY pm_template_write ON service.pm_template FOR INSERT TO upp_app
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY pm_template_update ON service.pm_template FOR UPDATE TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY pm_step_read ON service.pm_step FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM service.pm_template t WHERE t.id = template_id));
    CREATE POLICY pm_step_write ON service.pm_step FOR INSERT TO upp_app
        WITH CHECK (EXISTS (SELECT 1 FROM service.pm_template t WHERE t.id = template_id
                     AND t.property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY pm_plan_team ON service.pm_plan TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY pm_occurrence_team ON service.pm_occurrence TO upp_app
        USING (EXISTS (SELECT 1 FROM service.pm_plan p WHERE p.id = plan_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.pm_plan p WHERE p.id = plan_id));
    CREATE POLICY pm_check_team ON service.pm_check TO upp_app
        USING (EXISTS (SELECT 1 FROM service.pm_occurrence o WHERE o.id = occurrence_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.pm_occurrence o WHERE o.id = occurrence_id));
    """
    )
    # Preventive Maintenance is now live at /team/maintenance in the feature catalog.
    from upp.access.store import sync_catalog

    sync_catalog(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
