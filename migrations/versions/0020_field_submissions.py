"""Field actions saved on the phone and sent later (decision 0022).

A field action made with no signal is kept on the phone and sent when signal returns. Each
carries an id made on the phone and the time the phone recorded it. service.field_submission
keeps one row per id, so an action sent twice is recorded once, and keeps both the phone's
time and the time the server received it, so any gap between the two stays visible.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-07
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE service.field_submission (
        client_id    uuid PRIMARY KEY,
        party_id     uuid NOT NULL REFERENCES identity.party (id),
        path         text NOT NULL CHECK (path LIKE '/field/%'),
        phone_at     timestamptz,
        used_at      timestamptz NOT NULL,
        received_at  timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TRIGGER field_submission_append_only BEFORE UPDATE OR DELETE
        ON service.field_submission FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    GRANT SELECT, INSERT ON service.field_submission TO upp_app;
    ALTER TABLE service.field_submission ENABLE ROW LEVEL SECURITY;
    CREATE POLICY field_submission_own ON service.field_submission TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
