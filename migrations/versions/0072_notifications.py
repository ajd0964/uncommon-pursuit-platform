"""The notification center (decision 0079).

One notification row per person per event, shown behind the bell on every door and carried
out of the platform by email, text or web push according to the person's own choices, the
kind of event and the hour at their property. The record keeps every attempt and its reason.

1. notify.notification. The row the person reads. Written once; only read_at, done_at and
   saved_at move. Never deleted: Done hides it from the inbox and the record keeps it.
2. notify.delivery. One row per notification per outside channel: queued, held (quiet
   hours, with send_after), bundled (waiting for the daily summary), sent, logged (no
   provider keys), failed, suppressed (opt-out, STOP or no address) or skipped. Points at
   the comms.message the sender wrote, so the household's record shows the same row.
3. notify.setting. Quiet hours, quiet days, the summary hour and a pause, one row per
   person, audited.
4. notify.preference. Per person, category and channel: allowed or not. Append-only, the
   latest row in force, the same discipline as identity.consent.
5. notify.push_subscription. A browser's push endpoint and keys (RFC 8030). Ended, never
   deleted, when the push service answers 404 or 410 or the person removes the device.
6. notify.summary_run. Each bundled email sent to a person.

Row-level security: a person reads and moves their own rows; a team member holding
comms.notifications View reads the rows for their properties as a delivery log; any
signed-in person may write a notification for another (a resident's request notifies the
team). The ledger writer role runs the release of held and bundled deliveries.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-10
"""

from alembic import op

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA notify;
    GRANT USAGE ON SCHEMA notify TO upp_app, upp_ledger_writer, upp_auth;

    CREATE TABLE notify.notification (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        property_id   uuid REFERENCES entity.entity (id),
        kind          text NOT NULL CHECK (kind ~ '^[a-z_]+\.[a-z_]+$'),
        category      text NOT NULL CHECK (category IN (
                          'service', 'account', 'packages', 'bookings', 'community',
                          'approvals', 'steward', 'compliance', 'security', 'emergency')),
        priority      text NOT NULL CHECK (priority IN ('urgent', 'normal', 'quiet')),
        title         text NOT NULL CHECK (btrim(title) <> ''),
        body          text NOT NULL CHECK (btrim(body) <> ''),
        href          text CHECK (href IS NULL OR href ~ '^/'),
        subject_kind  text,
        subject_id    uuid,
        language      text NOT NULL DEFAULT 'en',
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor(),
        read_at       timestamptz,
        done_at       timestamptz,
        saved_at      timestamptz
    );
    COMMENT ON TABLE notify.notification IS
        'One notification to one person about one event (decision 0079). Written once; only '
        'read_at, done_at and saved_at move. Never deleted.';
    CREATE INDEX notification_inbox ON notify.notification (party_id, created_at DESC);
    CREATE INDEX notification_unread ON notify.notification (party_id)
        WHERE read_at IS NULL AND done_at IS NULL;
    CREATE INDEX notification_property ON notify.notification (property_id, created_at DESC);
    CREATE INDEX notification_subject ON notify.notification (subject_kind, subject_id);

    CREATE FUNCTION notify.notification_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a notification is never deleted; mark it done'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.party_id, NEW.property_id, NEW.kind, NEW.category, NEW.priority, NEW.title,
            NEW.body, NEW.href, NEW.subject_kind, NEW.subject_id, NEW.language,
            NEW.created_at, NEW.created_by)
           IS DISTINCT FROM
           (OLD.party_id, OLD.property_id, OLD.kind, OLD.category, OLD.priority, OLD.title,
            OLD.body, OLD.href, OLD.subject_kind, OLD.subject_id, OLD.language,
            OLD.created_at, OLD.created_by)
        THEN
            RAISE EXCEPTION 'a notification is written once; only read, done and saved move'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER notification_change BEFORE UPDATE OR DELETE ON notify.notification
        FOR EACH ROW EXECUTE FUNCTION notify.notification_change();

    CREATE TABLE notify.delivery (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        notification_id  uuid NOT NULL REFERENCES notify.notification (id),
        channel          text NOT NULL CHECK (channel IN ('email', 'sms', 'push')),
        status           text NOT NULL CHECK (status IN (
                             'queued', 'held', 'bundled', 'sent', 'logged', 'failed',
                             'suppressed', 'skipped')),
        reason           text,
        send_after       timestamptz,
        message_id       uuid REFERENCES comms.message (id),
        subscription_id  uuid,
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        status_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (status <> 'held' OR send_after IS NOT NULL),
        CHECK (status NOT IN ('suppressed', 'failed', 'skipped') OR reason IS NOT NULL)
    );
    COMMENT ON TABLE notify.delivery IS
        'One attempt to carry a notification out of the platform on one channel, with what '
        'happened to it (decision 0079). Status moves forward only.';
    CREATE INDEX delivery_notification ON notify.delivery (notification_id);
    CREATE INDEX delivery_due ON notify.delivery (status, send_after)
        WHERE status IN ('held', 'bundled', 'queued');

    CREATE FUNCTION notify.delivery_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a delivery record is never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.notification_id, NEW.channel, NEW.created_at)
           IS DISTINCT FROM (OLD.notification_id, OLD.channel, OLD.created_at)
           OR OLD.status IN ('sent', 'logged', 'failed', 'suppressed', 'skipped')
        THEN
            RAISE EXCEPTION 'a delivery is recorded once; only its status moves on'
                USING ERRCODE = 'restrict_violation';
        END IF;
        NEW.status_at := clock_timestamp();
        RETURN NEW;
    END $$;
    CREATE TRIGGER delivery_change BEFORE UPDATE OR DELETE ON notify.delivery
        FOR EACH ROW EXECUTE FUNCTION notify.delivery_change();

    CREATE TABLE notify.setting (
        party_id      uuid PRIMARY KEY REFERENCES identity.party (id),
        quiet_start   time,
        quiet_end     time,
        quiet_days    smallint[] NOT NULL DEFAULT '{0,1,2,3,4,5,6}',
        summary_hour  smallint CHECK (summary_hour IS NULL OR summary_hour BETWEEN 0 AND 23),
        paused_until  timestamptz,
        updated_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by    text DEFAULT governance.current_actor(),
        CHECK ((quiet_start IS NULL) = (quiet_end IS NULL))
    );
    COMMENT ON TABLE notify.setting IS
        'A person''s notification schedule (decision 0079): quiet hours at their property, '
        'the hour of their daily summary email, and a pause.';
    CREATE TRIGGER setting_audit AFTER INSERT OR UPDATE ON notify.setting
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    CREATE TRIGGER setting_keep BEFORE DELETE ON notify.setting
        FOR EACH ROW EXECUTE FUNCTION
            governance.refuse_delete('Settings are changed, never removed.');

    CREATE TABLE notify.preference (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        category     text NOT NULL CHECK (category IN (
                         'service', 'account', 'packages', 'bookings', 'community',
                         'approvals', 'steward', 'compliance')),
        channel      text NOT NULL CHECK (channel IN ('email', 'sms', 'push')),
        allowed      boolean NOT NULL,
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text DEFAULT governance.current_actor()
    );
    COMMENT ON TABLE notify.preference IS
        'Append-only: whether a person wants a category of notification on a channel. The '
        'latest row is in force. Security and emergency have no row: they cannot be turned off.';
    CREATE INDEX preference_lookup ON notify.preference
        (party_id, category, channel, recorded_at DESC);
    CREATE TRIGGER preference_append_only BEFORE UPDATE OR DELETE ON notify.preference
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE notify.push_subscription (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id      uuid NOT NULL REFERENCES identity.party (id),
        endpoint      text NOT NULL CHECK (endpoint ~ '^https://'),
        p256dh        text NOT NULL CHECK (btrim(p256dh) <> ''),
        auth          text NOT NULL CHECK (btrim(auth) <> ''),
        user_agent    text CHECK (user_agent IS NULL OR length(user_agent) <= 200),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        last_used_at  timestamptz,
        ended_at      timestamptz,
        ended_reason  text,
        CHECK ((ended_at IS NULL) = (ended_reason IS NULL))
    );
    COMMENT ON TABLE notify.push_subscription IS
        'A browser or device that asked for push (RFC 8030). Ended when the service says it '
        'is gone or the person removes it; never deleted.';
    CREATE UNIQUE INDEX push_subscription_live ON notify.push_subscription (endpoint)
        WHERE ended_at IS NULL;
    CREATE INDEX push_subscription_party ON notify.push_subscription (party_id)
        WHERE ended_at IS NULL;
    CREATE TRIGGER push_subscription_keep BEFORE DELETE ON notify.push_subscription
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Set ended_at instead.');

    CREATE TABLE notify.summary_run (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        sent_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        items       integer NOT NULL CHECK (items > 0),
        message_id  uuid REFERENCES comms.message (id)
    );
    CREATE INDEX summary_run_party ON notify.summary_run (party_id, sent_at DESC);
    CREATE TRIGGER summary_run_append_only BEFORE UPDATE OR DELETE ON notify.summary_run
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    -- Who sees what -------------------------------------------------------------------------

    GRANT SELECT, INSERT, UPDATE ON notify.notification, notify.delivery, notify.setting,
        notify.push_subscription TO upp_app;
    GRANT SELECT, INSERT ON notify.preference, notify.summary_run TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON notify.notification, notify.delivery, notify.setting,
        notify.push_subscription TO upp_ledger_writer;
    GRANT SELECT, INSERT ON notify.preference, notify.summary_run TO upp_ledger_writer;

    -- The platform tells a person about their own action from their own session (a resident
    -- reports a request and is texted the clock). The team's reach is unchanged.
    CREATE POLICY message_self ON comms.message FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    -- A person reads the messages addressed to them (the insert above returns its id, which
    -- row-level security allows only where the row can be read).
    CREATE POLICY message_own ON comms.message FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));

    ALTER TABLE notify.notification ENABLE ROW LEVEL SECURITY;
    CREATE POLICY notification_own ON notify.notification TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    -- A signed-in person's action notifies others (a request reaches the team).
    CREATE POLICY notification_write ON notify.notification FOR INSERT TO upp_app
        WITH CHECK ((SELECT governance.actor_party()) IS NOT NULL);
    -- The delivery log: the team reads what its properties' people were told.
    CREATE POLICY notification_log ON notify.notification FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[])
               AND access.can('comms.notifications', 'V'));
    CREATE POLICY notification_writer ON notify.notification TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE notify.delivery ENABLE ROW LEVEL SECURITY;
    CREATE POLICY delivery_through ON notify.delivery TO upp_app
        USING (EXISTS (SELECT 1 FROM notify.notification n WHERE n.id = delivery.notification_id))
        WITH CHECK ((SELECT governance.actor_party()) IS NOT NULL);
    CREATE POLICY delivery_writer ON notify.delivery TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE notify.setting ENABLE ROW LEVEL SECURITY;
    CREATE POLICY setting_own ON notify.setting TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    -- Routing reads every recipient's schedule when a notification is written.
    CREATE POLICY setting_read ON notify.setting FOR SELECT TO upp_app
        USING ((SELECT governance.actor_party()) IS NOT NULL);
    CREATE POLICY setting_writer ON notify.setting TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE notify.preference ENABLE ROW LEVEL SECURITY;
    CREATE POLICY preference_own ON notify.preference FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    CREATE POLICY preference_read ON notify.preference FOR SELECT TO upp_app
        USING ((SELECT governance.actor_party()) IS NOT NULL);
    CREATE POLICY preference_writer ON notify.preference TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE notify.push_subscription ENABLE ROW LEVEL SECURITY;
    CREATE POLICY push_own ON notify.push_subscription TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    CREATE POLICY push_read ON notify.push_subscription FOR SELECT TO upp_app
        USING ((SELECT governance.actor_party()) IS NOT NULL);
    CREATE POLICY push_writer ON notify.push_subscription TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE notify.summary_run ENABLE ROW LEVEL SECURITY;
    CREATE POLICY summary_own ON notify.summary_run TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    -- A delivery run from the console writes and reads the summaries it sends for others.
    CREATE POLICY summary_run_team ON notify.summary_run TO upp_app
        USING (access.can('comms.notifications', 'E'))
        WITH CHECK (access.can('comms.notifications', 'E'));
    CREATE POLICY summary_writer ON notify.summary_run TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    -- The unread count beside the bell, cheap on every page.
    CREATE FUNCTION notify.unread_count() RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT count(*)::integer FROM notify.notification
         WHERE party_id = governance.actor_party() AND read_at IS NULL AND done_at IS NULL
    $$;
    GRANT EXECUTE ON FUNCTION notify.unread_count() TO upp_app;

    -- Has this browser signed in to the account lately? Read by the sign-in service alone,
    -- through this function, because neither door role may read identity.auth_event
    -- (decision 0059). It answers a count, never a row.
    CREATE FUNCTION notify.device_seen(p_account uuid, p_agent text, p_days integer)
    RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT count(*)::integer FROM identity.auth_event e
         WHERE e.user_account_id = p_account AND e.kind = 'signed_in'
           AND e.user_agent IS NOT DISTINCT FROM p_agent
           AND e.at >= clock_timestamp() - make_interval(days => p_days)
    $$;
    REVOKE ALL ON FUNCTION notify.device_seen(uuid, text, integer) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION notify.device_seen(uuid, text, integer) TO upp_auth;

    -- Who holds a right on a feature at a property: the recipients of a team event.
    CREATE FUNCTION notify.holders(p_property uuid, p_feature text, p_right text)
    RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT DISTINCT a.party_id
          FROM access.assignment a
          JOIN access.role r ON r.id = a.role_id AND r.retired_at IS NULL
          JOIN access.grant g ON g.role_id = r.id AND g.enabled AND g.can_view
          JOIN access.feature f ON f.key = g.feature_key AND f.removed_at IS NULL
         WHERE a.entity_id = p_property AND a.valid @> clock_timestamp()
           AND g.feature_key = p_feature
           AND CASE p_right WHEN 'V' THEN g.can_view WHEN 'A' THEN g.can_add
                            WHEN 'E' THEN g.can_edit WHEN 'D' THEN g.can_delete END
    $$;
    GRANT EXECUTE ON FUNCTION notify.holders(uuid, text, text) TO upp_app, upp_ledger_writer;
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "comms.notifications")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
