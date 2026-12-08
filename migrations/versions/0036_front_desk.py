"""The front desk: packages, guest passes, visits and the shift log (decision 0041).

Four records, one schema (`frontdesk`).

- `frontdesk.package`: every package received for a household, where it is held, when the
  household was told (D02 §06: within 30 minutes of receipt), the 48-hour follow-up for one
  still waiting (register F06.09; D16 Package Management), a request to bring it to the
  door, and how it left: picked up, delivered or returned. A package is never deleted, and
  once it has left nothing about it changes.
- `frontdesk.guest_pass`: a guest, vendor or caregiver registered ahead by the household or
  the team (D16 Visitor Management: pre-register guests), for a run of days and, if set,
  only some weekdays, with a six-digit code the desk checks. A pass is withdrawn, never
  deleted.
- `frontdesk.visit`: each arrival, with or without a pass, and when the household was told
  (D16: real-time visitor announcement).
- `frontdesk.shift_entry`: the desk's log for the next shift (D02 §06 Empowerment
  Architecture: visitor entries, decision events and anything the next shift must know).
  Append-only.

A resident reads their own household's packages, passes and visits, registers and
withdraws their own guest passes, and asks for a package to be brought to the door. The
shift log is the team's alone.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-08
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA frontdesk;
    GRANT USAGE ON SCHEMA frontdesk TO upp_app, upp_ledger_writer;

    -- The households a signed-in resident lives in, for the resident policies below.
    CREATE FUNCTION frontdesk.my_agreements() RETURNS uuid[]
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce(array_agg(h.agreement_id), '{}') FROM agreement.my_homes() h
         WHERE h.status <> 'ended'
    $$;
    REVOKE ALL ON FUNCTION frontdesk.my_agreements() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION frontdesk.my_agreements() TO upp_app;

    -- Packages ------------------------------------------------------------------------------

    CREATE TABLE frontdesk.package (
        id                    uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id           uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id          uuid NOT NULL REFERENCES agreement.agreement (id),
        carrier               text NOT NULL CHECK (carrier IN ('usps', 'ups', 'fedex',
                                  'amazon', 'dhl', 'ontrac', 'other')),
        tracking              text CHECK (tracking IS NULL OR length(tracking) <= 60),
        description           text CHECK (description IS NULL OR length(description) <= 200),
        held_at               text NOT NULL CHECK (btrim(held_at) <> ''
                                  AND length(held_at) <= 80),
        perishable            boolean NOT NULL DEFAULT false,
        received_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        received_by           text DEFAULT governance.current_actor(),
        notified_at           timestamptz,
        followed_up_at        timestamptz,
        delivery_requested_at timestamptz,
        outcome               text CHECK (outcome IN ('picked_up', 'delivered', 'returned')),
        handed_to             text CHECK (handed_to IS NULL OR length(handed_to) <= 120),
        closed_at             timestamptz,
        closed_by             text,
        CHECK ((outcome IS NULL) = (closed_at IS NULL)),
        CHECK (notified_at IS NULL OR notified_at >= received_at),
        CHECK (followed_up_at IS NULL OR followed_up_at >= received_at)
    );
    CREATE INDEX package_waiting ON frontdesk.package (property_id, received_at)
        WHERE outcome IS NULL;
    CREATE INDEX package_household ON frontdesk.package (agreement_id, received_at DESC);

    CREATE FUNCTION frontdesk.package_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'A package record is never deleted.';
        END IF;
        IF OLD.outcome IS NOT NULL THEN
            RAISE EXCEPTION 'This package has already left the desk.';
        END IF;
        IF (NEW.property_id, NEW.agreement_id, NEW.carrier, NEW.tracking, NEW.received_at,
            NEW.received_by)
           IS DISTINCT FROM
           (OLD.property_id, OLD.agreement_id, OLD.carrier, OLD.tracking, OLD.received_at,
            OLD.received_by) THEN
            RAISE EXCEPTION 'How a package arrived is never changed.';
        END IF;
        IF OLD.notified_at IS NOT NULL AND NEW.notified_at IS DISTINCT FROM OLD.notified_at
           OR OLD.followed_up_at IS NOT NULL
              AND NEW.followed_up_at IS DISTINCT FROM OLD.followed_up_at
           OR OLD.delivery_requested_at IS NOT NULL
              AND NEW.delivery_requested_at IS DISTINCT FROM OLD.delivery_requested_at THEN
            RAISE EXCEPTION 'A time already recorded on a package is never changed.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER package_change BEFORE UPDATE OR DELETE ON frontdesk.package
        FOR EACH ROW EXECUTE FUNCTION frontdesk.package_change();
    CREATE TRIGGER package_audit AFTER INSERT OR UPDATE ON frontdesk.package
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Guest passes ----------------------------------------------------------------------------

    CREATE TABLE frontdesk.guest_pass (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id     uuid NOT NULL REFERENCES agreement.agreement (id),
        guest_name       text NOT NULL CHECK (btrim(guest_name) <> ''
                             AND length(guest_name) <= 120),
        kind             text NOT NULL CHECK (kind IN ('guest', 'vendor', 'caregiver',
                             'delivery', 'other')),
        vehicle          text CHECK (vehicle IS NULL OR length(vehicle) <= 60),
        note             text CHECK (note IS NULL OR length(note) <= 300),
        starts_on        date NOT NULL,
        ends_on          date NOT NULL,
        weekdays         smallint[] CHECK (weekdays IS NULL OR (cardinality(weekdays) > 0
                             AND weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[])),
        code             text NOT NULL CHECK (code ~ '^[0-9]{6}$'),
        registered_by_party uuid REFERENCES identity.party (id),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        withdrawn_at     timestamptz,
        withdrawn_by     text,
        CHECK (ends_on >= starts_on AND ends_on - starts_on <= 366),
        UNIQUE (property_id, code)
    );
    CREATE INDEX guest_pass_household ON frontdesk.guest_pass (agreement_id, ends_on DESC);

    CREATE FUNCTION frontdesk.guest_pass_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'A guest pass is withdrawn, never deleted.';
        END IF;
        IF OLD.withdrawn_at IS NOT NULL THEN
            RAISE EXCEPTION 'This pass was already withdrawn.';
        END IF;
        IF (NEW.property_id, NEW.agreement_id, NEW.guest_name, NEW.kind, NEW.vehicle,
            NEW.note, NEW.starts_on, NEW.ends_on, NEW.weekdays, NEW.code,
            NEW.registered_by_party, NEW.created_at, NEW.created_by)
           IS DISTINCT FROM
           (OLD.property_id, OLD.agreement_id, OLD.guest_name, OLD.kind, OLD.vehicle,
            OLD.note, OLD.starts_on, OLD.ends_on, OLD.weekdays, OLD.code,
            OLD.registered_by_party, OLD.created_at, OLD.created_by) THEN
            RAISE EXCEPTION 'A pass is withdrawn and registered again, never edited.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER guest_pass_change BEFORE UPDATE OR DELETE ON frontdesk.guest_pass
        FOR EACH ROW EXECUTE FUNCTION frontdesk.guest_pass_change();
    CREATE TRIGGER guest_pass_audit AFTER INSERT OR UPDATE ON frontdesk.guest_pass
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Visits ----------------------------------------------------------------------------------

    CREATE TABLE frontdesk.visit (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        pass_id       uuid REFERENCES frontdesk.guest_pass (id),
        guest_name    text NOT NULL CHECK (btrim(guest_name) <> ''
                          AND length(guest_name) <= 120),
        kind          text NOT NULL CHECK (kind IN ('guest', 'vendor', 'caregiver',
                          'delivery', 'other')),
        arrived_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        checked_in_by text DEFAULT governance.current_actor(),
        announced_at  timestamptz,
        left_at       timestamptz,
        CHECK (left_at IS NULL OR left_at >= arrived_at)
    );
    CREATE INDEX visit_property ON frontdesk.visit (property_id, arrived_at DESC);
    CREATE INDEX visit_household ON frontdesk.visit (agreement_id, arrived_at DESC);

    CREATE FUNCTION frontdesk.visit_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'A visit is never deleted.';
        END IF;
        IF (NEW.property_id, NEW.agreement_id, NEW.pass_id, NEW.guest_name, NEW.kind,
            NEW.arrived_at, NEW.checked_in_by)
           IS DISTINCT FROM
           (OLD.property_id, OLD.agreement_id, OLD.pass_id, OLD.guest_name, OLD.kind,
            OLD.arrived_at, OLD.checked_in_by) THEN
            RAISE EXCEPTION 'An arrival is never changed.';
        END IF;
        IF OLD.left_at IS NOT NULL AND NEW.left_at IS DISTINCT FROM OLD.left_at
           OR OLD.announced_at IS NOT NULL AND NEW.announced_at IS DISTINCT FROM OLD.announced_at
        THEN
            RAISE EXCEPTION 'A time already recorded on a visit is never changed.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER visit_change BEFORE UPDATE OR DELETE ON frontdesk.visit
        FOR EACH ROW EXECUTE FUNCTION frontdesk.visit_change();
    CREATE TRIGGER visit_audit AFTER INSERT OR UPDATE ON frontdesk.visit
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The shift log ---------------------------------------------------------------------------

    CREATE TABLE frontdesk.shift_entry (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        kind         text NOT NULL CHECK (kind IN ('note', 'handoff', 'visitor', 'decision',
                         'incident')),
        body         text NOT NULL CHECK (btrim(body) <> '' AND length(body) <= 2000),
        visit_id     uuid REFERENCES frontdesk.visit (id),
        entered_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        entered_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX shift_entry_property ON frontdesk.shift_entry (property_id, entered_at DESC);
    CREATE TRIGGER shift_entry_append_only BEFORE UPDATE OR DELETE ON frontdesk.shift_entry
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER shift_entry_audit AFTER INSERT ON frontdesk.shift_entry
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Grants and row-level security ------------------------------------------------------------

    GRANT SELECT, INSERT, UPDATE ON frontdesk.package, frontdesk.guest_pass, frontdesk.visit
        TO upp_app;
    GRANT SELECT, INSERT ON frontdesk.shift_entry TO upp_app;
    GRANT SELECT ON frontdesk.package, frontdesk.guest_pass, frontdesk.visit,
        frontdesk.shift_entry TO upp_ledger_writer;

    ALTER TABLE frontdesk.package ENABLE ROW LEVEL SECURITY;
    CREATE POLICY package_team ON frontdesk.package TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY package_resident_read ON frontdesk.package FOR SELECT TO upp_app
        USING (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[]));
    CREATE POLICY package_writer ON frontdesk.package TO upp_ledger_writer
        USING (true) WITH CHECK (true);


    -- A resident asks for a package to be brought to the door: the one change they make.
    CREATE FUNCTION frontdesk.ask_delivery(p_package uuid) RETURNS boolean
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        UPDATE frontdesk.package SET delivery_requested_at = clock_timestamp()
         WHERE id = p_package AND outcome IS NULL AND delivery_requested_at IS NULL
           AND agreement_id = ANY (frontdesk.my_agreements())
        RETURNING true
    $$;
    REVOKE ALL ON FUNCTION frontdesk.ask_delivery(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION frontdesk.ask_delivery(uuid) TO upp_app;

    ALTER TABLE frontdesk.guest_pass ENABLE ROW LEVEL SECURITY;
    CREATE POLICY guest_pass_team ON frontdesk.guest_pass TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY guest_pass_resident_read ON frontdesk.guest_pass FOR SELECT TO upp_app
        USING (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[]));
    CREATE POLICY guest_pass_resident_add ON frontdesk.guest_pass FOR INSERT TO upp_app
        WITH CHECK (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[])
                    AND registered_by_party = (SELECT governance.actor_party())
                    AND withdrawn_at IS NULL
                    AND property_id = (SELECT h.property_id FROM agreement.my_homes() h
                                        WHERE h.agreement_id = guest_pass.agreement_id));
    CREATE POLICY guest_pass_resident_withdraw ON frontdesk.guest_pass FOR UPDATE TO upp_app
        USING (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[]))
        WITH CHECK (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[]));
    CREATE POLICY guest_pass_writer ON frontdesk.guest_pass TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE frontdesk.visit ENABLE ROW LEVEL SECURITY;
    CREATE POLICY visit_team ON frontdesk.visit TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY visit_resident_read ON frontdesk.visit FOR SELECT TO upp_app
        USING (agreement_id = ANY ((SELECT frontdesk.my_agreements())::uuid[]));
    CREATE POLICY visit_writer ON frontdesk.visit TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE frontdesk.shift_entry ENABLE ROW LEVEL SECURITY;
    CREATE POLICY shift_entry_team ON frontdesk.shift_entry TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY shift_entry_writer ON frontdesk.shift_entry TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
