"""A request worked on site (decision 0021).

The field steps of a service request are events on the request's own append-only history:
arrived, what was found, parts used and the resident's sign-off (or the note left at the
door). Photos taken before and after the work are kept in service.issue_photo, append-only
like the history, so a resolved request carries its proof of work.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-07
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE service.issue_event DROP CONSTRAINT issue_event_kind_check;
    ALTER TABLE service.issue_event ADD CONSTRAINT issue_event_kind_check CHECK (kind IN (
        'acknowledged', 'responded', 'assigned', 'update', 'resolved', 'reopened',
        'cancelled', 'arrived', 'found', 'parts', 'signed', 'note_left'));

    CREATE TABLE service.issue_photo (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        issue_id     uuid NOT NULL REFERENCES service.service_issue (id),
        stage        text NOT NULL CHECK (stage IN ('before', 'after')),
        media_type   text NOT NULL CHECK (media_type IN ('image/jpeg', 'image/png',
                                                         'image/webp', 'image/heic')),
        content      bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 15000000),
        taken_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party     uuid REFERENCES identity.party (id),
        recorded_by  text DEFAULT governance.current_actor()
    );
    CREATE INDEX issue_photo_issue ON service.issue_photo (issue_id, stage, taken_at);
    CREATE TRIGGER issue_photo_append_only BEFORE UPDATE OR DELETE ON service.issue_photo
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    GRANT SELECT, INSERT ON service.issue_photo TO upp_app;
    ALTER TABLE service.issue_photo ENABLE ROW LEVEL SECURITY;
    CREATE POLICY issue_photo_team ON service.issue_photo TO upp_app
        USING (service.issue_in_scope(issue_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (service.issue_in_scope(issue_id,
                                           (SELECT governance.team_entities())::uuid[]));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
