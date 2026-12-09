"""The email client and central email signatures (decision 0054).

- `comms.mailbox`: a community's shared mailbox, or a team member's own.
- `comms.email_thread`: a conversation, with its status (open, waiting, closed), assignee and
  the record it is filed on. Status, assignee and filing move; every move is audited.
- `comms.email`: the email parts of a comms.message row of channel email (sender, recipients,
  copies, reply headers, the signature version it carried). Append-only, like the message.
- `comms.email_attachment`: files kept with the message they came or went with.
- `comms.email_note`: the team's internal notes on a thread, never sent.
- `comms.signature_template`: central signatures, portfolio-wide or per community, filled from
  each person's details. Never edited: a change is a new version and the old one retires.
- `comms.signature_details`: each team member's title and direct line for their signature;
  append-only, the latest stands.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-08
"""

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE comms.mailbox (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid NOT NULL REFERENCES entity.entity (id),
        address      text NOT NULL UNIQUE CHECK (address ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'
                                                 AND address = lower(address)),
        label        text NOT NULL CHECK (btrim(label) <> ''),
        owner_party  uuid REFERENCES identity.party (id),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor(),
        retired_at   timestamptz
    );
    COMMENT ON TABLE comms.mailbox IS
        'A mailbox the platform sends from and receives into: a community''s shared one '
        '(owner_party NULL) or a team member''s own.';
    CREATE TRIGGER mailbox_audit AFTER INSERT OR UPDATE ON comms.mailbox
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.email_thread (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        mailbox_id    uuid NOT NULL REFERENCES comms.mailbox (id),
        subject       text NOT NULL CHECK (btrim(subject) <> ''),
        status        text NOT NULL DEFAULT 'open'
                          CHECK (status IN ('open', 'waiting', 'closed')),
        assignee      uuid REFERENCES identity.party (id),
        party_id      uuid REFERENCES identity.party (id),
        agreement_id  uuid REFERENCES agreement.agreement (id),
        record_kind   text CHECK (record_kind IN ('resident', 'vendor', 'prospect')),
        last_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor(),
        CHECK ((record_kind IS NULL) = (party_id IS NULL)),
        CHECK ((record_kind = 'resident') = (agreement_id IS NOT NULL))
    );
    CREATE INDEX email_thread_box ON comms.email_thread (mailbox_id, last_at DESC);
    CREATE INDEX email_thread_party ON comms.email_thread (party_id);
    CREATE INDEX email_thread_agreement ON comms.email_thread (agreement_id);
    CREATE FUNCTION comms.email_thread_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'threads are never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.property_id, NEW.mailbox_id, NEW.subject, NEW.created_at, NEW.created_by)
           IS DISTINCT FROM
           (OLD.property_id, OLD.mailbox_id, OLD.subject, OLD.created_at, OLD.created_by) THEN
            RAISE EXCEPTION 'only a thread''s status, assignee and filing move'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER email_thread_change BEFORE UPDATE OR DELETE ON comms.email_thread
        FOR EACH ROW EXECUTE FUNCTION comms.email_thread_change();
    CREATE TRIGGER email_thread_audit AFTER INSERT OR UPDATE ON comms.email_thread
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.signature_template (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id  uuid REFERENCES entity.entity (id),
        name         text NOT NULL CHECK (btrim(name) <> ''),
        body         text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
        disclaimer   text CHECK (disclaimer IS NULL OR char_length(disclaimer) <= 2000),
        replaces     uuid REFERENCES comms.signature_template (id),
        created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by   text DEFAULT governance.current_actor(),
        retired_at   timestamptz,
        retired_by   text
    );
    COMMENT ON TABLE comms.signature_template IS
        'A central email signature: portfolio-wide (property_id NULL) or a community''s own. '
        'Placeholders {name}, {title}, {phone}, {email}, {community} are filled per person. '
        'Never edited: a change is a new version and the old one retires.';
    CREATE UNIQUE INDEX signature_one_in_force
        ON comms.signature_template (coalesce(property_id, '00000000-0000-0000-0000-000000000000'))
        WHERE retired_at IS NULL;
    CREATE FUNCTION comms.signature_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'signatures are retired, never deleted'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF (NEW.property_id, NEW.name, NEW.body, NEW.disclaimer, NEW.replaces, NEW.created_at,
            NEW.created_by) IS DISTINCT FROM
           (OLD.property_id, OLD.name, OLD.body, OLD.disclaimer, OLD.replaces, OLD.created_at,
            OLD.created_by)
           OR OLD.retired_at IS NOT NULL OR NEW.retired_at IS NULL THEN
            RAISE EXCEPTION 'a signature is never edited; publish a new version'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER signature_change BEFORE UPDATE OR DELETE ON comms.signature_template
        FOR EACH ROW EXECUTE FUNCTION comms.signature_change();
    CREATE TRIGGER signature_audit AFTER INSERT OR UPDATE ON comms.signature_template
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.signature_details (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        title       text CHECK (title IS NULL OR char_length(title) <= 120),
        phone       text CHECK (phone IS NULL OR char_length(phone) <= 40),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX signature_details_party ON comms.signature_details (party_id, created_at DESC);
    CREATE TRIGGER signature_details_append_only BEFORE UPDATE OR DELETE
        ON comms.signature_details FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER signature_details_audit AFTER INSERT ON comms.signature_details
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.email (
        message_id     uuid PRIMARY KEY REFERENCES comms.message (id),
        thread_id      uuid NOT NULL REFERENCES comms.email_thread (id),
        mailbox_id     uuid NOT NULL REFERENCES comms.mailbox (id),
        from_address   text NOT NULL CHECK (btrim(from_address) <> ''),
        from_name      text,
        to_addresses   text[] NOT NULL DEFAULT '{}',
        cc_addresses   text[] NOT NULL DEFAULT '{}',
        header_id      text UNIQUE,
        in_reply_to    text,
        signature_id   uuid REFERENCES comms.signature_template (id),
        sent_by        uuid REFERENCES identity.party (id),
        html_received  boolean NOT NULL DEFAULT false
    );
    CREATE INDEX email_thread_messages ON comms.email (thread_id);
    CREATE FUNCTION comms.email_is_email() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM comms.message m WHERE m.id = NEW.message_id
                         AND m.channel = 'email') THEN
            RAISE EXCEPTION 'only an email has email parts' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER email_is_email BEFORE INSERT ON comms.email
        FOR EACH ROW EXECUTE FUNCTION comms.email_is_email();
    CREATE TRIGGER email_append_only BEFORE UPDATE OR DELETE ON comms.email
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER email_audit AFTER INSERT ON comms.email
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.email_attachment (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        message_id  uuid NOT NULL REFERENCES comms.email (message_id),
        filename    text NOT NULL CHECK (btrim(filename) <> '' AND char_length(filename) <= 255),
        media_type  text NOT NULL CHECK (btrim(media_type) <> ''),
        content     bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 25000000),
        added_at    timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX email_attachment_message ON comms.email_attachment (message_id);
    CREATE TRIGGER email_attachment_append_only BEFORE UPDATE OR DELETE
        ON comms.email_attachment FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER email_attachment_audit AFTER INSERT ON comms.email_attachment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE comms.email_note (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        thread_id   uuid NOT NULL REFERENCES comms.email_thread (id),
        body        text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 4000),
        by_party    uuid REFERENCES identity.party (id),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX email_note_thread ON comms.email_note (thread_id, created_at);
    CREATE TRIGGER email_note_append_only BEFORE UPDATE OR DELETE ON comms.email_note
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER email_note_audit AFTER INSERT ON comms.email_note
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    -- An email from the provider's inbound parse. The mailbox it was addressed to finds the
    -- community; the reply headers, else the sender and subject, find the thread; the
    -- sender's address finds the person. Returns the message id, or NULL when the address
    -- is not one of our mailboxes. A retried delivery (same Message-ID) is the same email.
    CREATE FUNCTION comms.receive_email(
        p_from text, p_from_name text, p_to text[], p_cc text[], p_subject text, p_text text,
        p_header_id text, p_in_reply_to text, p_references text[], p_html boolean
    ) RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_box comms.mailbox;
        v_thread comms.email_thread;
        v_party uuid;
        v_agreement uuid;
        v_kind text;
        v_id uuid;
        v_from text := lower(btrim(coalesce(p_from, '')));
        v_subject text := coalesce(nullif(btrim(p_subject), ''), '(no subject)');
        v_bare text;
    BEGIN
        IF p_header_id IS NOT NULL THEN
            SELECT message_id INTO v_id FROM comms.email WHERE header_id = p_header_id;
            IF FOUND THEN
                RETURN v_id;
            END IF;
        END IF;
        SELECT * INTO v_box FROM comms.mailbox
         WHERE retired_at IS NULL
           AND address = ANY (SELECT lower(btrim(x)) FROM unnest(p_to || p_cc) x)
         ORDER BY owner_party NULLS FIRST LIMIT 1;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        -- The thread: by the reply headers first.
        SELECT t.* INTO v_thread FROM comms.email e JOIN comms.email_thread t
            ON t.id = e.thread_id
         WHERE e.header_id = p_in_reply_to OR e.header_id = ANY (coalesce(p_references, '{}'))
         ORDER BY e.message_id DESC LIMIT 1;
        -- Else the same sender and subject, in this mailbox, within 30 days.
        IF NOT FOUND THEN
            v_bare := regexp_replace(v_subject, '^\s*((re|fw|fwd)\s*:\s*)+', '', 'i');
            SELECT t.* INTO v_thread FROM comms.email_thread t
             WHERE t.mailbox_id = v_box.id AND t.last_at > clock_timestamp() - interval '30 days'
               AND lower(regexp_replace(t.subject, '^\s*((re|fw|fwd)\s*:\s*)+', '', 'i'))
                   = lower(v_bare)
               AND EXISTS (SELECT 1 FROM comms.email e WHERE e.thread_id = t.id
                             AND (lower(e.from_address) = v_from
                                  OR v_from = ANY (SELECT lower(y) FROM unnest(e.to_addresses) y)))
             ORDER BY t.last_at DESC LIMIT 1;
        END IF;
        -- The person, by their email address on file, else a vendor's.
        SELECT cp.party_id INTO v_party FROM identity.contact_point cp
         WHERE cp.channel = 'email' AND cp.retired_at IS NULL AND lower(cp.value) = v_from
         ORDER BY cp.created_at DESC LIMIT 1;
        IF v_party IS NOT NULL THEN
            SELECT ap.agreement_id INTO v_agreement FROM agreement.agreement_party ap
              JOIN agreement.agreement a ON a.id = ap.agreement_id
             WHERE ap.party_id = v_party AND a.property_id = v_box.property_id
               AND a.status IN ('active', 'draft', 'ended')
             ORDER BY (a.status = 'active') DESC, ap.id DESC LIMIT 1;
            v_kind := CASE WHEN v_agreement IS NOT NULL THEN 'resident' ELSE 'prospect' END;
        ELSE
            SELECT v.party_id INTO v_party FROM service.vendor v
             WHERE v.retired_at IS NULL AND lower(v.email) = v_from LIMIT 1;
            IF v_party IS NOT NULL THEN
                v_kind := 'vendor';
            END IF;
        END IF;
        PERFORM set_config('upp.actor', 'email:' || v_from, true);
        IF v_thread.id IS NULL THEN
            INSERT INTO comms.email_thread (property_id, mailbox_id, subject, party_id,
                                            agreement_id, record_kind)
            VALUES (v_box.property_id, v_box.id, v_subject, v_party, v_agreement, v_kind)
            RETURNING * INTO v_thread;
        ELSE
            UPDATE comms.email_thread SET status = 'open', last_at = clock_timestamp()
             WHERE id = v_thread.id;
        END IF;
        INSERT INTO comms.message (property_id, party_id, agreement_id, channel, direction,
                                   purpose, to_value, from_value, subject, body, status,
                                   provider, provider_id)
        VALUES (v_box.property_id, coalesce(v_party, v_thread.party_id),
                coalesce(v_agreement, v_thread.agreement_id), 'email', 'in', 'account',
                v_box.address, v_from, v_subject,
                coalesce(nullif(btrim(p_text), ''), '(no text)'), 'received', 'sendgrid',
                p_header_id)
        RETURNING id INTO v_id;
        INSERT INTO comms.email (message_id, thread_id, mailbox_id, from_address, from_name,
                                 to_addresses, cc_addresses, header_id, in_reply_to,
                                 html_received)
        VALUES (v_id, v_thread.id, v_box.id, v_from, nullif(btrim(p_from_name), ''),
                coalesce(p_to, '{}'), coalesce(p_cc, '{}'), p_header_id, p_in_reply_to,
                coalesce(p_html, false));
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.receive_email(text, text, text[], text[], text, text, text,
        text, text[], boolean) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.receive_email(text, text, text[], text[], text, text, text,
        text, text[], boolean) TO upp_app;

    CREATE FUNCTION comms.attach_received(p_message uuid, p_filename text, p_media_type text,
                                          p_content bytea)
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        v_id uuid;
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM comms.message m WHERE m.id = p_message
                         AND m.direction = 'in' AND m.created_at > clock_timestamp()
                             - interval '10 minutes') THEN
            RETURN NULL;  -- only an email just received takes files from the webhook
        END IF;
        INSERT INTO comms.email_attachment (message_id, filename, media_type, content)
        VALUES (p_message, p_filename, p_media_type, p_content) RETURNING id INTO v_id;
        RETURN v_id;
    END $$;
    REVOKE ALL ON FUNCTION comms.attach_received(uuid, text, text, bytea) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION comms.attach_received(uuid, text, text, bytea) TO upp_app;

    GRANT SELECT, INSERT, UPDATE ON comms.mailbox, comms.email_thread,
        comms.signature_template TO upp_app;
    GRANT SELECT, INSERT ON comms.email, comms.email_attachment, comms.email_note,
        comms.signature_details TO upp_app;

    ALTER TABLE comms.mailbox ENABLE ROW LEVEL SECURITY;
    CREATE POLICY mailbox_team ON comms.mailbox TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.email_thread ENABLE ROW LEVEL SECURITY;
    CREATE POLICY email_thread_team ON comms.email_thread TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.email ENABLE ROW LEVEL SECURITY;
    CREATE POLICY email_team ON comms.email TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.email_thread t WHERE t.id = thread_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.email_thread t WHERE t.id = thread_id));
    ALTER TABLE comms.email_attachment ENABLE ROW LEVEL SECURITY;
    CREATE POLICY email_attachment_team ON comms.email_attachment TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.email e
                         WHERE e.message_id = email_attachment.message_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.email e
                              WHERE e.message_id = email_attachment.message_id));
    ALTER TABLE comms.email_note ENABLE ROW LEVEL SECURITY;
    CREATE POLICY email_note_team ON comms.email_note TO upp_app
        USING (EXISTS (SELECT 1 FROM comms.email_thread t WHERE t.id = thread_id))
        WITH CHECK (EXISTS (SELECT 1 FROM comms.email_thread t WHERE t.id = thread_id));
    -- Signatures: the portfolio template is read by every team member and published by
    -- whoever the Signatures feature lets publish; a community's by its team.
    ALTER TABLE comms.signature_template ENABLE ROW LEVEL SECURITY;
    CREATE POLICY signature_team ON comms.signature_template TO upp_app
        USING (property_id IS NULL
               OR property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id IS NULL
                    OR property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    ALTER TABLE comms.signature_details ENABLE ROW LEVEL SECURITY;
    CREATE POLICY signature_details_team ON comms.signature_details TO upp_app
        USING (identity.party_visible(party_id) OR party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
