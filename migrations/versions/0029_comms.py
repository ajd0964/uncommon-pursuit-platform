"""Texts, calls and email with residents, one at a time or many at once (decision 0032).

Every message the team sends or receives (a text, a call, an email) is recorded once in
comms.message, in either direction, with what happened to it: logged (no provider keys set,
so nothing left the platform), sent, delivered, failed, suppressed (the person opted out, or
there is no number or address to use) or received. A broadcast is one message to many
households; each household's copy is its own message row pointing at the broadcast.

Opt-outs are rows in identity.consent (granted = false) by person, purpose and channel.
Messages are allowed unless the person's latest row for that purpose and channel says no.
Notices the lease or the law requires (purpose 'legal') are never suppressed by an opt-out,
except that a text never goes to a number that replied STOP: the carriers block it, and the
notice goes by another method.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-08
"""

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA comms;
    GRANT USAGE ON SCHEMA comms TO upp_app;

    CREATE TABLE comms.broadcast (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        channel        identity.channel NOT NULL CHECK (channel IN ('sms', 'voice', 'email')),
        purpose        text NOT NULL CHECK (purpose IN ('account', 'community', 'legal')),
        audience       text NOT NULL CHECK (btrim(audience) <> ''),
        audience_label text NOT NULL CHECK (btrim(audience_label) <> ''),
        subject        text CHECK (subject IS NULL OR btrim(subject) <> ''),
        body           text NOT NULL CHECK (btrim(body) <> ''),
        created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by     text DEFAULT governance.current_actor(),
        CHECK (channel <> 'email' OR subject IS NOT NULL)
    );
    CREATE INDEX broadcast_property ON comms.broadcast (property_id, created_at DESC);
    CREATE TRIGGER broadcast_append_only BEFORE UPDATE OR DELETE ON comms.broadcast
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER broadcast_audit AFTER INSERT ON comms.broadcast
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.message (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id    uuid NOT NULL REFERENCES entity.entity (id),
        party_id       uuid REFERENCES identity.party (id),
        agreement_id   uuid REFERENCES agreement.agreement (id),
        channel        identity.channel NOT NULL CHECK (channel IN ('sms', 'voice', 'email')),
        direction      text NOT NULL CHECK (direction IN ('out', 'in')),
        purpose        text NOT NULL CHECK (purpose IN ('account', 'community', 'legal')),
        to_value       text,
        from_value     text,
        subject        text,
        body           text NOT NULL CHECK (btrim(body) <> ''),
        status         text NOT NULL CHECK (status IN (
                           'logged', 'sent', 'delivered', 'failed', 'suppressed', 'received')),
        status_reason  text,
        provider       text,
        provider_id    text,
        broadcast_id   uuid REFERENCES comms.broadcast (id),
        created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by     text DEFAULT governance.current_actor(),
        status_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK ((direction = 'in') = (status = 'received')),
        CHECK (status <> 'suppressed' OR status_reason IS NOT NULL)
    );
    CREATE INDEX message_agreement ON comms.message (agreement_id, created_at DESC);
    CREATE INDEX message_party ON comms.message (party_id, created_at DESC);
    CREATE INDEX message_broadcast ON comms.message (broadcast_id);
    CREATE UNIQUE INDEX message_provider_id ON comms.message (provider, provider_id)
        WHERE provider_id IS NOT NULL;

    -- What was said, to whom and when is fixed; only the delivery status moves, forward.
    CREATE FUNCTION comms.message_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'messages are never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.property_id, NEW.party_id, NEW.agreement_id, NEW.channel, NEW.direction,
            NEW.purpose, NEW.to_value, NEW.from_value, NEW.subject, NEW.body,
            NEW.broadcast_id, NEW.created_at, NEW.created_by, NEW.provider)
           IS DISTINCT FROM
           (OLD.property_id, OLD.party_id, OLD.agreement_id, OLD.channel, OLD.direction,
            OLD.purpose, OLD.to_value, OLD.from_value, OLD.subject, OLD.body,
            OLD.broadcast_id, OLD.created_at, OLD.created_by, OLD.provider)
           OR OLD.status IN ('suppressed', 'received', 'logged')
           OR (OLD.status = 'delivered' AND NEW.status <> 'delivered')
           OR (OLD.provider_id IS NOT NULL AND NEW.provider_id IS DISTINCT FROM OLD.provider_id)
        THEN
            RAISE EXCEPTION 'a message is recorded once; only its delivery status moves on'
                USING ERRCODE = 'restrict_violation';
        END IF;
        NEW.status_at := clock_timestamp();
        RETURN NEW;
    END $$;
    CREATE TRIGGER message_change BEFORE UPDATE OR DELETE ON comms.message
        FOR EACH ROW EXECUTE FUNCTION comms.message_change();
    CREATE TRIGGER message_audit AFTER INSERT OR UPDATE ON comms.message
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- May this person be reached for this purpose on this channel? Yes unless their latest
    -- consent row for it says no. Legal notices ignore opt-outs, except an SMS STOP.
    CREATE FUNCTION comms.may_reach(p_party uuid, p_purpose text, p_channel identity.channel)
    RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT CASE
            WHEN p_purpose = 'legal' THEN NOT (p_channel = 'sms' AND coalesce((
                SELECT NOT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose = 'sms_stop' AND channel = 'sms'
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), false))
            ELSE coalesce((
                SELECT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose IN (p_purpose, 'sms_stop')
                   AND channel = p_channel
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), true)
                 AND NOT coalesce((
                SELECT NOT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose = 'sms_stop' AND channel = p_channel
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), false)
        END
    $$;

    -- An incoming text from the provider's webhook. The webhook has no signed-in team
    -- member, so this function finds the community by the number texted and the person by
    -- the number they texted from, records the message, and records STOP or START.
    CREATE FUNCTION comms.receive_sms(
        p_from text, p_to text, p_body text, p_provider text, p_provider_id text
    ) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_prop uuid;
        v_party uuid;
        v_agreement uuid;
        v_id uuid;
        v_word text := upper(btrim(coalesce(p_body, '')));
        v_digits text := regexp_replace(p_from, '\D', '', 'g');
    BEGIN
        IF p_provider_id IS NOT NULL THEN
            SELECT id INTO v_id FROM comms.message
             WHERE provider = p_provider AND provider_id = p_provider_id;
            IF FOUND THEN
                RETURN v_id;
            END IF;
        END IF;
        SELECT cp.party_id INTO v_party FROM identity.contact_point cp
         WHERE cp.channel IN ('sms', 'voice') AND cp.retired_at IS NULL
           AND right(regexp_replace(cp.value, '\D', '', 'g'), 10) = right(v_digits, 10)
         ORDER BY cp.created_at DESC LIMIT 1;
        IF v_party IS NOT NULL THEN
            SELECT ap.agreement_id, a.property_id INTO v_agreement, v_prop
              FROM agreement.agreement_party ap
              JOIN agreement.agreement a ON a.id = ap.agreement_id
             WHERE ap.party_id = v_party AND a.status IN ('active', 'draft', 'ended')
             ORDER BY (a.status = 'active') DESC, ap.id DESC LIMIT 1;
        END IF;
        IF v_prop IS NULL THEN
            SELECT b.property_id INTO v_prop FROM comms.message b
             WHERE b.channel = 'sms' AND b.direction = 'out'
               AND right(regexp_replace(coalesce(b.from_value, ''), '\D', '', 'g'), 10)
                   = right(regexp_replace(coalesce(p_to, ''), '\D', '', 'g'), 10)
             ORDER BY b.created_at DESC LIMIT 1;
        END IF;
        IF v_prop IS NULL THEN
            RETURN NULL;  -- nobody we know, at no community we know: nothing is kept
        END IF;
        PERFORM set_config('upp.actor', 'sms:' || right(v_digits, 4), true);
        INSERT INTO comms.message (property_id, party_id, agreement_id, channel, direction,
                                   purpose, to_value, from_value, body, status, provider,
                                   provider_id)
        VALUES (v_prop, v_party, v_agreement, 'sms', 'in', 'account', p_to, p_from,
                coalesce(nullif(btrim(p_body), ''), '(empty text)'), 'received', p_provider,
                p_provider_id)
        RETURNING id INTO v_id;
        IF v_party IS NOT NULL AND v_word IN ('STOP', 'STOPALL', 'UNSUBSCRIBE', 'CANCEL',
                                               'END', 'QUIT') THEN
            INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence)
            VALUES (v_party, 'sms_stop', 'sms', false, 'Replied ' || v_word || ' by text');
        ELSIF v_party IS NOT NULL AND v_word IN ('START', 'UNSTOP', 'YES') THEN
            INSERT INTO identity.consent (party_id, purpose, channel, granted, evidence)
            VALUES (v_party, 'sms_stop', 'sms', true, 'Replied ' || v_word || ' by text');
        END IF;
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.receive_sms(text, text, text, text, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.receive_sms(text, text, text, text, text) TO upp_app;

    -- A delivery receipt from the provider, matched by its own message id.
    CREATE FUNCTION comms.delivery_status(
        p_provider text, p_provider_id text, p_status text, p_reason text
    ) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        IF p_status NOT IN ('sent', 'delivered', 'failed') THEN
            RETURN false;
        END IF;
        PERFORM set_config('upp.actor', p_provider, true);
        UPDATE comms.message SET status = p_status, status_reason = p_reason
         WHERE provider = p_provider AND provider_id = p_provider_id
           AND status IN ('sent', 'failed') AND status <> p_status;
        RETURN FOUND;
    END $$;
    REVOKE ALL ON FUNCTION comms.delivery_status(text, text, text, text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.delivery_status(text, text, text, text) TO upp_app;

    GRANT SELECT, INSERT ON comms.broadcast TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON comms.message TO upp_app;
    ALTER TABLE comms.broadcast ENABLE ROW LEVEL SECURITY;
    CREATE POLICY broadcast_team ON comms.broadcast TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.message ENABLE ROW LEVEL SECURITY;
    CREATE POLICY message_team ON comms.message TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
