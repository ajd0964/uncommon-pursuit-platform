"""Entry gaps found by entering a new item of every record type (decision 0082).

1. identity.invitation opens to the resident and team doors. The vendor portal's one-time
   link (decision 0066) is how a household member gets a resident portal sign-in, so a new
   lease can be signed, and how a new team member gets a console sign-in. The team never
   knows the password.
2. The feature catalog: Team Members And Access and Bank Accounts And Reconciliation gain
   their screens (routes), synced to access.feature.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-11
"""

from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE identity.invitation DROP CONSTRAINT invitation_door_check;
    ALTER TABLE identity.invitation ADD CONSTRAINT invitation_door_check
        CHECK (door IN ('vendor', 'resident', 'team'));
    """
    )
    from upp.access.store import sync_catalog

    sync_catalog(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
