"""Ask The Record (decision 0059): the team copilot's Ask screen joins the access catalog as
the route of `ai.copilot`. No schema change: answers are `answered` rows in the AI ledger
(decision 0058).

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-09
"""

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from upp.access.store import sync_catalog

    sync_catalog(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
