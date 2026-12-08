"""Polls (decision 0045).

A poll is a survey of one question, sent once to a group the team picks: every household at
a property, the households that owe, one street, listed home sites, or the property's own
team. It is built on the survey engine (decision 0039), so a poll has the same immutable
invitation, response and answer records, the same opt-outs and the same portal and link
pages. What differs:

- a poll is never triggered by an event and is never one of the standard set; any number may
  be open at a property at once;
- it closes on a date the team sets, or earlier when the team closes it;
- it asks an opinion, not how we did, so an answer opens no follow-up and never counts in
  the satisfaction measures;
- results are live, and a person who has answered may see them when the team allows it;
- a household asked by text can answer by replying with the number of its choice;
- a poll sent to households is recorded as a broadcast, so the record of broadcasts shows
  it beside the others, while each person still receives their own link.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-08
"""

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE survey.survey DROP CONSTRAINT survey_kind_check;
    ALTER TABLE survey.survey ADD CONSTRAINT survey_kind_check
        CHECK (kind IN ('move_in', 'service', 'renewal', 'pulse', 'annual', 'stay', 'custom',
                        'poll'));
    ALTER TABLE survey.survey DROP CONSTRAINT survey_audience_check;
    ALTER TABLE survey.survey ADD CONSTRAINT survey_audience_check
        CHECK (audience IN ('resident', 'guest', 'team'));
    ALTER TABLE survey.survey
        ADD COLUMN closes_on      date,
        ADD COLUMN show_results   boolean NOT NULL DEFAULT true,
        ADD COLUMN audience_key   text CHECK (audience_key IS NULL OR btrim(audience_key) <> ''),
        ADD COLUMN audience_label text
            CHECK (audience_label IS NULL OR btrim(audience_label) <> ''),
        ADD COLUMN broadcast_id   uuid REFERENCES comms.broadcast (id),
        ADD CONSTRAINT survey_team_polls CHECK (audience <> 'team' OR kind = 'poll'),
        ADD CONSTRAINT survey_poll_closes CHECK (kind = 'poll' OR closes_on IS NULL),
        ADD CONSTRAINT survey_poll_dated CHECK (kind <> 'poll' OR status = 'draft'
                                                OR closes_on IS NOT NULL);
    DROP INDEX survey.survey_one_live;
    CREATE UNIQUE INDEX survey_one_live ON survey.survey (property_id, kind)
        WHERE status = 'live' AND kind NOT IN ('custom', 'poll');

    -- A published poll may close early, never later than it said.
    CREATE FUNCTION survey.poll_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.kind = 'poll' AND OLD.status <> 'draft' AND (
               NEW.closes_on > OLD.closes_on
               OR (NEW.audience_key, NEW.audience_label, NEW.broadcast_id)
                  IS DISTINCT FROM (OLD.audience_key, OLD.audience_label, OLD.broadcast_id))
        THEN
            RAISE EXCEPTION 'A sent poll keeps who it asked and may only close earlier.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER poll_change BEFORE UPDATE ON survey.survey
        FOR EACH ROW EXECUTE FUNCTION survey.poll_change();

    ALTER TABLE survey.invitation DROP CONSTRAINT invitation_reason_check;
    ALTER TABLE survey.invitation ADD CONSTRAINT invitation_reason_check
        CHECK (reason IN ('move_in', 'service', 'renewal', 'pulse', 'annual', 'stay', 'manual',
                          'poll'));
    ALTER TABLE survey.response DROP CONSTRAINT response_via_check;
    ALTER TABLE survey.response ADD CONSTRAINT response_via_check
        CHECK (via IN ('link', 'portal', 'text'));

    CREATE OR REPLACE FUNCTION survey.record(p_invitation uuid, p_answers jsonb, p_via text,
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
        sv survey.survey;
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
        SELECT * INTO sv FROM survey.survey WHERE id = inv.survey_id;
        -- A poll closes on its date, or when the team closes it early.
        IF sv.kind = 'poll' AND (sv.status = 'retired' OR sv.closes_on < (v_at AT TIME ZONE
                service.property_time_zone(inv.property_id))::date) THEN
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

        -- A poll asks an opinion, not how we did: it opens no follow-up.
        IF sv.kind = 'poll' THEN
            RETURN rid;
        END IF;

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
    -- The page behind a link learns whether it is a poll, and whether the poll is closed.
    CREATE OR REPLACE FUNCTION survey.open_link(p_hash bytea) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT jsonb_build_object(
            'invitation_id', i.id,
            'name', s.name,
            'kind', s.kind,
            'closed', s.status = 'retired',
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

    -- The count of a poll's answers, choice by choice, in the order the poll lists them.
    -- Not granted: reached only through the two functions below, which decide who may see it.
    CREATE FUNCTION survey.poll_tally(p_survey uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT jsonb_build_object(
            'invited', (SELECT count(*) FROM survey.invitation WHERE survey_id = s.id),
            'answered', (SELECT count(*) FROM survey.response WHERE survey_id = s.id),
            'question', q.prompt,
            'choices', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                    'choice', c.label,
                    'n', (SELECT count(*) FROM survey.answer a
                           WHERE a.question_id = q.id
                             AND (a.choice = c.label OR (q.kind = 'confirm'
                                  AND a.yes = (c.label = 'Yes'))))) ORDER BY c.ord), '[]')
                FROM unnest(CASE WHEN q.kind = 'confirm' THEN ARRAY['Yes', 'No']
                                 ELSE q.choices END) WITH ORDINALITY AS c(label, ord)))
          FROM survey.survey s
          JOIN survey.question q ON q.survey_id = s.id AND q.position = 1
         WHERE s.id = p_survey AND s.kind = 'poll'
    $$;
    REVOKE ALL ON FUNCTION survey.poll_tally(uuid) FROM PUBLIC;

    -- For someone signed in: the team at the poll's property always; a person who was asked,
    -- once they have answered and the team shows results.
    CREATE FUNCTION survey.poll_tally_mine(p_survey uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT survey.poll_tally(s.id)
          FROM survey.survey s
         WHERE s.id = p_survey AND s.kind = 'poll'
           AND (s.property_id = ANY (governance.team_entities())
                OR (s.show_results AND EXISTS (
                    SELECT 1 FROM survey.response r
                     WHERE r.survey_id = s.id AND r.party_id = governance.actor_party())))
    $$;

    -- For the page behind a link: only once that link's poll is answered.
    CREATE FUNCTION survey.poll_tally_link(p_hash bytea) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT survey.poll_tally(s.id)
          FROM survey.invitation i
          JOIN survey.survey s ON s.id = i.survey_id
         WHERE i.token_hash = p_hash AND s.kind = 'poll' AND s.show_results
           AND EXISTS (SELECT 1 FROM survey.response r WHERE r.invitation_id = i.id)
    $$;

    -- An answer by text: a reply of one number, from a person whose newest open poll was
    -- sent to them by text. Anything else is left as the ordinary message it already is.
    CREATE FUNCTION survey.answer_by_text(p_message uuid) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        m comms.message;
        inv survey.invitation;
        q survey.question;
        picks text[];
        n integer;
        v text;
    BEGIN
        SELECT * INTO m FROM comms.message WHERE id = p_message;
        IF m.id IS NULL OR m.direction <> 'in' OR m.channel <> 'sms' OR m.party_id IS NULL
           OR btrim(m.body) !~ '^[0-9]{1,2}$' THEN
            RETURN NULL;
        END IF;
        SELECT i.* INTO inv
          FROM survey.invitation i
          JOIN survey.survey s ON s.id = i.survey_id
         WHERE i.party_id = m.party_id AND i.reason = 'poll' AND i.channel = 'sms'
           AND s.status = 'live'
           AND i.expires_on >= (now() AT TIME ZONE
                                service.property_time_zone(i.property_id))::date
           AND NOT EXISTS (SELECT 1 FROM survey.response r WHERE r.invitation_id = i.id)
         ORDER BY i.created_at DESC LIMIT 1;
        IF inv.id IS NULL THEN
            RETURN NULL;
        END IF;
        SELECT * INTO q FROM survey.question WHERE survey_id = inv.survey_id AND position = 1;
        picks := CASE WHEN q.kind = 'confirm' THEN ARRAY['yes', 'no'] ELSE q.choices END;
        n := btrim(m.body)::integer;
        IF picks IS NULL OR n < 1 OR n > cardinality(picks) THEN
            RETURN NULL;
        END IF;
        v := picks[n];
        PERFORM survey.record(inv.id, jsonb_build_object(q.id::text, v), 'text');
        RETURN jsonb_build_object('invitation_id', inv.id, 'choice',
                                  CASE WHEN q.kind = 'confirm' THEN initcap(v) ELSE v END);
    END $$;

    REVOKE ALL ON FUNCTION survey.poll_tally_mine(uuid), survey.poll_tally_link(bytea),
        survey.answer_by_text(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION survey.poll_tally_mine(uuid), survey.poll_tally_link(bytea),
        survey.answer_by_text(uuid) TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
