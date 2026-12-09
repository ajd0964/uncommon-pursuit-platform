"""Every phone call recorded and transcribed, on the record of the person called (decision 0052).

- `comms.line`: the community's phone numbers. A call to one is answered by the platform,
  which plays the recording notice and rings the office (or takes a message).
- `comms.call`: what was in force when a call through the platform began: the property's
  jurisdiction, whether its law asks every party's consent, and the exact notice played.
  The notice is played on every call in every state; the rule is kept so the record shows
  which law the call was made under.
- `comms.call_stop`: a caller asked us to stop recording, and when.
- `comms.call_recording`: the audio, kept as recorded (from the provider, or uploaded for a
  call made off the platform). `comms.call_transcript`: its words, by the engine or typed by
  a team member; append-only, the latest is shown, so what was said and what was understood
  are both on the record.
- `comms.call_filing`: a call from a number we did not know, filed afterwards on a
  resident's, vendor's or prospect's record. Append-only; the latest filing stands.
- `governance.jurisdiction_rule` topic `call.recording_consent`: federal one-party consent and
  the states whose law asks all parties (secondary source, inferred, counsel review pending).

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-08
"""

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

SOURCE = "https://justia.com/50-state-surveys/recording-phone-calls-and-conversations"

# (jurisdiction, statute, rule text, all parties?) read 2026-12-08 from the Justia 50-state
# survey; confidence inferred until each statute is read at its source.
RULES = (
    ("US", "18 U.S.C. § 2511(2)(d)", "A party to a call may record it (one-party consent).", False),
    ("US-CA", "Cal. Penal Code §§ 632, 632.7", "Every party must consent to recording.", True),
    (
        "US-CT",
        "Conn. Gen. Stat. § 52-570d",
        "Every party must consent to recording a private call (civil liability).",
        True,
    ),
    (
        "US-DE",
        "11 Del. C. § 1335",
        "Arguably every party must consent; a federal court read it as one-party. Treated as "
        "all-party.",
        True,
    ),
    ("US-FL", "Fla. Stat. § 934.03", "Every party must consent to recording.", True),
    (
        "US-IL",
        "720 ILCS 5/14-2",
        "Every party must consent to recording a private conversation.",
        True,
    ),
    (
        "US-MD",
        "Md. Code, Cts. & Jud. Proc. § 10-402",
        "Every party must consent to recording.",
        True,
    ),
    ("US-MA", "Mass. Gen. Laws ch. 272, § 99", "Every party must consent to recording.", True),
    (
        "US-MI",
        "MCL 750.539c; Sullivan v. Gray, 117 Mich. App. 476 (1982)",
        "The statute reads all-party; the Court of Appeals lets a participant record. The "
        "Michigan Supreme Court has not decided it. Treated as all-party.",
        True,
    ),
    ("US-MT", "Mont. Code Ann. § 45-8-213", "Every party must know of the recording.", True),
    ("US-NV", "NRS 200.620", "Every party must consent to recording a telephone call.", True),
    ("US-NH", "N.H. Rev. Stat. § 570-A:2", "Every party must consent to recording.", True),
    ("US-PA", "18 Pa.C.S. §§ 5703, 5704", "Every party must consent to recording.", True),
    ("US-WA", "RCW 9.73.030", "Every party must consent to recording a private call.", True),
)


def _rules_sql() -> str:
    def q(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    rows = []
    for j, cite, words, all_party in RULES:
        value = '{"all_party": %s}' % ("true" if all_party else "false")
        rows.append(
            f"({q(j)}, 'call.recording_consent', '{{}}', {q(words)}, {q(value)}, {q(cite)}, "
            f"{q(SOURCE)}, '2026-12-08', 'inferred', '[1968-01-01,)')"
        )
    return (
        "INSERT INTO governance.jurisdiction_rule (jurisdiction, topic, applies_to, rule_text, "
        "value, source_citation, source_url, verified_on, confidence, effective) VALUES\n"
        + ",\n".join(rows)
        + ";"
    )


def upgrade() -> None:
    op.execute(
        r"""
    -- The community's phone lines ------------------------------------------------------------
    CREATE TABLE comms.line (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        number       text NOT NULL UNIQUE CHECK (number ~ '^\+[1-9][0-9]{7,14}$'),
        label        text NOT NULL CHECK (btrim(label) <> ''),
        forward_to   text CHECK (forward_to IS NULL OR forward_to ~ '^\+[1-9][0-9]{7,14}$'),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE comms.line IS
        'A community phone number. Calls to it are answered by the platform, which plays the '
        'recording notice, then rings forward_to (the office) or takes a message.';
    CREATE TRIGGER line_audit AFTER INSERT OR UPDATE ON comms.line
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- The words played before any recording begins, the same on every call in every state.
    CREATE FUNCTION comms.recording_notice(p_property uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT 'This call with ' || coalesce(e.display_name, e.legal_name)
            || ' is recorded and transcribed so that we both have an accurate '
            || 'record of what we discuss. If you would prefer it not be recorded, just say so.'
          FROM entity.entity e WHERE e.id = p_property
    $$;
    GRANT EXECUTE ON FUNCTION comms.recording_notice(uuid) TO upp_app;

    -- Whether the property's law asks every party's consent (topic call.recording_consent).
    -- A state not in the library falls back to the federal rule.
    CREATE FUNCTION comms.all_party(p_jurisdiction text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT coalesce((
            SELECT (r.value ->> 'all_party')::boolean FROM governance.jurisdiction_rule r
             WHERE r.topic = 'call.recording_consent' AND r.jurisdiction = p_jurisdiction
               AND r.effective @> current_date LIMIT 1), (
            SELECT (r.value ->> 'all_party')::boolean FROM governance.jurisdiction_rule r
             WHERE r.topic = 'call.recording_consent' AND r.jurisdiction = 'US'
               AND r.effective @> current_date LIMIT 1), true)
    $$;
    GRANT EXECUTE ON FUNCTION comms.all_party(text) TO upp_app;

    -- A call through the platform -------------------------------------------------------------
    CREATE TABLE comms.call (
        message_id    uuid PRIMARY KEY REFERENCES comms.message (id),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        jurisdiction  text NOT NULL CHECK (btrim(jurisdiction) <> ''),
        all_party     boolean NOT NULL,
        notice        text NOT NULL CHECK (btrim(notice) <> ''),
        recorded      boolean NOT NULL,
        bridge_to     text,
        line_id       uuid REFERENCES comms.line (id),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE comms.call IS
        'What was in force when a call through the platform began: the jurisdiction, whether '
        'its law asks every party''s consent, and the notice played before recording.';

    CREATE FUNCTION comms.call_is_voice() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM comms.message m WHERE m.id = NEW.message_id
                         AND m.channel = 'voice') THEN
            RAISE EXCEPTION 'only a call carries a recording' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER call_is_voice BEFORE INSERT ON comms.call
        FOR EACH ROW EXECUTE FUNCTION comms.call_is_voice();
    CREATE TRIGGER call_append_only BEFORE UPDATE OR DELETE ON comms.call
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER call_audit AFTER INSERT ON comms.call
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.call_stop (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        message_id  uuid NOT NULL REFERENCES comms.message (id),
        why         text NOT NULL CHECK (btrim(why) <> ''),
        stopped_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        stopped_by  text DEFAULT governance.current_actor()
    );
    CREATE TRIGGER call_stop_is_voice BEFORE INSERT ON comms.call_stop
        FOR EACH ROW EXECUTE FUNCTION comms.call_is_voice();
    CREATE TRIGGER call_stop_append_only BEFORE UPDATE OR DELETE ON comms.call_stop
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER call_stop_audit AFTER INSERT ON comms.call_stop
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.call_recording (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        message_id       uuid NOT NULL REFERENCES comms.message (id),
        media_type       text NOT NULL CHECK (media_type IN ('audio/webm', 'audio/ogg',
                             'audio/mp4', 'audio/mpeg', 'audio/wav', 'audio/x-m4a',
                             'audio/aac')),
        content          bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 200000000),
        seconds          numeric(7, 1) CHECK (seconds IS NULL OR seconds BETWEEN 0 AND 14400),
        source           text NOT NULL CHECK (source IN ('provider', 'upload')),
        provider_id      text UNIQUE,
        recorded_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by      text DEFAULT governance.current_actor(),
        CHECK ((source = 'provider') = (provider_id IS NOT NULL))
    );
    CREATE INDEX call_recording_message ON comms.call_recording (message_id, recorded_at);
    COMMENT ON TABLE comms.call_recording IS
        'A call''s audio, kept exactly as recorded. Never changed, never deleted here; '
        'retention follows the record the call is filed on.';
    CREATE TRIGGER call_recording_is_voice BEFORE INSERT ON comms.call_recording
        FOR EACH ROW EXECUTE FUNCTION comms.call_is_voice();
    CREATE TRIGGER call_recording_append_only BEFORE UPDATE OR DELETE ON comms.call_recording
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER call_recording_audit AFTER INSERT ON comms.call_recording
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.call_transcript (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        recording_id  uuid NOT NULL REFERENCES comms.call_recording (id),
        words         text NOT NULL CHECK (char_length(words) BETWEEN 1 AND 200000),
        kind          text NOT NULL CHECK (kind IN ('machine', 'typed')),
        engine        text CHECK ((kind = 'machine') = (engine IS NOT NULL)),
        language      text,
        by_party      uuid REFERENCES identity.party (id),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by   text DEFAULT governance.current_actor()
    );
    CREATE INDEX call_transcript_recording
        ON comms.call_transcript (recording_id, created_at DESC);
    CREATE TRIGGER call_transcript_append_only BEFORE UPDATE OR DELETE
        ON comms.call_transcript FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER call_transcript_audit AFTER INSERT ON comms.call_transcript
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.call_filing (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        message_id    uuid NOT NULL REFERENCES comms.message (id),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        agreement_id  uuid REFERENCES agreement.agreement (id),
        record_kind   text NOT NULL CHECK (record_kind IN ('resident', 'vendor', 'prospect')),
        filed_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        filed_by      text DEFAULT governance.current_actor(),
        CHECK ((record_kind = 'resident') = (agreement_id IS NOT NULL))
    );
    CREATE INDEX call_filing_message ON comms.call_filing (message_id, filed_at DESC);
    CREATE INDEX call_filing_party ON comms.call_filing (party_id);
    CREATE TRIGGER call_filing_is_voice BEFORE INSERT ON comms.call_filing
        FOR EACH ROW EXECUTE FUNCTION comms.call_is_voice();
    CREATE TRIGGER call_filing_append_only BEFORE UPDATE OR DELETE ON comms.call_filing
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER call_filing_audit AFTER INSERT ON comms.call_filing
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- One row per call, with whose record it is on, its recording and latest transcript.
    CREATE VIEW comms.call_log WITH (security_invoker = true) AS
    SELECT m.id, m.property_id, m.direction, m.status, m.status_reason, m.provider,
           m.provider_id, m.created_at, m.created_by, m.body, m.to_value, m.from_value,
           coalesce(f.party_id, m.party_id) AS party_id,
           coalesce(f.agreement_id, m.agreement_id) AS agreement_id,
           CASE WHEN f.record_kind IS NOT NULL THEN f.record_kind
                WHEN m.agreement_id IS NOT NULL THEN 'resident'
                WHEN EXISTS (SELECT 1 FROM service.vendor v WHERE v.party_id = m.party_id)
                     THEN 'vendor'
                WHEN m.party_id IS NOT NULL THEN 'prospect'
                ELSE NULL END AS record_kind,
           c.message_id IS NOT NULL AS through_platform, c.notice, c.jurisdiction, c.all_party,
           c.recorded AS recording_on,
           (SELECT max(x.stopped_at) FROM comms.call_stop x WHERE x.message_id = m.id)
               AS stopped_at,
           r.id AS recording_id, r.seconds, r.source AS recording_source,
           t.words, t.kind AS transcript_kind, t.engine, t.language,
           t.created_at AS heard_at, t.by_party AS typed_by_party
      FROM comms.message m
      LEFT JOIN comms.call c ON c.message_id = m.id
      LEFT JOIN LATERAL (SELECT * FROM comms.call_filing x WHERE x.message_id = m.id
                          ORDER BY x.filed_at DESC, x.id DESC LIMIT 1) f ON true
      LEFT JOIN LATERAL (SELECT y.id, y.seconds, y.source FROM comms.call_recording y
                          WHERE y.message_id = m.id ORDER BY y.recorded_at DESC, y.id DESC
                          LIMIT 1) r ON true
      LEFT JOIN LATERAL (SELECT * FROM comms.call_transcript z WHERE z.recording_id = r.id
                          ORDER BY z.created_at DESC, z.id DESC LIMIT 1) t ON true
     WHERE m.channel = 'voice' AND m.broadcast_id IS NULL;

    -- An incoming call from the provider's webhook: the line called finds the community, the
    -- number calling finds the person if we know them. Unknown callers are kept (they are
    -- often prospects) and filed afterwards. Returns the call's message id, or NULL for a
    -- number that is not one of ours.
    CREATE FUNCTION comms.receive_call(p_from text, p_to text, p_provider text,
                                       p_provider_id text)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_line comms.line;
        v_party uuid;
        v_agreement uuid;
        v_id uuid;
        v_juris text;
        v_digits text := regexp_replace(coalesce(p_from, ''), '\D', '', 'g');
    BEGIN
        IF p_provider_id IS NOT NULL THEN
            SELECT id INTO v_id FROM comms.message
             WHERE provider = p_provider AND provider_id = p_provider_id;
            IF FOUND THEN
                RETURN v_id;
            END IF;
        END IF;
        SELECT * INTO v_line FROM comms.line
         WHERE right(regexp_replace(number, '\D', '', 'g'), 10)
               = right(regexp_replace(coalesce(p_to, ''), '\D', '', 'g'), 10)
         LIMIT 1;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        IF length(v_digits) >= 10 THEN
            SELECT cp.party_id INTO v_party FROM identity.contact_point cp
             WHERE cp.channel IN ('sms', 'voice') AND cp.retired_at IS NULL
               AND right(regexp_replace(cp.value, '\D', '', 'g'), 10) = right(v_digits, 10)
             ORDER BY cp.created_at DESC LIMIT 1;
            IF v_party IS NULL THEN
                SELECT v.party_id INTO v_party FROM service.vendor v
                 WHERE v.retired_at IS NULL AND v.phone IS NOT NULL
                   AND right(regexp_replace(v.phone, '\D', '', 'g'), 10) = right(v_digits, 10)
                 LIMIT 1;
            END IF;
        END IF;
        IF v_party IS NOT NULL THEN
            SELECT ap.agreement_id INTO v_agreement
              FROM agreement.agreement_party ap
              JOIN agreement.agreement a ON a.id = ap.agreement_id
             WHERE ap.party_id = v_party AND a.property_id = v_line.property_id
               AND a.status IN ('active', 'draft', 'ended')
             ORDER BY (a.status = 'active') DESC, ap.id DESC LIMIT 1;
        END IF;
        SELECT coalesce(pp.jurisdiction, 'US') INTO v_juris FROM entity.entity e
          LEFT JOIN inventory.property_profile pp ON pp.entity_id = e.id
         WHERE e.id = v_line.property_id;
        PERFORM set_config('upp.actor', 'call:' || right(v_digits, 4), true);
        INSERT INTO comms.message (property_id, party_id, agreement_id, channel, direction,
                                   purpose, to_value, from_value, body, status, provider,
                                   provider_id)
        VALUES (v_line.property_id, v_party, v_agreement, 'voice', 'in', 'account', p_to,
                p_from, 'Recorded call', 'received', p_provider, p_provider_id)
        RETURNING id INTO v_id;
        INSERT INTO comms.call (message_id, property_id, jurisdiction, all_party, notice,
                                recorded, bridge_to, line_id)
        VALUES (v_id, v_line.property_id, v_juris, comms.all_party(v_juris),
                comms.recording_notice(v_line.property_id), true, v_line.forward_to,
                v_line.id);
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.receive_call(text, text, text, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.receive_call(text, text, text, text) TO upp_app;

    -- The webhook's view of a call it is answering: the notice to play and where to ring.
    CREATE FUNCTION comms.call_route(p_message uuid)
    RETURNS TABLE (notice text, bridge_to text, stopped boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT c.notice, c.bridge_to,
               EXISTS (SELECT 1 FROM comms.call_stop s WHERE s.message_id = c.message_id)
          FROM comms.call c WHERE c.message_id = p_message
    $$;
    REVOKE ALL ON FUNCTION comms.call_route(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.call_route(uuid) TO upp_app;

    -- A finished recording from the provider, matched to its call by the call's provider id.
    CREATE FUNCTION comms.attach_recording(p_provider text, p_call_id text, p_recording_id text,
                                           p_media_type text, p_content bytea,
                                           p_seconds numeric)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_msg uuid;
        v_id uuid;
    BEGIN
        SELECT id INTO v_id FROM comms.call_recording WHERE provider_id = p_recording_id;
        IF FOUND THEN
            RETURN v_id;
        END IF;
        SELECT id INTO v_msg FROM comms.message
         WHERE provider = p_provider AND provider_id = p_call_id AND channel = 'voice';
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        PERFORM set_config('upp.actor', p_provider, true);
        INSERT INTO comms.call_recording (message_id, media_type, content, seconds, source,
                                          provider_id)
        VALUES (v_msg, p_media_type, p_content, p_seconds, 'provider', p_recording_id)
        RETURNING id INTO v_id;
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.attach_recording(text, text, text, text, bytea, numeric)
        FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.attach_recording(text, text, text, text, bytea, numeric)
        TO upp_app;

    -- The engine's words for a provider recording, written from the webhook.
    CREATE FUNCTION comms.machine_transcript(p_recording uuid, p_words text, p_engine text,
                                             p_language text)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_id uuid;
    BEGIN
        PERFORM set_config('upp.actor', p_engine, true);
        INSERT INTO comms.call_transcript (recording_id, words, kind, engine, language)
        VALUES (p_recording, p_words, 'machine', p_engine, p_language)
        RETURNING id INTO v_id;
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.machine_transcript(uuid, text, text, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.machine_transcript(uuid, text, text, text) TO upp_app;

    -- Rights and row-level security: a call's parts are seen by whoever sees the call.
    GRANT SELECT, INSERT, UPDATE ON comms.line TO upp_app;
    GRANT SELECT, INSERT ON comms.call, comms.call_stop, comms.call_recording,
        comms.call_transcript, comms.call_filing TO upp_app;
    GRANT SELECT ON comms.call_log TO upp_app;
    ALTER TABLE comms.line ENABLE ROW LEVEL SECURITY;
    CREATE POLICY line_team ON comms.line TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.call ENABLE ROW LEVEL SECURITY;
    CREATE POLICY call_team ON comms.call TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.call_stop ENABLE ROW LEVEL SECURITY;
    CREATE POLICY call_stop_team ON comms.call_stop TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id));
    ALTER TABLE comms.call_recording ENABLE ROW LEVEL SECURITY;
    CREATE POLICY call_recording_team ON comms.call_recording TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id));
    ALTER TABLE comms.call_transcript ENABLE ROW LEVEL SECURITY;
    CREATE POLICY call_transcript_team ON comms.call_transcript TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.call_recording r WHERE r.id = recording_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.call_recording r WHERE r.id = recording_id));
    ALTER TABLE comms.call_filing ENABLE ROW LEVEL SECURITY;
    CREATE POLICY call_filing_team ON comms.call_filing TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.message m WHERE m.id = message_id));
    """
    )
    op.execute(_rules_sql())


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
