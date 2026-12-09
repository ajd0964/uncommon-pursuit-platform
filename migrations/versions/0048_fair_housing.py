"""Fair housing guardrails (decision 0053).

Founding Charter §07, D02 (Compliance: Fair Housing; Americans with Disabilities Act), D04
(Fair Housing and Reasonable Accommodation Governing Principles), D17 S-17 (Fair Housing
Addendum) and D22 (Service and Assistance Animals), against the Fair Housing Act, 24 CFR
part 100, the Elliott-Larsen Civil Rights Act and the Persons with Disabilities Civil
Rights Act.

- `fairhousing.request`: the reasonable accommodation log (S-17). Every request for a
  change in a rule, policy, practice or service, a physical modification, or an assistance
  animal, received in any form. Each goes to the Principal and counsel on receipt (D02); a
  response is due in 10 calendar days, rolled past a weekend (D17 Deadline Computation),
  because undue delay is a denial (HUD/DOJ Joint Statement 2004, Q15). A denial needs the
  lawful ground, a written explanation, the interactive discussion and counsel's review.
  No diagnosis is ever recorded (Joint Statement Q18; D04).
- `fairhousing.request_event`: the request's history, append-only.
- `fairhousing.animal`: the household's animals. An assistance animal stands on a granted
  request and carries no pet fee, rent or deposit (Joint Statement Q11; D17; D22).
- `fairhousing.age_verification`: housing for older persons (24 CFR 100.307): for each
  occupied home, whether at least one occupant is 55 or over and the document or signed
  certification that showed it. Never a date of birth.
- `fairhousing.property_policy`: the published 55-and-over policy (24 CFR 100.306) and the
  fair housing poster (24 CFR part 110) for each property.
- `fairhousing.training`: annual fair housing training of each team member (D02; S-17).
- `fairhousing.screening_criteria`: the written criteria applied to every applicant (D02
  Application Screening; S-17), each version kept; vouchers and subsidies count toward an
  income test on the resident's share only (MCL 37.2502(3)(f)); occupancy at least two per
  bedroom; criminal history never arrests.
- `fairhousing.wording_check`: every published text held or flagged by the wording check
  (upp.fairhousing.wording), append-only.
- `vault.person_fact`: date of birth, SSI payment and primary language carried from Rent
  Manager, sealed and readable only by upp_vault (Ara, 2026-12-09), opened only for a
  listed reason and logged.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-08
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA fairhousing;
    GRANT USAGE ON SCHEMA fairhousing TO upp_app, upp_ledger_writer;

    -- The response date: 10 calendar days from receipt in the property's own day, rolled to
    -- Monday when it falls on a weekend (D17 Deadline Computation).
    CREATE FUNCTION fairhousing.due_on(p_property uuid, p_received timestamptz) RETURNS date
    LANGUAGE sql STABLE AS $$
        SELECT CASE extract(isodow FROM d) WHEN 6 THEN d + 2 WHEN 7 THEN d + 1 ELSE d END
          FROM (SELECT ((p_received AT TIME ZONE coalesce((SELECT time_zone FROM
                inventory.property_profile WHERE entity_id = p_property), 'UTC'))::date + 10)
                AS d) x
    $$;

    CREATE TABLE fairhousing.request (
        id                   uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id          uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id         uuid REFERENCES agreement.agreement (id),
        party_id             uuid REFERENCES identity.party (id),
        requester_name       text CHECK (requester_name IS NULL OR btrim(requester_name) <> ''),
        kind                 text NOT NULL CHECK (kind IN ('accommodation', 'modification',
                                 'animal')),
        asked                text NOT NULL CHECK (btrim(asked) <> '' AND length(asked) <= 2000),
        channel              text NOT NULL CHECK (channel IN ('in_person', 'phone', 'text',
                                 'email', 'letter', 'portal', 'other')),
        received_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        received_by          text DEFAULT governance.current_actor(),
        due_on               date NOT NULL,
        status               text NOT NULL DEFAULT 'open' CHECK (status IN ('open',
                                 'granted', 'granted_alternative', 'denied', 'withdrawn')),
        verification         text NOT NULL DEFAULT 'not_needed' CHECK (verification IN
                                 ('not_needed', 'requested', 'received')),
        counsel_told_on      date,
        interactive_on       date,
        counsel_reviewed_on  date,
        decision             text CHECK (decision IS NULL OR btrim(decision) <> ''),
        denial_ground        text CHECK (denial_ground IS NULL OR denial_ground IN (
                                 'no_disability', 'no_related_need', 'undue_burden',
                                 'fundamental_alteration', 'direct_threat')),
        decided_at           timestamptz,
        decided_by           text,
        CHECK (party_id IS NOT NULL OR requester_name IS NOT NULL),
        CHECK ((status = 'open') = (decided_at IS NULL)),
        CHECK ((decided_at IS NULL) = (decided_by IS NULL)),
        CHECK (status NOT IN ('granted', 'granted_alternative', 'denied')
               OR decision IS NOT NULL),
        CHECK ((status = 'denied') = (denial_ground IS NOT NULL)),
        CHECK (status <> 'denied' OR (interactive_on IS NOT NULL
               AND counsel_reviewed_on IS NOT NULL AND length(decision) >= 40)),
        CHECK (status <> 'granted_alternative' OR interactive_on IS NOT NULL)
    );
    CREATE INDEX request_property ON fairhousing.request (property_id, status, due_on);
    CREATE INDEX request_party ON fairhousing.request (party_id);

    CREATE FUNCTION fairhousing.request_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'An accommodation request is never deleted; it is withdrawn.';
        END IF;
        IF TG_OP = 'INSERT' THEN
            NEW.due_on := fairhousing.due_on(NEW.property_id, NEW.received_at);
            RETURN NEW;
        END IF;
        IF (NEW.property_id, NEW.kind, NEW.asked, NEW.received_at, NEW.received_by,
            NEW.due_on, NEW.channel) IS DISTINCT FROM (OLD.property_id, OLD.kind, OLD.asked,
            OLD.received_at, OLD.received_by, OLD.due_on, OLD.channel) THEN
            RAISE EXCEPTION 'What was asked, and when, is kept as received.';
        END IF;
        IF OLD.status <> 'open' AND ROW(NEW.*) IS DISTINCT FROM ROW(OLD.*) THEN
            RAISE EXCEPTION 'A decided request is not changed; a new request is opened instead.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER request_change BEFORE INSERT OR UPDATE OR DELETE ON fairhousing.request
        FOR EACH ROW EXECUTE FUNCTION fairhousing.request_change();
    CREATE TRIGGER request_audit AFTER INSERT OR UPDATE ON fairhousing.request
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.request_event (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        request_id  uuid NOT NULL REFERENCES fairhousing.request (id),
        kind        text NOT NULL CHECK (kind IN ('received', 'note', 'counsel_told',
                        'verification_requested', 'verification_received', 'interactive',
                        'counsel_reviewed', 'decided')),
        body        text CHECK (body IS NULL OR (btrim(body) <> '' AND length(body) <= 2000)),
        at          timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_actor    text DEFAULT governance.current_actor()
    );
    CREATE INDEX request_event_request ON fairhousing.request_event (request_id, at);
    CREATE TRIGGER request_event_append_only BEFORE UPDATE OR DELETE
        ON fairhousing.request_event FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE fairhousing.animal (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id   uuid NOT NULL REFERENCES agreement.agreement (id),
        name           text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 80),
        species        text NOT NULL CHECK (btrim(species) <> '' AND length(species) <= 60),
        description    text CHECK (description IS NULL OR length(description) <= 300),
        kind           text NOT NULL CHECK (kind IN ('pet', 'assistance')),
        request_id     uuid REFERENCES fairhousing.request (id),
        monthly_fee    numeric(10, 2) NOT NULL DEFAULT 0 CHECK (monthly_fee >= 0),
        one_time_fee   numeric(10, 2) NOT NULL DEFAULT 0 CHECK (one_time_fee >= 0),
        deposit        numeric(10, 2) NOT NULL DEFAULT 0 CHECK (deposit >= 0),
        added_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by       text DEFAULT governance.current_actor(),
        retired_at     timestamptz,
        CHECK (kind = 'pet' OR (monthly_fee = 0 AND one_time_fee = 0 AND deposit = 0)),
        CHECK ((kind = 'assistance') = (request_id IS NOT NULL))
    );
    CREATE INDEX animal_agreement ON fairhousing.animal (agreement_id) WHERE retired_at IS NULL;

    CREATE FUNCTION fairhousing.animal_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE r fairhousing.request;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'An animal is retired from the register, never deleted.';
        END IF;
        IF NEW.kind = 'assistance' THEN
            SELECT * INTO r FROM fairhousing.request WHERE id = NEW.request_id;
            IF r.kind <> 'animal' OR r.status NOT IN ('granted', 'granted_alternative')
               OR r.property_id <> NEW.property_id THEN
                RAISE EXCEPTION 'An assistance animal stands on a granted request for it.';
            END IF;
        END IF;
        IF TG_OP = 'UPDATE' AND (NEW.property_id, NEW.agreement_id, NEW.added_at)
           IS DISTINCT FROM (OLD.property_id, OLD.agreement_id, OLD.added_at) THEN
            RAISE EXCEPTION 'An animal stays with its household.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER animal_change BEFORE INSERT OR UPDATE OR DELETE ON fairhousing.animal
        FOR EACH ROW EXECUTE FUNCTION fairhousing.animal_change();
    CREATE TRIGGER animal_audit AFTER INSERT OR UPDATE ON fairhousing.animal
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.age_verification (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id       uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id      uuid NOT NULL REFERENCES agreement.agreement (id),
        verified_on       date NOT NULL,
        method            text NOT NULL CHECK (method IN ('drivers_license',
                              'birth_certificate', 'passport', 'immigration_card',
                              'military_id', 'other_official_document',
                              'signed_certification')),
        occupant_55_plus  boolean NOT NULL,
        recorded_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by       text DEFAULT governance.current_actor()
    );
    CREATE INDEX age_verification_agreement ON fairhousing.age_verification
        (agreement_id, verified_on DESC);
    CREATE TRIGGER age_verification_append_only BEFORE UPDATE OR DELETE
        ON fairhousing.age_verification FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER age_verification_audit AFTER INSERT ON fairhousing.age_verification
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.property_policy (
        property_id                 uuid PRIMARY KEY REFERENCES entity.entity (id),
        older_persons_policy_on     date,
        older_persons_policy_note   text CHECK (older_persons_policy_note IS NULL
                                        OR length(older_persons_policy_note) <= 600),
        poster_displayed_on         date,
        updated_at                  timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by                  text DEFAULT governance.current_actor()
    );
    CREATE TRIGGER property_policy_audit AFTER INSERT OR UPDATE ON fairhousing.property_policy
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.training (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        completed_on  date NOT NULL,
        provider      text NOT NULL CHECK (btrim(provider) <> '' AND length(provider) <= 120),
        recorded_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX training_party ON fairhousing.training (party_id, completed_on DESC);
    CREATE TRIGGER training_append_only BEFORE UPDATE OR DELETE ON fairhousing.training
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER training_audit AFTER INSERT ON fairhousing.training
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.screening_criteria (
        id                     uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id            uuid NOT NULL REFERENCES entity.entity (id),
        effective_on           date NOT NULL,
        income_multiple        numeric(4, 2) CHECK (income_multiple IS NULL
                                   OR income_multiple BETWEEN 1 AND 4),
        income_rule            text NOT NULL CHECK (btrim(income_rule) <> ''
                                   AND length(income_rule) <= 1500),
        credit_rule            text NOT NULL CHECK (btrim(credit_rule) <> ''
                                   AND length(credit_rule) <= 1500),
        rental_history_rule    text NOT NULL CHECK (btrim(rental_history_rule) <> ''
                                   AND length(rental_history_rule) <= 1500),
        criminal_rule          text NOT NULL CHECK (btrim(criminal_rule) <> ''
                                   AND length(criminal_rule) <= 1500
                                   AND criminal_rule !~* 'arrest'),
        criminal_lookback_years integer NOT NULL CHECK (criminal_lookback_years BETWEEN 1
                                   AND 10),
        occupancy_per_bedroom  integer NOT NULL CHECK (occupancy_per_bedroom >= 2),
        application_fee        numeric(8, 2) CHECK (application_fee IS NULL
                                   OR application_fee >= 0),
        counsel_reviewed_on    date,
        published_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
        published_by           text DEFAULT governance.current_actor(),
        UNIQUE (property_id, effective_on)
    );
    CREATE TRIGGER screening_criteria_append_only BEFORE UPDATE OR DELETE
        ON fairhousing.screening_criteria FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER screening_criteria_audit AFTER INSERT ON fairhousing.screening_criteria
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE fairhousing.wording_check (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        surface      text NOT NULL CHECK (surface IN ('broadcast', 'message', 'digest',
                         'survey', 'poll', 'amenity', 'community', 'criteria')),
        outcome      text NOT NULL CHECK (outcome IN ('held', 'flagged')),
        excerpt      text NOT NULL CHECK (btrim(excerpt) <> '' AND length(excerpt) <= 4000),
        findings     jsonb NOT NULL,
        checked_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        checked_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX wording_check_property ON fairhousing.wording_check (property_id, checked_at);
    CREATE TRIGGER wording_check_append_only BEFORE UPDATE OR DELETE
        ON fairhousing.wording_check FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT, INSERT, UPDATE ON fairhousing.request, fairhousing.animal,
        fairhousing.property_policy TO upp_app;
    GRANT SELECT, INSERT ON fairhousing.request_event, fairhousing.age_verification,
        fairhousing.training, fairhousing.screening_criteria, fairhousing.wording_check
        TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON fairhousing.request, fairhousing.animal,
        fairhousing.property_policy TO upp_ledger_writer;
    GRANT SELECT, INSERT ON fairhousing.request_event, fairhousing.age_verification,
        fairhousing.training, fairhousing.screening_criteria, fairhousing.wording_check
        TO upp_ledger_writer;

    -- Team members see their properties' records; a resident sees and makes only their own
    -- requests, and sees the animals registered to their home. Which team members open the
    -- log is the access catalog's (compliance.accommodations), checked at the door.
    ALTER TABLE fairhousing.request ENABLE ROW LEVEL SECURITY;
    CREATE POLICY request_team ON fairhousing.request TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY request_own ON fairhousing.request FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));
    CREATE POLICY request_own_insert ON fairhousing.request FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party()) AND channel = 'portal'
                    AND status = 'open' AND agreement_id IN (SELECT h.agreement_id
                    FROM agreement.my_homes() h));
    CREATE POLICY request_writer ON fairhousing.request TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE fairhousing.request_event ENABLE ROW LEVEL SECURITY;
    CREATE POLICY request_event_team ON fairhousing.request_event TO upp_app
        USING (EXISTS (SELECT 1 FROM fairhousing.request r WHERE r.id = request_id
               AND r.property_id = ANY ((SELECT governance.team_entities())::uuid[])))
        WITH CHECK (EXISTS (SELECT 1 FROM fairhousing.request r WHERE r.id = request_id
               AND r.property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY request_event_own_insert ON fairhousing.request_event FOR INSERT TO upp_app
        WITH CHECK (kind = 'received' AND EXISTS (SELECT 1 FROM fairhousing.request r
               WHERE r.id = request_id AND r.party_id = (SELECT governance.actor_party())));
    CREATE POLICY request_event_writer ON fairhousing.request_event TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE fairhousing.animal ENABLE ROW LEVEL SECURITY;
    CREATE POLICY animal_team ON fairhousing.animal TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY animal_own ON fairhousing.animal FOR SELECT TO upp_app
        USING (agreement_id IN (SELECT h.agreement_id FROM agreement.my_homes() h));
    CREATE POLICY animal_writer ON fairhousing.animal TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    for table in (
        "age_verification",
        "property_policy",
        "training",
        "screening_criteria",
        "wording_check",
    ):
        key = "property_id"
        op.execute(
            f"""
    ALTER TABLE fairhousing.{table} ENABLE ROW LEVEL SECURITY;
    CREATE POLICY {table}_team ON fairhousing.{table} TO upp_app
        USING ({key} = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK ({key} = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY {table}_writer ON fairhousing.{table} TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
        )
    # Sealed person facts (Ara's ruling, 2026-12-09) -------------------------------------------
    # Date of birth, SSI payment and primary language, carried from Rent Manager, are kept
    # sealed in the vault, readable only by upp_vault: never by leasing, screening, pricing or
    # messaging. Every sealing and opening is logged with its reason.
    op.execute(
        r"""
    CREATE TABLE vault.person_fact (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id      uuid NOT NULL,
        fact          text NOT NULL
                      CHECK (fact IN ('date_of_birth', 'ssi_payment', 'primary_language')),
        sealed_value  bytea NOT NULL CHECK (substring(sealed_value FROM 1 FOR 4) = 'UPE1'::bytea),
        source        text NOT NULL CHECK (btrim(source) <> ''),
        sealed_at     timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX person_fact_party ON vault.person_fact (party_id, fact, sealed_at);
    COMMENT ON TABLE vault.person_fact IS
        'Protected-class facts carried from the legacy system, sealed under the vault key ring '
        'and readable only by upp_vault. No leasing, screening, pricing or messaging decision '
        'reads them (decision 0053).';
    CREATE TRIGGER person_fact_append_only BEFORE UPDATE OR DELETE ON vault.person_fact
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE vault.person_fact_event (
        id        uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        fact_id   uuid NOT NULL REFERENCES vault.person_fact (id),
        action    text NOT NULL CHECK (action IN ('sealed', 'opened')),
        reason    text NOT NULL CHECK (btrim(reason) <> ''),
        at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        by        text DEFAULT governance.current_actor()
    );
    CREATE TRIGGER person_fact_event_append_only BEFORE UPDATE OR DELETE
        ON vault.person_fact_event FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT, INSERT ON vault.person_fact, vault.person_fact_event TO upp_vault;
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    for key in ("compliance.fair_housing", "compliance.accommodations", "compliance.intake"):
        grant_new_feature(conn, key)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
