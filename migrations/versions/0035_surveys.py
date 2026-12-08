"""Resident and guest surveys (decision 0039).

A survey belongs to one property and is built from questions. Each question is one of five
kinds: likely to recommend (0 to 10), a rating (1 to 5), a yes or no that confirms
satisfaction, a choice, or the person's own words. A question may name the Standard it asks
about and the Emotional Signature its answers are evidence for. Signatures are never scored
(D02 §21: "These are not survey items"); answers are read as evidence beside the other
evidence the Quarterly Review weighs.

A draft is edited freely. Once published its questions never change; a revision is a new
draft that replaces it when published. One survey of each triggered kind is live at a
property at a time.

An invitation is one person's link to one survey for one reason (a move-in, a resolved
service request, a renewal, a quarter), recorded once. The link carries a random token;
only its SHA-256 is kept. A response and its answers are recorded once and never change.

Recording a response opens follow-ups in the same transaction: a recovery follow-up when an
answer falls below the standard, owed within 24 hours (D13 §03, step 5), and, when the
person is plainly delighted and nothing is unresolved, a note for the team member who took
care of them to invite a review in person or by phone. The invitation to review is never
sent by the platform (D04 §15).

Surveys also become a purpose a person can opt out of, by channel, in the consent ledger.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-08
"""

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Surveys are a purpose of their own, so a person can opt out of them by channel.
    ALTER TABLE comms.message DROP CONSTRAINT message_purpose_check;
    ALTER TABLE comms.message ADD CONSTRAINT message_purpose_check
        CHECK (purpose IN ('account', 'community', 'legal', 'survey'));
    ALTER TABLE comms.broadcast DROP CONSTRAINT broadcast_purpose_check;
    ALTER TABLE comms.broadcast ADD CONSTRAINT broadcast_purpose_check
        CHECK (purpose IN ('account', 'community', 'legal', 'survey'));

    CREATE SCHEMA survey;
    GRANT USAGE ON SCHEMA survey TO upp_app;

    CREATE TABLE survey.survey (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        kind          text NOT NULL CHECK (kind IN ('move_in', 'service', 'renewal', 'pulse',
                          'annual', 'stay', 'custom')),
        audience      text NOT NULL DEFAULT 'resident' CHECK (audience IN ('resident', 'guest')),
        name          text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 120),
        intro         text CHECK (intro IS NULL OR length(intro) <= 600),
        status        text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'live',
                          'retired')),
        revises       uuid REFERENCES survey.survey (id),
        published_at  timestamptz,
        retired_at    timestamptz,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor(),
        CHECK ((kind = 'stay') = (audience = 'guest')),
        CHECK ((status = 'draft') = (published_at IS NULL)),
        CHECK ((status = 'retired') = (retired_at IS NOT NULL))
    );
    CREATE UNIQUE INDEX survey_one_live ON survey.survey (property_id, kind)
        WHERE status = 'live' AND kind <> 'custom';
    CREATE INDEX survey_property ON survey.survey (property_id, status);

    -- A survey moves draft -> live -> retired, never back, and keeps its property and kind.
    CREATE FUNCTION survey.survey_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.status <> 'draft' OR EXISTS (
                SELECT 1 FROM survey.invitation WHERE survey_id = OLD.id) THEN
                RAISE EXCEPTION 'A published survey is retired, never deleted.';
            END IF;
            RETURN OLD;
        END IF;
        IF (NEW.property_id, NEW.kind, NEW.audience, NEW.revises, NEW.created_at)
           IS DISTINCT FROM (OLD.property_id, OLD.kind, OLD.audience, OLD.revises,
                             OLD.created_at) THEN
            RAISE EXCEPTION 'A survey keeps its property and kind.';
        END IF;
        IF OLD.status <> 'draft' AND (NEW.name, NEW.intro) IS DISTINCT FROM (OLD.name, OLD.intro)
        THEN
            RAISE EXCEPTION 'A published survey''s words never change. Revise it instead.';
        END IF;
        IF NEW.status <> OLD.status AND NOT (OLD.status, NEW.status) IN (
            ('draft', 'live'), ('live', 'retired')) THEN
            RAISE EXCEPTION 'A survey cannot move from % to %.', OLD.status, NEW.status;
        END IF;
        RETURN NEW;
    END $$;

    CREATE TABLE survey.question (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        survey_id    uuid NOT NULL REFERENCES survey.survey (id) ON DELETE CASCADE,
        position     smallint NOT NULL CHECK (position BETWEEN 1 AND 40),
        kind         text NOT NULL CHECK (kind IN ('nps', 'csat', 'confirm', 'choice', 'text')),
        prompt       text NOT NULL CHECK (btrim(prompt) <> '' AND length(prompt) <= 300),
        hint         text CHECK (hint IS NULL OR length(hint) <= 300),
        choices      text[] CHECK (choices IS NULL OR cardinality(choices) BETWEEN 2 AND 8),
        required     boolean NOT NULL DEFAULT true,
        standard     smallint CHECK (standard BETWEEN 1 AND 7),
        signature    text CHECK (signature IN ('home', 'know_me', 'trust', 'clock', 'alive')),
        CHECK ((kind = 'choice') = (choices IS NOT NULL)),
        UNIQUE (survey_id, position) DEFERRABLE INITIALLY DEFERRED
    );
    CREATE UNIQUE INDEX question_one_nps ON survey.question (survey_id) WHERE kind = 'nps';

    -- Questions change only while their survey is a draft.
    CREATE FUNCTION survey.question_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        st text;
    BEGIN
        SELECT status INTO st FROM survey.survey
         WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.survey_id ELSE NEW.survey_id END;
        IF st IS DISTINCT FROM 'draft' AND st IS NOT NULL THEN
            RAISE EXCEPTION 'A published survey''s questions never change. Revise it instead.';
        END IF;
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END $$;

    CREATE TABLE survey.invitation (
        id              uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        survey_id       uuid NOT NULL REFERENCES survey.survey (id),
        property_id     uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id    uuid REFERENCES agreement.agreement (id),
        party_id        uuid NOT NULL REFERENCES identity.party (id),
        reason          text NOT NULL CHECK (reason IN ('move_in', 'service', 'renewal',
                            'pulse', 'annual', 'stay', 'manual')),
        subject_key     text NOT NULL CHECK (btrim(subject_key) <> ''),
        subject_id      uuid,
        token_hash      bytea NOT NULL UNIQUE CHECK (length(token_hash) = 32),
        channel         identity.channel CHECK (channel IN ('sms', 'email')),
        message_id      uuid REFERENCES comms.message (id),
        delivery        text NOT NULL CHECK (delivery IN ('logged', 'sent', 'delivered',
                            'failed', 'suppressed', 'portal')),
        delivery_reason text,
        expires_on      date NOT NULL,
        created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by      text DEFAULT governance.current_actor(),
        UNIQUE (party_id, reason, subject_key)
    );
    CREATE INDEX invitation_party ON survey.invitation (party_id, created_at DESC);
    CREATE INDEX invitation_property ON survey.invitation (property_id, created_at DESC);
    CREATE INDEX invitation_agreement ON survey.invitation (agreement_id);

    CREATE TABLE survey.response (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        invitation_id  uuid NOT NULL UNIQUE REFERENCES survey.invitation (id),
        survey_id      uuid NOT NULL REFERENCES survey.survey (id),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id   uuid REFERENCES agreement.agreement (id),
        party_id       uuid NOT NULL REFERENCES identity.party (id),
        via            text NOT NULL CHECK (via IN ('link', 'portal')),
        submitted_at   timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX response_property ON survey.response (property_id, submitted_at DESC);
    CREATE INDEX response_agreement ON survey.response (agreement_id, submitted_at DESC);

    CREATE TABLE survey.answer (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        response_id  uuid NOT NULL REFERENCES survey.response (id),
        question_id  uuid NOT NULL REFERENCES survey.question (id),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        score        smallint CHECK (score BETWEEN 0 AND 10),
        yes          boolean,
        choice       text CHECK (choice IS NULL OR length(choice) <= 120),
        words        text CHECK (words IS NULL OR (btrim(words) <> '' AND length(words) <= 4000)),
        CHECK (num_nonnulls(score, yes, choice, words) = 1),
        UNIQUE (response_id, question_id)
    );

    CREATE TABLE survey.follow_up (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        response_id   uuid NOT NULL REFERENCES survey.response (id),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        agreement_id  uuid REFERENCES agreement.agreement (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        kind          text NOT NULL CHECK (kind IN ('recovery', 'review_invite')),
        reason        text NOT NULL CHECK (btrim(reason) <> ''),
        for_party     uuid REFERENCES identity.party (id),
        due_at        timestamptz NOT NULL,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        closed_at     timestamptz,
        closed_by     text,
        outcome       text CHECK (outcome IN ('resolved', 'reached', 'not_reached', 'invited',
                          'not_now')),
        note          text CHECK (note IS NULL OR length(note) <= 2000),
        CHECK ((closed_at IS NULL) = (outcome IS NULL)),
        CHECK (outcome IS NULL OR (kind = 'recovery') = (outcome IN ('resolved', 'reached',
                                                                      'not_reached'))),
        UNIQUE (response_id, kind)
    );
    CREATE INDEX follow_up_open ON survey.follow_up (property_id, due_at) WHERE closed_at IS NULL;

    -- A follow-up is opened by the response and closed once, with its outcome.
    CREATE FUNCTION survey.follow_up_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'A follow-up is closed, never deleted.';
        END IF;
        IF OLD.closed_at IS NOT NULL THEN
            RAISE EXCEPTION 'This follow-up is already closed.';
        END IF;
        IF (NEW.response_id, NEW.property_id, NEW.agreement_id, NEW.party_id, NEW.kind,
            NEW.reason, NEW.for_party, NEW.due_at, NEW.created_at)
           IS DISTINCT FROM (OLD.response_id, OLD.property_id, OLD.agreement_id, OLD.party_id,
                             OLD.kind, OLD.reason, OLD.for_party, OLD.due_at, OLD.created_at)
        THEN
            RAISE EXCEPTION 'A follow-up only closes.';
        END IF;
        RETURN NEW;
    END $$;

    CREATE TRIGGER survey_change BEFORE UPDATE OR DELETE ON survey.survey
        FOR EACH ROW EXECUTE FUNCTION survey.survey_change();
    CREATE TRIGGER question_change BEFORE INSERT OR UPDATE OR DELETE ON survey.question
        FOR EACH ROW EXECUTE FUNCTION survey.question_change();
    CREATE TRIGGER invitation_append_only BEFORE UPDATE OR DELETE ON survey.invitation
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER response_append_only BEFORE UPDATE OR DELETE ON survey.response
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER answer_append_only BEFORE UPDATE OR DELETE ON survey.answer
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER follow_up_change BEFORE UPDATE OR DELETE ON survey.follow_up
        FOR EACH ROW EXECUTE FUNCTION survey.follow_up_change();
    CREATE TRIGGER survey_audit AFTER INSERT OR UPDATE ON survey.survey
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER invitation_audit AFTER INSERT ON survey.invitation
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER response_audit AFTER INSERT ON survey.response
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER follow_up_audit AFTER INSERT OR UPDATE ON survey.follow_up
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- Recording a response --------------------------------------------------------------

    -- The answers arrive as {question id: value}. Every value is checked against its
    -- question; a required question left blank refuses the whole response. Then the
    -- follow-ups the answers call for are opened. p_at, for the demonstration and for
    -- answers taken on paper, dates the response; it is not open to the doors.
    CREATE FUNCTION survey.record(p_invitation uuid, p_answers jsonb, p_via text,
                                  p_at timestamptz DEFAULT NULL)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        inv survey.invitation;
        q survey.question;
        raw text;
        n integer;
        rid uuid;
        v_at timestamptz := coalesce(p_at, clock_timestamp());
        low text[] := '{}';
        nps smallint;
        ratings integer := 0;
        top_ratings integer := 0;
        confirms integer := 0;
        yeses integer := 0;
        helper uuid;
        unresolved boolean;
    BEGIN
        SELECT * INTO inv FROM survey.invitation WHERE id = p_invitation;
        IF inv.id IS NULL THEN
            RAISE EXCEPTION 'survey_unknown' USING ERRCODE = 'no_data_found';
        END IF;
        IF EXISTS (SELECT 1 FROM survey.response WHERE invitation_id = inv.id) THEN
            RAISE EXCEPTION 'survey_answered' USING ERRCODE = 'unique_violation';
        END IF;
        IF inv.expires_on < (v_at AT TIME ZONE
                             service.property_time_zone(inv.property_id))::date THEN
            RAISE EXCEPTION 'survey_expired' USING ERRCODE = 'check_violation';
        END IF;
        INSERT INTO survey.response (invitation_id, survey_id, property_id, agreement_id,
                                     party_id, via, submitted_at)
        VALUES (inv.id, inv.survey_id, inv.property_id, inv.agreement_id, inv.party_id, p_via,
                v_at)
        RETURNING id INTO rid;

        FOR q IN SELECT * FROM survey.question WHERE survey_id = inv.survey_id
                  ORDER BY position LOOP
            raw := nullif(btrim(coalesce(p_answers ->> q.id::text, '')), '');
            IF raw IS NULL THEN
                IF q.required THEN
                    RAISE EXCEPTION 'survey_incomplete' USING ERRCODE = 'check_violation';
                END IF;
                CONTINUE;
            END IF;
            IF q.kind IN ('nps', 'csat') THEN
                IF raw !~ '^[0-9]{1,2}$' THEN
                    RAISE EXCEPTION 'survey_invalid' USING ERRCODE = 'check_violation';
                END IF;
                n := raw::integer;
                IF (q.kind = 'nps' AND n > 10) OR (q.kind = 'csat' AND (n < 1 OR n > 5)) THEN
                    RAISE EXCEPTION 'survey_invalid' USING ERRCODE = 'check_violation';
                END IF;
                INSERT INTO survey.answer (response_id, question_id, property_id, party_id,
                                           score)
                VALUES (rid, q.id, inv.property_id, inv.party_id, n);
                IF q.kind = 'nps' THEN
                    nps := n;
                    IF n <= 6 THEN
                        low := low || format('%s %s of 10', q.prompt, n);
                    END IF;
                ELSE
                    ratings := ratings + 1;
                    IF n = 5 THEN top_ratings := top_ratings + 1; END IF;
                    IF n <= 2 THEN
                        low := low || format('%s %s of 5', q.prompt, n);
                    END IF;
                END IF;
            ELSIF q.kind = 'confirm' THEN
                IF raw NOT IN ('yes', 'no') THEN
                    RAISE EXCEPTION 'survey_invalid' USING ERRCODE = 'check_violation';
                END IF;
                INSERT INTO survey.answer (response_id, question_id, property_id, party_id, yes)
                VALUES (rid, q.id, inv.property_id, inv.party_id, raw = 'yes');
                confirms := confirms + 1;
                IF raw = 'yes' THEN
                    yeses := yeses + 1;
                ELSE
                    low := low || format('%s No', q.prompt);
                END IF;
            ELSIF q.kind = 'choice' THEN
                IF NOT raw = ANY (q.choices) THEN
                    RAISE EXCEPTION 'survey_invalid' USING ERRCODE = 'check_violation';
                END IF;
                INSERT INTO survey.answer (response_id, question_id, property_id, party_id,
                                           choice)
                VALUES (rid, q.id, inv.property_id, inv.party_id, raw);
            ELSE
                INSERT INTO survey.answer (response_id, question_id, property_id, party_id,
                                           words)
                VALUES (rid, q.id, inv.property_id, inv.party_id, left(raw, 4000));
            END IF;
        END LOOP;

        -- The team member who took care of them, for a service request.
        IF inv.reason = 'service' AND inv.subject_id IS NOT NULL THEN
            SELECT assigned_to INTO helper FROM service.service_issue WHERE id = inv.subject_id;
        END IF;

        IF cardinality(low) > 0 THEN
            -- Below the standard: the General Manager owns it, within 24 hours.
            INSERT INTO survey.follow_up (response_id, property_id, agreement_id, party_id,
                                          kind, reason, for_party, due_at, created_at)
            VALUES (rid, inv.property_id, inv.agreement_id, inv.party_id, 'recovery',
                    array_to_string(low, '; '), helper, v_at + interval '24 hours', v_at);
        ELSIF (nps IS NOT NULL AND nps >= 9)
              OR (nps IS NULL AND ratings + confirms > 0 AND top_ratings = ratings
                  AND yeses = confirms) THEN
            -- Delighted. Never while anything is unresolved (D03 §14).
            unresolved := inv.agreement_id IS NOT NULL AND (
                EXISTS (SELECT 1 FROM service.service_issue i
                         WHERE i.agreement_id = inv.agreement_id
                           AND i.status IN ('open', 'responded'))
                OR EXISTS (SELECT 1 FROM survey.follow_up f
                            WHERE f.agreement_id = inv.agreement_id AND f.kind = 'recovery'
                              AND f.closed_at IS NULL));
            IF NOT unresolved THEN
                INSERT INTO survey.follow_up (response_id, property_id, agreement_id, party_id,
                                              kind, reason, for_party, due_at, created_at)
                VALUES (rid, inv.property_id, inv.agreement_id, inv.party_id, 'review_invite',
                        CASE WHEN nps IS NOT NULL
                             THEN format('Likely to recommend: %s of 10', nps)
                             ELSE 'Every answer at the top of the scale' END,
                        helper, v_at + interval '7 days', v_at);
            END IF;
        END IF;
        RETURN rid;
    END $$;
    REVOKE ALL ON FUNCTION survey.record(uuid, jsonb, text, timestamptz) FROM PUBLIC;

    -- The survey behind a link, for the page that has no sign-in: only what that page
    -- shows, found by the hash of the link's token.
    CREATE FUNCTION survey.open_link(p_hash bytea) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT jsonb_build_object(
            'invitation_id', i.id,
            'name', s.name,
            'intro', s.intro,
            'community', coalesce(e.display_name, e.legal_name),
            'given_name', coalesce(p.preferred_name, p.given_name),
            'expires_on', i.expires_on,
            'expired', i.expires_on < (now() AT TIME ZONE pp.time_zone)::date,
            'answered', EXISTS (SELECT 1 FROM survey.response r WHERE r.invitation_id = i.id),
            'questions', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                    'id', q.id, 'kind', q.kind, 'prompt', q.prompt, 'hint', q.hint,
                    'choices', q.choices, 'required', q.required) ORDER BY q.position), '[]')
                FROM survey.question q WHERE q.survey_id = s.id))
          FROM survey.invitation i
          JOIN survey.survey s ON s.id = i.survey_id
          JOIN entity.entity e ON e.id = i.property_id
          JOIN inventory.property_profile pp ON pp.entity_id = i.property_id
          JOIN identity.party p ON p.id = i.party_id
         WHERE i.token_hash = p_hash
    $$;

    CREATE FUNCTION survey.submit_link(p_hash bytea, p_answers jsonb) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        inv uuid;
    BEGIN
        SELECT id INTO inv FROM survey.invitation WHERE token_hash = p_hash;
        IF inv IS NULL THEN
            RAISE EXCEPTION 'survey_unknown' USING ERRCODE = 'no_data_found';
        END IF;
        RETURN survey.record(inv, p_answers, 'link');
    END $$;

    -- A resident answering in the portal: only their own invitation.
    CREATE FUNCTION survey.submit_mine(p_invitation uuid, p_answers jsonb) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM survey.invitation WHERE id = p_invitation
                        AND party_id = governance.actor_party()) THEN
            RAISE EXCEPTION 'survey_unknown' USING ERRCODE = 'no_data_found';
        END IF;
        RETURN survey.record(p_invitation, p_answers, 'portal');
    END $$;

    REVOKE ALL ON FUNCTION survey.open_link(bytea), survey.submit_link(bytea, jsonb),
        survey.submit_mine(uuid, jsonb) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION survey.open_link(bytea), survey.submit_link(bytea, jsonb),
        survey.submit_mine(uuid, jsonb) TO upp_app;

    -- Rights ----------------------------------------------------------------------------

    GRANT SELECT, INSERT, UPDATE, DELETE ON survey.survey, survey.question TO upp_app;
    GRANT SELECT, INSERT ON survey.invitation TO upp_app;
    GRANT SELECT ON survey.response, survey.answer TO upp_app;
    GRANT SELECT, UPDATE ON survey.follow_up TO upp_app;

    ALTER TABLE survey.survey ENABLE ROW LEVEL SECURITY;
    CREATE POLICY survey_team ON survey.survey TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY survey_mine ON survey.survey FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM survey.invitation i WHERE i.survey_id = survey.id
                        AND i.party_id = (SELECT governance.actor_party())));

    ALTER TABLE survey.question ENABLE ROW LEVEL SECURITY;
    CREATE POLICY question_team ON survey.question TO upp_app
        USING (EXISTS (SELECT 1 FROM survey.survey s WHERE s.id = question.survey_id))
        WITH CHECK (EXISTS (SELECT 1 FROM survey.survey s WHERE s.id = question.survey_id
                    AND s.property_id = ANY ((SELECT governance.team_entities())::uuid[])));

    ALTER TABLE survey.invitation ENABLE ROW LEVEL SECURITY;
    CREATE POLICY invitation_team ON survey.invitation TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY invitation_mine ON survey.invitation FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));

    ALTER TABLE survey.response ENABLE ROW LEVEL SECURITY;
    CREATE POLICY response_team ON survey.response FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY response_mine ON survey.response FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));

    ALTER TABLE survey.answer ENABLE ROW LEVEL SECURITY;
    CREATE POLICY answer_team ON survey.answer FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY answer_mine ON survey.answer FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));

    ALTER TABLE survey.follow_up ENABLE ROW LEVEL SECURITY;
    CREATE POLICY follow_up_team ON survey.follow_up TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
