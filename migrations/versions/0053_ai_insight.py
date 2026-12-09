"""AI insight on the record, and the team copilot's first answer: the brief before an
interaction (decision 0058, AI Strategy PR AI-2).

An L0 feature reads and answers; it sends nothing and nobody approves it, so its ledger row
is `answered`, not `drafted`, and never enters the review queue. Every answer is kept with
the facts it was given (as a digest) and the lines it returned.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-09
"""

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE ai.action DROP CONSTRAINT action_status_check;
    ALTER TABLE ai.action ADD CONSTRAINT action_status_check CHECK (status IN ('drafted',
        'answered', 'escalated', 'refused', 'failed'));
    ALTER TABLE ai.action ADD CONSTRAINT action_answer_has_text CHECK (status <> 'answered'
        OR output_text IS NOT NULL);
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "ai.copilot")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
