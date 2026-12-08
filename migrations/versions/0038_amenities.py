"""Amenities and rentable amenities (decision 0042).

Every property keeps a register of its amenities: clubhouse, pool, fitness room, storage,
RV and boat lots, garages, guest suites, event spaces, laundry and the rest, each with its
photos, opening hours, rules and capacity. An amenity that can be reserved or rented has
its own units in the inventory (one category, one space per unit), so every booking is an
occupancy claim on the one calendar and two bookings of the same unit can never overlap
(inventory.occupancy_claim_no_double_booking).

A booking by the hour, day or night bills its fee and refundable deposit to the household's
account the moment it is made. A monthly rental (a storage unit, a parking space, an RV or
boat lot) adds a monthly line to the household's lease, so the rent run bills it with
everything else. Charges are never deleted: a cancelled booking's charges are credited
(ledger.charge_credit), and the open amount of a charge now allows for its credits.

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
    -- The calendar learns two ways to hold a space: a booking by the hour, day or night,
    -- and a monthly rental.
    ALTER TYPE inventory.occupancy_mode ADD VALUE IF NOT EXISTS 'amenity_booking';
    ALTER TYPE inventory.occupancy_mode ADD VALUE IF NOT EXISTS 'amenity_rental';
    ALTER TYPE inventory.claim_reason ADD VALUE IF NOT EXISTS 'amenity_booking';
    ALTER TYPE inventory.claim_reason ADD VALUE IF NOT EXISTS 'amenity_rental';

    -- PL/pgSQL, so the new values are read when the function runs, not when it is created
    -- in the same transaction that adds them.
    CREATE OR REPLACE FUNCTION inventory.modes_for(r inventory.claim_reason)
    RETURNS inventory.occupancy_mode[] LANGUAGE plpgsql IMMUTABLE AS $$
    BEGIN
        RETURN CASE r::text
            WHEN 'lease'            THEN ARRAY['long_term_lease']
            WHEN 'lot_lease'        THEN ARRAY['lot_lease']
            WHEN 'commercial_lease' THEN ARRAY['commercial']
            WHEN 'reservation'      THEN ARRAY['nightly']
            WHEN 'seasonal_stay'    THEN ARRAY['seasonal']
            WHEN 'event_booking'    THEN ARRAY['event']
            WHEN 'amenity_booking'  THEN ARRAY['amenity_booking']
            WHEN 'amenity_rental'   THEN ARRAY['amenity_rental']
            ELSE NULL
        END::inventory.occupancy_mode[];
    END $$;

    CREATE SCHEMA amenity;
    GRANT USAGE ON SCHEMA amenity TO upp_app, upp_ledger_writer;

    -- The register -------------------------------------------------------------------------

    CREATE TABLE amenity.amenity (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id      uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        code             text NOT NULL CHECK (code ~ '^[A-Z0-9][A-Z0-9_-]{0,15}$'),
        name             text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 80),
        kind             text NOT NULL CHECK (kind IN ('clubhouse', 'pool', 'fitness',
                             'playground', 'dog_park', 'sport_court', 'laundry', 'storage',
                             'rv_boat', 'garage', 'parking', 'guest_suite', 'event_space',
                             'business_center', 'trail', 'shelter', 'other')),
        description      text CHECK (description IS NULL OR length(description) <= 1200),
        location         text CHECK (location IS NULL OR length(location) <= 120),
        capacity         smallint CHECK (capacity IS NULL OR capacity BETWEEN 1 AND 5000),
        rules            text CHECK (rules IS NULL OR length(rules) <= 4000),
        -- open: used without booking; reserve: booked by the hour, day or night;
        -- rent: rented by the month.
        access           text NOT NULL DEFAULT 'open' CHECK (access IN ('open', 'reserve',
                             'rent')),
        unit             text CHECK (unit IN ('hour', 'day', 'night', 'month')),
        fee              numeric(10, 2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
        deposit          numeric(10, 2) NOT NULL DEFAULT 0 CHECK (deposit >= 0),
        min_units        smallint NOT NULL DEFAULT 1 CHECK (min_units >= 1),
        max_units        smallint CHECK (max_units IS NULL OR max_units >= 1),
        lead_days        smallint NOT NULL DEFAULT 90 CHECK (lead_days BETWEEN 1 AND 730),
        notice_hours     smallint NOT NULL DEFAULT 24 CHECK (notice_hours BETWEEN 0 AND 720),
        cancel_hours     smallint NOT NULL DEFAULT 48 CHECK (cancel_hours BETWEEN 0 AND 720),
        residents_book   boolean NOT NULL DEFAULT true,
        waiver_required  boolean NOT NULL DEFAULT false,
        waiver_title     text CHECK (waiver_title IS NULL OR length(waiver_title) <= 120),
        waiver_text      text CHECK (waiver_text IS NULL OR length(waiver_text) <= 8000),
        category_id      uuid,
        status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
        status_note      text CHECK (status_note IS NULL OR length(status_note) <= 240),
        position         smallint NOT NULL DEFAULT 0,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        retired_at       timestamptz,
        UNIQUE (property_id, code),
        UNIQUE (id, property_id),
        FOREIGN KEY (category_id, property_id)
            REFERENCES inventory.space_category (id, property_id),
        CONSTRAINT amenity_unit_fits_access CHECK (
            (access = 'open' AND unit IS NULL)
            OR (access = 'reserve' AND unit IN ('hour', 'day', 'night'))
            OR (access = 'rent' AND unit = 'month')),
        CONSTRAINT amenity_bookable_has_units CHECK (
            access = 'open' OR category_id IS NOT NULL),
        CONSTRAINT amenity_waiver_has_words CHECK (
            NOT waiver_required OR (waiver_title IS NOT NULL AND waiver_text IS NOT NULL)),
        CONSTRAINT amenity_units_in_order CHECK (max_units IS NULL OR max_units >= min_units)
    );
    COMMENT ON TABLE amenity.amenity IS
        'What a property offers its residents and guests. Reservable and rentable amenities '
        'hold their units in the inventory, so bookings share the one calendar. Retired, '
        'never deleted.';
    CREATE TRIGGER amenity_refuse_delete BEFORE DELETE ON amenity.amenity
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set retired_at instead.');
    CREATE TRIGGER amenity_audit AFTER INSERT OR UPDATE ON amenity.amenity
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Opening hours: one row per day the amenity opens (ISO weekday, Monday = 1). A day
    -- with no row is closed. Rentals are not bound by hours.
    CREATE TABLE amenity.opening (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        amenity_id  uuid NOT NULL REFERENCES amenity.amenity (id),
        weekday     smallint NOT NULL CHECK (weekday BETWEEN 1 AND 7),
        opens       time NOT NULL,
        closes      time NOT NULL,
        UNIQUE (amenity_id, weekday),
        CHECK (closes > opens OR closes = '00:00')
    );
    CREATE TRIGGER opening_audit AFTER INSERT OR UPDATE OR DELETE ON amenity.opening
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE amenity.photo (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        amenity_id  uuid NOT NULL REFERENCES amenity.amenity (id),
        media_type  text NOT NULL CHECK (media_type IN ('image/jpeg', 'image/png',
                        'image/webp')),
        content     bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 15000000),
        caption     text CHECK (caption IS NULL OR length(caption) <= 160),
        added_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by    text DEFAULT governance.current_actor(),
        removed_at  timestamptz
    );
    CREATE INDEX photo_amenity ON amenity.photo (amenity_id, added_at) WHERE removed_at IS NULL;
    CREATE TRIGGER photo_refuse_delete BEFORE DELETE ON amenity.photo
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set removed_at instead.');

    -- Bookings ------------------------------------------------------------------------------

    CREATE TABLE amenity.booking (
        id                  uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        reference           text NOT NULL UNIQUE,
        amenity_id          uuid NOT NULL,
        property_id         uuid NOT NULL,
        space_id            uuid NOT NULL REFERENCES inventory.space (id),
        claim_id            uuid NOT NULL UNIQUE REFERENCES inventory.occupancy_claim (id),
        agreement_id        uuid NOT NULL REFERENCES agreement.agreement (id),
        party_id            uuid NOT NULL REFERENCES identity.party (id),
        kind                text NOT NULL CHECK (kind IN ('booking', 'rental')),
        during              tstzrange NOT NULL CHECK (NOT isempty(during)
                                AND NOT lower_inf(during)),
        units               numeric(6, 2) NOT NULL CHECK (units > 0),
        guests              smallint CHECK (guests IS NULL OR guests BETWEEN 1 AND 5000),
        purpose             text CHECK (purpose IS NULL OR length(purpose) <= 240),
        channel             text NOT NULL CHECK (channel IN ('portal', 'team')),
        rate                numeric(10, 2) NOT NULL CHECK (rate >= 0),
        fee_total           numeric(10, 2) NOT NULL CHECK (fee_total >= 0),
        deposit             numeric(10, 2) NOT NULL CHECK (deposit >= 0),
        fee_charge_id       uuid REFERENCES ledger.charge (id),
        deposit_charge_id   uuid REFERENCES ledger.charge (id),
        charge_schedule_id  uuid REFERENCES agreement.charge_schedule (id),
        waiver_title        text,
        waiver_sha256       bytea,
        waiver_accepted_at  timestamptz,
        status              text NOT NULL DEFAULT 'confirmed'
                                CHECK (status IN ('confirmed', 'cancelled', 'ended')),
        booked_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        booked_by           text DEFAULT governance.current_actor(),
        cancelled_at        timestamptz,
        cancelled_by        text,
        cancel_why          text CHECK (cancel_why IS NULL OR length(cancel_why) <= 240),
        fee_credited        numeric(10, 2) NOT NULL DEFAULT 0 CHECK (fee_credited >= 0),
        ended_on            date,
        deposit_status      text NOT NULL DEFAULT 'none' CHECK (deposit_status IN ('none',
                                'held', 'returned', 'kept', 'part_kept', 'credited')),
        deposit_kept        numeric(10, 2) NOT NULL DEFAULT 0 CHECK (deposit_kept >= 0),
        deposit_note        text CHECK (deposit_note IS NULL OR length(deposit_note) <= 240),
        deposit_settled_at  timestamptz,
        FOREIGN KEY (amenity_id, property_id) REFERENCES amenity.amenity (id, property_id),
        CHECK ((deposit = 0) = (deposit_charge_id IS NULL)),
        CHECK ((waiver_sha256 IS NULL) = (waiver_accepted_at IS NULL)),
        CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)),
        CHECK (kind = 'rental' OR charge_schedule_id IS NULL),
        CHECK (deposit_kept <= deposit),
        CHECK (fee_credited <= fee_total)
    );
    CREATE INDEX booking_amenity ON amenity.booking (amenity_id, lower(during));
    CREATE INDEX booking_agreement ON amenity.booking (agreement_id, booked_at);
    COMMENT ON TABLE amenity.booking IS
        'A household''s booking or rental of one unit of an amenity: its claim on the '
        'calendar, its charges and deposit, and the waiver it accepted. Cancelled or ended, '
        'never deleted.';
    CREATE TRIGGER booking_refuse_delete BEFORE DELETE ON amenity.booking
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Cancel the booking instead.');
    CREATE TRIGGER booking_audit AFTER INSERT OR UPDATE ON amenity.booking
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- A booking's what, when and price are what was agreed. Only its outcome moves on.
    CREATE FUNCTION amenity.booking_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.reference, NEW.amenity_id, NEW.property_id, NEW.space_id, NEW.claim_id,
            NEW.agreement_id, NEW.party_id, NEW.kind, NEW.rate, NEW.fee_total, NEW.deposit,
            NEW.fee_charge_id, NEW.deposit_charge_id, NEW.charge_schedule_id,
            NEW.waiver_sha256, NEW.waiver_accepted_at, NEW.booked_at, NEW.booked_by,
            NEW.channel)
           IS DISTINCT FROM
           (OLD.reference, OLD.amenity_id, OLD.property_id, OLD.space_id, OLD.claim_id,
            OLD.agreement_id, OLD.party_id, OLD.kind, OLD.rate, OLD.fee_total, OLD.deposit,
            OLD.fee_charge_id, OLD.deposit_charge_id, OLD.charge_schedule_id,
            OLD.waiver_sha256, OLD.waiver_accepted_at, OLD.booked_at, OLD.booked_by,
            OLD.channel) THEN
            RAISE EXCEPTION 'A booking''s terms are never changed; cancel it and book again.';
        END IF;
        IF NEW.during IS DISTINCT FROM OLD.during AND NOT (
               OLD.kind = 'rental' AND lower(NEW.during) = lower(OLD.during)
               AND upper_inf(OLD.during)) THEN
            RAISE EXCEPTION 'A booking''s time is never changed; only an open rental is ended.';
        END IF;
        IF OLD.status <> 'confirmed' AND NEW.status <> OLD.status THEN
            RAISE EXCEPTION 'This booking is already %.', OLD.status;
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER booking_change BEFORE UPDATE ON amenity.booking
        FOR EACH ROW EXECUTE FUNCTION amenity.booking_change();

    -- What is taken, without who took it: the busy times of an amenity's units, for the
    -- availability views in the portal. Only for an amenity the caller can see.
    CREATE FUNCTION amenity.taken(p_amenity uuid, p_during tstzrange)
    RETURNS TABLE (space_id uuid, during tstzrange, mine boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT c.space_id, c.during * p_during,
               coalesce(b.party_id = governance.actor_party(), false)
          FROM amenity.amenity a
          JOIN inventory.space s ON s.category_id = a.category_id
          JOIN inventory.occupancy_claim c ON c.space_id = s.id
          LEFT JOIN amenity.booking b ON b.claim_id = c.id
         WHERE a.id = p_amenity AND c.released_at IS NULL AND c.during && p_during
           AND (a.property_id = ANY (governance.team_entities())
                OR a.property_id IN (SELECT h.property_id FROM agreement.my_homes() h))
    $$;
    REVOKE ALL ON FUNCTION amenity.taken(uuid, tstzrange) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION amenity.taken(uuid, tstzrange) TO upp_app;

    -- How many units an amenity has, for residents, who cannot read the inventory.
    CREATE FUNCTION amenity.unit_count(p_category uuid) RETURNS bigint
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT count(*) FROM inventory.space s
         WHERE s.category_id = p_category AND s.retired_at IS NULL
    $$;
    REVOKE ALL ON FUNCTION amenity.unit_count(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION amenity.unit_count(uuid) TO upp_app;

    -- Credits against a charge ---------------------------------------------------------------

    CREATE TABLE ledger.charge_credit (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        charge_id       uuid NOT NULL REFERENCES ledger.charge (id),
        amount          numeric(12, 2) NOT NULL CHECK (amount > 0),
        reason          text NOT NULL CHECK (btrim(reason) <> '' AND length(reason) <= 240),
        transaction_id  integer NOT NULL REFERENCES ledger.transaction (id),
        credited_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        credited_by     text DEFAULT governance.current_actor()
    );
    CREATE INDEX charge_credit_charge ON ledger.charge_credit (charge_id);
    COMMENT ON TABLE ledger.charge_credit IS
        'A charge taken back, in part or whole, with its reason and its own posting (a '
        'credit note or journal entry). The charge itself is never changed or deleted.';
    CREATE TRIGGER charge_credit_append_only BEFORE UPDATE OR DELETE ON ledger.charge_credit
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE FUNCTION ledger.check_credit() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        charged numeric; credited numeric;
    BEGIN
        SELECT c.amount, coalesce(sum(x.amount), 0) INTO charged, credited
          FROM ledger.charge c LEFT JOIN ledger.charge_credit x ON x.charge_id = c.id
         WHERE c.id = NEW.charge_id GROUP BY c.amount;
        IF credited + NEW.amount > charged THEN
            RAISE EXCEPTION 'credits of % would exceed the charge of %',
                credited + NEW.amount, charged USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER charge_credit_check BEFORE INSERT ON ledger.charge_credit
        FOR EACH ROW EXECUTE FUNCTION ledger.check_credit();

    -- The open amount of a charge allows for its credits, never below zero.
    CREATE OR REPLACE VIEW ledger.open_charge WITH (security_invoker = true) AS
    SELECT c.*, greatest(c.amount
               - coalesce((SELECT sum(a.amount) FROM ledger.payment_application a
                            WHERE a.charge_id = c.id), 0)
               - coalesce((SELECT sum(x.amount) FROM ledger.charge_credit x
                            WHERE x.charge_id = c.id), 0), 0)::numeric AS open_amount
      FROM ledger.charge c;

    -- Grants and row-level security -------------------------------------------------------

    GRANT SELECT, INSERT, UPDATE ON amenity.amenity, amenity.photo TO upp_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON amenity.opening TO upp_app;
    GRANT SELECT ON amenity.booking TO upp_app;
    GRANT SELECT ON ledger.charge_credit TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON amenity.amenity, amenity.opening, amenity.photo,
        amenity.booking TO upp_ledger_writer;
    GRANT SELECT, INSERT ON ledger.charge_credit TO upp_ledger_writer;

    ALTER TABLE amenity.amenity ENABLE ROW LEVEL SECURITY;
    CREATE POLICY amenity_team ON amenity.amenity TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY amenity_resident_read ON amenity.amenity FOR SELECT TO upp_app
        USING (retired_at IS NULL
               AND property_id IN (SELECT h.property_id FROM agreement.my_homes() h));
    CREATE POLICY amenity_writer ON amenity.amenity TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE amenity.opening ENABLE ROW LEVEL SECURITY;
    CREATE POLICY opening_team ON amenity.opening TO upp_app
        USING (amenity_id IN (SELECT id FROM amenity.amenity))
        WITH CHECK (amenity_id IN (SELECT id FROM amenity.amenity
                    WHERE property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY opening_writer ON amenity.opening TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE amenity.photo ENABLE ROW LEVEL SECURITY;
    CREATE POLICY photo_team ON amenity.photo TO upp_app
        USING (amenity_id IN (SELECT id FROM amenity.amenity))
        WITH CHECK (amenity_id IN (SELECT id FROM amenity.amenity
                    WHERE property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY photo_writer ON amenity.photo TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE amenity.booking ENABLE ROW LEVEL SECURITY;
    CREATE POLICY booking_team ON amenity.booking FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY booking_resident_read ON amenity.booking FOR SELECT TO upp_app
        USING (agreement_id IN (SELECT h.agreement_id FROM agreement.my_homes() h));
    CREATE POLICY booking_writer ON amenity.booking TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE ledger.charge_credit ENABLE ROW LEVEL SECURITY;
    CREATE POLICY charge_credit_read ON ledger.charge_credit FOR SELECT TO upp_app
        USING (charge_id IN (SELECT id FROM ledger.charge));
    CREATE POLICY charge_credit_writer ON ledger.charge_credit TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    # The Amenities feature joins the role catalog (decision 0040): write the catalog, then
    # give each starting role still in the database the grant its template now holds on the
    # new feature. A role that already names the feature is left as it is.
    from sqlalchemy import text

    from upp.access.roles import ROLES
    from upp.access.store import sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    for r in ROLES:
        rights = r.rights().get("service.amenities")
        if not rights:
            continue
        conn.execute(
            text(
                "INSERT INTO access.grant (role_id, feature_key, enabled, can_view, can_add, "
                "can_edit, can_delete) SELECT id, 'service.amenities', true, :v, :a, :e, :d "
                "FROM access.role WHERE key = :key AND seeded AND NOT EXISTS (SELECT 1 FROM "
                "access.grant g WHERE g.role_id = access.role.id "
                "AND g.feature_key = 'service.amenities')"
            ),
            {
                "key": r.key,
                "v": "V" in rights,
                "a": "A" in rights,
                "e": "E" in rights,
                "d": "D" in rights,
            },
        )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
