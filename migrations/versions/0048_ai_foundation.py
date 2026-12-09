"""The AI foundation (decision 0053, AI Strategy v01 PR AI-1).

D16 §03 Question 1: technology gives the team better information and freed time, and never
removes a person from a moment the canon gives to one. Every AI call on the platform goes
through one path, and this schema is its record.

- `ai.feature`: the AI Strategy Register (55 features), each with its autonomy level (L0
  Insight, L1 Draft, L2 Bounded Action, Prohibited), register functions and canon trace.
  Seeded from `upp.ai.register`.
- `ai.switch`: the kill switch, append-only. A row turns one feature on or off at one
  property, at every property (no property) or, with no feature, stops all AI (and lifting
  that stop turns nothing on). Nothing runs until it is switched on, and a Prohibited
  feature can never be.
- `ai.prompt`: the prompt registry, append-only and versioned. Every prompt names the canon
  section it applies (D16 §03 Rule 5).
- `ai.action`: the AI action ledger, append-only and hash-chained. Each call: feature,
  property, prompt version, engine and model, a digest of what was sent (never the text),
  what came back, Register findings, any escalation, tokens and cost.
- `ai.review`: a person's decision on a draft, append-only and one per action: approved as
  written, edited, or discarded. AI proposes; a named team member records (D24 §11).

Revision ID: 0048
Revises: 0047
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
    CREATE SCHEMA ai;
    GRANT USAGE ON SCHEMA ai TO upp_app, upp_ledger_writer;

    CREATE TABLE ai.feature (
        code        text PRIMARY KEY CHECK (code ~ '^A[0-9]{2}$'),
        name        text NOT NULL,
        module      text NOT NULL,
        level       text NOT NULL CHECK (level IN ('L0', 'L1', 'L2', 'prohibited')),
        functions   text NOT NULL,
        canon       text NOT NULL,
        pr          text NOT NULL
    );

    CREATE TABLE ai.switch (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        feature_code  text REFERENCES ai.feature (code),
        property_id   uuid REFERENCES entity.entity (id),
        state         text NOT NULL CHECK (state IN ('on', 'off')),
        reason        text NOT NULL CHECK (btrim(reason) <> ''),
        set_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        set_by        text DEFAULT governance.current_actor()
    );
    COMMENT ON COLUMN ai.switch.feature_code IS
        'NULL = all AI. Off stops every feature; on lifts that stop and turns nothing on.';
    CREATE INDEX switch_latest ON ai.switch (feature_code, property_id, set_at DESC);

    CREATE FUNCTION ai.switch_check() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.state = 'on' AND EXISTS (SELECT 1 FROM ai.feature
               WHERE code = NEW.feature_code AND level = 'prohibited') THEN
            RAISE EXCEPTION 'A Prohibited AI feature is never switched on.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER switch_check BEFORE INSERT ON ai.switch
        FOR EACH ROW EXECUTE FUNCTION ai.switch_check();
    CREATE TRIGGER switch_append_only BEFORE UPDATE OR DELETE ON ai.switch
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- The latest word for each (feature, property), (feature, every property) and (all AI).
    CREATE VIEW ai.switch_now WITH (security_invoker = true) AS
        SELECT DISTINCT ON (feature_code, property_id)
               feature_code, property_id, state, reason, set_at, set_by
          FROM ai.switch
         ORDER BY feature_code, property_id, set_at DESC, id DESC;

    -- On only when all AI is not stopped, the feature is not off at every property, and the
    -- property's own word (or, failing one, the every-property word) is on.
    CREATE FUNCTION ai.is_on(p_feature text, p_property uuid) RETURNS boolean
    LANGUAGE sql STABLE AS $$
        SELECT NOT EXISTS (SELECT 1 FROM ai.switch_now
                            WHERE feature_code IS NULL AND state = 'off'
                              AND (property_id IS NULL OR property_id = p_property))
           AND NOT EXISTS (SELECT 1 FROM ai.feature WHERE code = p_feature
                            AND level = 'prohibited')
           AND coalesce(
                 (SELECT state = 'on' FROM ai.switch_now
                   WHERE feature_code = p_feature AND property_id = p_property),
                 (SELECT state = 'on' FROM ai.switch_now
                   WHERE feature_code = p_feature AND property_id IS NULL),
                 false)
           AND coalesce((SELECT state = 'on' FROM ai.switch_now
                          WHERE feature_code = p_feature AND property_id IS NULL), true)
    $$;

    CREATE TABLE ai.prompt (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        feature_code   text NOT NULL REFERENCES ai.feature (code),
        version        integer NOT NULL CHECK (version > 0),
        canon_section  text NOT NULL CHECK (btrim(canon_section) <> ''),
        system_text    text NOT NULL CHECK (btrim(system_text) <> ''),
        created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by     text DEFAULT governance.current_actor(),
        UNIQUE (feature_code, version)
    );
    CREATE TRIGGER prompt_append_only BEFORE UPDATE OR DELETE ON ai.prompt
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE ai.action (
        id                uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        seq               bigint NOT NULL UNIQUE,
        feature_code      text NOT NULL REFERENCES ai.feature (code),
        property_id       uuid NOT NULL REFERENCES entity.entity (id),
        prompt_id         uuid REFERENCES ai.prompt (id),
        subject_kind      text,
        subject_id        uuid,
        engine            text NOT NULL,
        model             text NOT NULL,
        input_digest      text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
        output_text       text,
        register_findings text[] NOT NULL DEFAULT '{}',
        escalation        text,
        status            text NOT NULL CHECK (status IN ('drafted', 'escalated', 'refused',
                              'failed')),
        tokens_in         integer NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
        tokens_out        integer NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
        cost_usd          numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
        created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by        text DEFAULT governance.current_actor(),
        prev_digest       text NOT NULL,
        digest            text NOT NULL,
        CHECK (status <> 'drafted' OR output_text IS NOT NULL),
        CHECK (status <> 'escalated' OR escalation IS NOT NULL)
    );
    CREATE INDEX action_property ON ai.action (property_id, created_at DESC);
    CREATE INDEX action_subject ON ai.action (subject_kind, subject_id);

    -- Every column that says what happened, NULLs made explicit.
    CREATE FUNCTION ai.action_text(a ai.action) RETURNS text
    LANGUAGE sql IMMUTABLE AS $$
        SELECT format('%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s',
            a.id, a.seq, a.feature_code, a.property_id, coalesce(a.prompt_id::text, '-'),
            coalesce(a.subject_kind, '-'), coalesce(a.subject_id::text, '-'), a.engine,
            a.model, a.input_digest, coalesce(a.output_text, '-'),
            array_to_string(a.register_findings, ','), coalesce(a.escalation, '-'),
            a.status, a.tokens_in || '/' || a.tokens_out || '/' || a.cost_usd,
            to_char(a.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
            coalesce(a.created_by, '-'))
    $$;

    -- Appends are serialised so the chain has one order; each row carries the digest of
    -- the row before it.
    CREATE FUNCTION ai.action_chain() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = ai, pg_temp AS $$
    DECLARE
        last_seq    bigint;
        last_digest text;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('upp.ai.action'));
        SELECT seq, digest INTO last_seq, last_digest
          FROM ai.action ORDER BY seq DESC LIMIT 1;
        NEW.seq := coalesce(last_seq, 0) + 1;
        NEW.prev_digest := coalesce(last_digest, 'GENESIS');
        NEW.created_at := clock_timestamp();
        NEW.digest := encode(sha256(convert_to(NEW.prev_digest || '|' ||
                      ai.action_text(NEW), 'UTF8')), 'hex');
        RETURN NEW;
    END $$;
    CREATE TRIGGER action_chain BEFORE INSERT ON ai.action
        FOR EACH ROW EXECUTE FUNCTION ai.action_chain();
    CREATE TRIGGER action_append_only BEFORE UPDATE OR DELETE ON ai.action
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- The first row whose digest does not follow from the one before, or none.
    CREATE FUNCTION ai.verify_chain() RETURNS bigint
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ai, pg_temp AS $$
        SELECT min(a.seq) FROM (
            SELECT x.seq, x.prev_digest, x.digest, ai.action_text(x) AS body,
                   lag(x.digest, 1, 'GENESIS') OVER (ORDER BY x.seq) AS want_prev
              FROM ai.action x) a
         WHERE a.prev_digest <> a.want_prev
            OR a.digest <> encode(sha256(convert_to(a.prev_digest || '|' || a.body,
                                                    'UTF8')), 'hex')
    $$;

    CREATE TABLE ai.review (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        action_id    uuid NOT NULL UNIQUE REFERENCES ai.action (id),
        decision     text NOT NULL CHECK (decision IN ('approved', 'edited', 'discarded')),
        final_text   text,
        note         text,
        reviewed_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        reviewed_by  text NOT NULL DEFAULT governance.current_actor(),
        CHECK ((decision = 'discarded') = (final_text IS NULL))
    );
    CREATE FUNCTION ai.review_check() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM ai.action WHERE id = NEW.action_id
                        AND status = 'drafted') THEN
            RAISE EXCEPTION 'Only a draft is reviewed.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER review_check BEFORE INSERT ON ai.review
        FOR EACH ROW EXECUTE FUNCTION ai.review_check();
    CREATE TRIGGER review_append_only BEFORE UPDATE OR DELETE ON ai.review
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT ON ai.feature, ai.switch_now TO upp_app, upp_ledger_writer;
    GRANT SELECT, INSERT ON ai.switch, ai.prompt, ai.action, ai.review TO upp_app;
    GRANT SELECT ON ai.switch, ai.prompt, ai.action, ai.review TO upp_ledger_writer;
    GRANT EXECUTE ON FUNCTION ai.is_on(text, uuid), ai.verify_chain() TO upp_app;

    ALTER TABLE ai.switch ENABLE ROW LEVEL SECURITY;
    CREATE POLICY switch_team ON ai.switch TO upp_app
        USING (property_id IS NULL
               OR property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id IS NULL
               OR property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY switch_writer ON ai.switch TO upp_ledger_writer USING (true);

    ALTER TABLE ai.action ENABLE ROW LEVEL SECURITY;
    CREATE POLICY action_team ON ai.action TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY action_writer ON ai.action TO upp_ledger_writer USING (true);

    ALTER TABLE ai.review ENABLE ROW LEVEL SECURITY;
    CREATE POLICY review_team ON ai.review TO upp_app
        USING (EXISTS (SELECT 1 FROM ai.action a WHERE a.id = review.action_id))
        WITH CHECK (EXISTS (SELECT 1 FROM ai.action a WHERE a.id = review.action_id));
    CREATE POLICY review_writer ON ai.review TO upp_ledger_writer USING (true);
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog
    from upp.ai.register import sync_register

    conn = op.get_bind()
    sync_register(conn)
    sync_catalog(conn)
    grant_new_feature(conn, "ai.review")
    grant_new_feature(conn, "admin.ai")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
