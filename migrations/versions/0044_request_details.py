"""Request details: entry permission, best times and the resident's own photos (decision 0049).

- `service.issue_access`: how the resident wants us to come in (we may enter, call first, or
  they will be home), the times that suit them, pets in the home, and a note for the
  technician. Append-only: a change is a new row and the latest row is the one in force,
  so the record shows what the resident had told us when the technician arrived.
- Residents may add "before" photos to a request they reported while it is still open, and
  see the photos on their own requests.
- `service.issue_voice`: voice notes on a request, from the resident, the team or the field
  phone, kept as recorded. `service.voice_transcript`: each note's words, by the
  transcription engine or typed by a team member; append-only, the latest is shown beside
  the recording, so what was said and what was understood are both on the record.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-08
"""

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
    CREATE TABLE service.issue_access (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id    uuid NOT NULL REFERENCES service.service_issue (id),
        entry       text NOT NULL CHECK (entry IN ('may_enter', 'call_first', 'be_home')),
        windows     text[] NOT NULL DEFAULT '{}' CHECK (windows <@ ARRAY[
                        'weekday_morning', 'weekday_afternoon', 'weekday_evening',
                        'saturday_morning']::text[]),
        pets        text CHECK (pets IS NULL OR char_length(pets) <= 200),
        note        text CHECK (note IS NULL OR char_length(note) <= 400),
        by_party    uuid REFERENCES identity.party (id),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor()
    );
    CREATE INDEX issue_access_issue ON service.issue_access (issue_id, created_at DESC);
    COMMENT ON TABLE service.issue_access IS
        'How the resident wants us to come in and when. The latest row is in force; earlier '
        'rows stay as the record of what we had been told.';
    CREATE TRIGGER issue_access_append_only BEFORE UPDATE OR DELETE ON service.issue_access
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER issue_access_audit AFTER INSERT ON service.issue_access
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT ON service.issue_access TO upp_app;

    CREATE VIEW service.issue_access_now WITH (security_invoker = true) AS
    SELECT DISTINCT ON (issue_id) * FROM service.issue_access
     ORDER BY issue_id, created_at DESC, id DESC;
    GRANT SELECT ON service.issue_access_now TO upp_app;

    ALTER TABLE service.issue_access ENABLE ROW LEVEL SECURITY;
    CREATE POLICY issue_access_team ON service.issue_access TO upp_app
        USING (service.issue_in_scope(issue_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (service.issue_in_scope(issue_id,
                                           (SELECT governance.team_entities())::uuid[]));
    -- The resident who reported a request reads and adds to its access details while it is
    -- still open.
    CREATE POLICY issue_access_reporter ON service.issue_access FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                         AND i.party_id = (SELECT governance.actor_party())));
    CREATE POLICY issue_access_reporter_insert ON service.issue_access FOR INSERT TO upp_app
        WITH CHECK (by_party = (SELECT governance.actor_party())
                    AND EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                                  AND i.party_id = (SELECT governance.actor_party())
                                  AND i.status IN ('open', 'responded')));

    -- A resident's own photos: "before" only, on their own open request.
    CREATE POLICY issue_photo_reporter ON service.issue_photo FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                         AND i.party_id = (SELECT governance.actor_party())));
    CREATE POLICY issue_photo_reporter_insert ON service.issue_photo FOR INSERT TO upp_app
        WITH CHECK (stage = 'before' AND by_party = (SELECT governance.actor_party())
                    AND EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                                  AND i.party_id = (SELECT governance.actor_party())
                                  AND i.status IN ('open', 'responded')));

    CREATE TABLE service.issue_voice (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id     uuid NOT NULL REFERENCES service.service_issue (id),
        media_type   text NOT NULL CHECK (media_type IN ('audio/webm', 'audio/ogg',
                         'audio/mp4', 'audio/mpeg', 'audio/wav', 'audio/x-m4a', 'audio/aac')),
        content      bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 25000000),
        seconds      numeric(6, 1) CHECK (seconds IS NULL OR seconds BETWEEN 0 AND 600),
        by_party     uuid REFERENCES identity.party (id),
        recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX issue_voice_issue ON service.issue_voice (issue_id, recorded_at);
    COMMENT ON TABLE service.issue_voice IS
        'Voice notes on a request, kept exactly as recorded, so no one has to rely on a '
        'summary of what was said.';
    CREATE TRIGGER issue_voice_append_only BEFORE UPDATE OR DELETE ON service.issue_voice
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER issue_voice_audit AFTER INSERT ON service.issue_voice
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT ON service.issue_voice TO upp_app;
    ALTER TABLE service.issue_voice ENABLE ROW LEVEL SECURITY;
    CREATE POLICY issue_voice_team ON service.issue_voice TO upp_app
        USING (service.issue_in_scope(issue_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (service.issue_in_scope(issue_id,
                                           (SELECT governance.team_entities())::uuid[]));
    CREATE POLICY issue_voice_reporter ON service.issue_voice FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                         AND i.party_id = (SELECT governance.actor_party())));
    CREATE POLICY issue_voice_reporter_insert ON service.issue_voice FOR INSERT TO upp_app
        WITH CHECK (by_party = (SELECT governance.actor_party())
                    AND EXISTS (SELECT 1 FROM service.service_issue i WHERE i.id = issue_id
                                  AND i.party_id = (SELECT governance.actor_party())
                                  AND i.status IN ('open', 'responded')));

    CREATE TABLE service.voice_transcript (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        voice_id    uuid NOT NULL REFERENCES service.issue_voice (id),
        words       text NOT NULL CHECK (char_length(words) BETWEEN 1 AND 20000),
        kind        text NOT NULL CHECK (kind IN ('machine', 'typed')),
        engine      text CHECK ((kind = 'machine') = (engine IS NOT NULL)),
        language    text,
        by_party    uuid REFERENCES identity.party (id),
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by text DEFAULT governance.current_actor()
    );
    CREATE INDEX voice_transcript_voice ON service.voice_transcript (voice_id, created_at DESC);
    CREATE TRIGGER voice_transcript_append_only BEFORE UPDATE OR DELETE
        ON service.voice_transcript FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER voice_transcript_audit AFTER INSERT ON service.voice_transcript
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT ON service.voice_transcript TO upp_app;
    ALTER TABLE service.voice_transcript ENABLE ROW LEVEL SECURITY;
    -- Read with the voice note. Team members type a transcript; the engine writes as the
    -- caller who uploaded the note, so the reporter may insert a machine transcript for
    -- their own note too.
    CREATE POLICY voice_transcript_read ON service.voice_transcript FOR SELECT TO upp_app
        USING (EXISTS (SELECT 1 FROM service.issue_voice v WHERE v.id = voice_id));
    CREATE POLICY voice_transcript_team ON service.voice_transcript FOR INSERT TO upp_app
        WITH CHECK (EXISTS (SELECT 1 FROM service.issue_voice v WHERE v.id = voice_id
            AND service.issue_in_scope(v.issue_id,
                                       (SELECT governance.team_entities())::uuid[])));
    CREATE POLICY voice_transcript_machine ON service.voice_transcript FOR INSERT TO upp_app
        WITH CHECK (kind = 'machine' AND EXISTS (SELECT 1 FROM service.issue_voice v
            WHERE v.id = voice_id AND v.by_party = (SELECT governance.actor_party())));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
