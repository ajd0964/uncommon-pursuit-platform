"""Request details: entry permission, best times and the resident's own photos (decision 0048).

- `service.issue_access`: how the resident wants us to come in (we may enter, call first, or
  they will be home), the times that suit them, pets in the home, and a note for the
  technician. Append-only: a change is a new row and the latest row is the one in force,
  so the record shows what the resident had told us when the technician arrived.
- Residents may add "before" photos to a request they reported while it is still open, and
  see the photos on their own requests.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-08
"""

from alembic import op

revision = "0043"
down_revision = "0042"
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
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
