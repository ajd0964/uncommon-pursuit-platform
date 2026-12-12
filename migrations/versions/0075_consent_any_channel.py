"""An opt-out recorded with no channel stops every channel (decision 0084; slop review O3).

`identity.consent` rows with no channel mean "every channel" (identity.has_consent has
always read them that way). `comms.may_reach`, which every sender asks, matched only rows
for the channel being used, so "stop all" was ignored. It now reads the latest row for the
purpose on that channel or on no channel, as has_consent does. Legal notices and SMS STOP
keep their rules.

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-12
"""

from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE OR REPLACE FUNCTION comms.may_reach(
        p_party uuid, p_purpose text, p_channel identity.channel)
    RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT CASE
            WHEN p_purpose = 'legal' THEN NOT (p_channel = 'sms' AND coalesce((
                SELECT NOT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose = 'sms_stop' AND channel = 'sms'
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), false))
            ELSE coalesce((
                SELECT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose IN (p_purpose, 'sms_stop')
                   AND (channel = p_channel OR (channel IS NULL AND purpose = p_purpose))
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), true)
                 AND NOT coalesce((
                SELECT NOT granted FROM identity.consent
                 WHERE party_id = p_party AND purpose = 'sms_stop' AND channel = p_channel
                 ORDER BY recorded_at DESC, id DESC LIMIT 1), false)
        END
    $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
