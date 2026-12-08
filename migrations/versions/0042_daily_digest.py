"""The Daily Resident Digest (decision 0047).

D04 v92 §05A: an evening delivery the day before that orients every resident to the next
day's rhythm of the building, written by the General Manager (never template-assembled),
delivered every evening without skipping, by the channel each resident chose, with
frequency and category filters the resident sets.

- `digest.edition`: one per property per day, written, then published to go out at its
  send time. Once published, nothing in it changes.
- `digest.item`: the edition's entries, each in one of the seven D04 categories.
- `digest.preference`: each resident's frequency (daily, weekly, off), the categories they
  leave out and the channel (email, text or both).
- `digest.delivery`: who each edition went to, by which channel, with the message record.

Residents read their own community's published editions and keep their own preference.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-08
"""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA digest;
    GRANT USAGE ON SCHEMA digest TO upp_app, upp_ledger_writer;

    CREATE TABLE digest.edition (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        for_day       date NOT NULL,
        send_at       timestamptz,
        published_at  timestamptz,
        published_by  text,
        sent_at       timestamptz,
        created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by    text DEFAULT governance.current_actor(),
        UNIQUE (property_id, for_day),
        CHECK ((published_at IS NULL) = (published_by IS NULL)),
        CHECK (published_at IS NOT NULL OR sent_at IS NULL),
        CHECK (published_at IS NULL OR send_at IS NOT NULL)
    );

    CREATE FUNCTION digest.edition_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.published_at IS NOT NULL THEN
                RAISE EXCEPTION 'A published Digest is never deleted.';
            END IF;
            RETURN OLD;
        END IF;
        IF (NEW.property_id, NEW.for_day) IS DISTINCT FROM (OLD.property_id, OLD.for_day) THEN
            RAISE EXCEPTION 'An edition keeps its property and day.';
        END IF;
        IF OLD.published_at IS NOT NULL AND (
               (NEW.send_at, NEW.published_at, NEW.published_by)
               IS DISTINCT FROM (OLD.send_at, OLD.published_at, OLD.published_by)
            OR OLD.sent_at IS NOT NULL AND NEW.sent_at IS DISTINCT FROM OLD.sent_at) THEN
            RAISE EXCEPTION 'A published Digest is not changed.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER edition_change BEFORE UPDATE OR DELETE ON digest.edition
        FOR EACH ROW EXECUTE FUNCTION digest.edition_change();
    CREATE TRIGGER edition_audit AFTER INSERT OR UPDATE ON digest.edition
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE digest.item (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        edition_id  uuid NOT NULL REFERENCES digest.edition (id),
        category    text NOT NULL CHECK (category IN ('move_in', 'move_out', 'maintenance',
                        'event', 'weather', 'announcement', 'partner')),
        body        text NOT NULL CHECK (btrim(body) <> '' AND length(body) <= 600),
        added_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        added_by    text DEFAULT governance.current_actor()
    );
    CREATE INDEX item_edition ON digest.item (edition_id, added_at);

    -- Entries are written and removed while the edition is a draft; once it is published
    -- they are fixed.
    CREATE FUNCTION digest.item_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE v_published timestamptz;
    BEGIN
        SELECT published_at INTO v_published FROM digest.edition
         WHERE id = coalesce(NEW.edition_id, OLD.edition_id);
        IF v_published IS NOT NULL THEN
            RAISE EXCEPTION 'A published Digest is not changed.';
        END IF;
        IF TG_OP = 'UPDATE' AND NEW.edition_id IS DISTINCT FROM OLD.edition_id THEN
            RAISE EXCEPTION 'An entry stays in its edition.';
        END IF;
        RETURN coalesce(NEW, OLD);
    END $$;
    CREATE TRIGGER item_change BEFORE INSERT OR UPDATE OR DELETE ON digest.item
        FOR EACH ROW EXECUTE FUNCTION digest.item_change();
    CREATE TRIGGER item_audit AFTER INSERT OR UPDATE OR DELETE ON digest.item
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE digest.preference (
        id               uuid NOT NULL UNIQUE DEFAULT governance.uuid_v7(),
        party_id         uuid NOT NULL REFERENCES identity.party (id),
        property_id      uuid NOT NULL REFERENCES entity.entity (id),
        frequency        text NOT NULL DEFAULT 'daily' CHECK (frequency IN ('daily', 'weekly',
                             'off')),
        skip_categories  text[] NOT NULL DEFAULT '{}' CHECK (skip_categories <@ ARRAY[
                             'move_in', 'move_out', 'maintenance', 'event', 'weather',
                             'announcement', 'partner']),
        channel          text NOT NULL DEFAULT 'email' CHECK (channel IN ('email', 'sms',
                             'both')),
        updated_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (party_id, property_id)
    );
    CREATE TRIGGER preference_audit AFTER INSERT OR UPDATE ON digest.preference
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE digest.delivery (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        edition_id  uuid NOT NULL REFERENCES digest.edition (id),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        channel     text NOT NULL CHECK (channel IN ('email', 'sms')),
        message_id  uuid REFERENCES comms.message (id),
        status      text NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (edition_id, party_id, channel)
    );
    CREATE TRIGGER delivery_append_only BEFORE UPDATE OR DELETE ON digest.delivery
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    GRANT SELECT, INSERT, UPDATE, DELETE ON digest.edition, digest.item TO upp_app;
    GRANT SELECT, INSERT, UPDATE ON digest.preference TO upp_app;
    GRANT SELECT, INSERT ON digest.delivery TO upp_app;
    GRANT SELECT ON digest.edition, digest.item, digest.preference, digest.delivery
        TO upp_ledger_writer;

    ALTER TABLE digest.edition ENABLE ROW LEVEL SECURITY;
    CREATE POLICY edition_team ON digest.edition TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY edition_resident ON digest.edition FOR SELECT TO upp_app
        USING (sent_at IS NOT NULL AND property_id IN (SELECT h.property_id
               FROM agreement.my_homes() h WHERE h.status <> 'ended'));
    CREATE POLICY edition_writer ON digest.edition TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE digest.item ENABLE ROW LEVEL SECURITY;
    CREATE POLICY item_team ON digest.item TO upp_app
        USING (EXISTS (SELECT 1 FROM digest.edition e WHERE e.id = item.edition_id))
        WITH CHECK (EXISTS (SELECT 1 FROM digest.edition e WHERE e.id = item.edition_id
                    AND e.property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY item_writer ON digest.item TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE digest.preference ENABLE ROW LEVEL SECURITY;
    CREATE POLICY preference_team ON digest.preference FOR SELECT TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY preference_own ON digest.preference TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party())
                    AND property_id IN (SELECT h.property_id FROM agreement.my_homes() h));
    CREATE POLICY preference_writer ON digest.preference TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE digest.delivery ENABLE ROW LEVEL SECURITY;
    CREATE POLICY delivery_team ON digest.delivery TO upp_app
        USING (EXISTS (SELECT 1 FROM digest.edition e WHERE e.id = delivery.edition_id
               AND e.property_id = ANY ((SELECT governance.team_entities())::uuid[])))
        WITH CHECK (EXISTS (SELECT 1 FROM digest.edition e WHERE e.id = delivery.edition_id
               AND e.property_id = ANY ((SELECT governance.team_entities())::uuid[])));
    CREATE POLICY delivery_writer ON digest.delivery TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )
    # The Digest joins the access catalog, and the starting roles that hold it get it
    # (decision 0040 convention).
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "comms.digest")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
