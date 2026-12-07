"""The community's own particulars, for the community detail screen (decision 0014).

The property profile held only what the ledger and the calendar need (address,
jurisdiction, time zone, asset class). The cohort's community records carry more: the
property type and its documents (Yardi Breeze), site maps (Yardi Breeze MH), utility
recovery (ManageAmerica). These columns hold the facts a team member, owner or lender
expects on a community's page. All are optional: an unknown fact is shown as not yet on
file, never guessed.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-07
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TYPE inventory.utility_service AS ENUM (
        'community_billed', 'submetered', 'resident_direct', 'included', 'not_available'
    );

    ALTER TABLE inventory.property_profile
        ADD COLUMN opened_year     integer CHECK (opened_year BETWEEN 1800 AND 2200),
        ADD COLUMN acreage         numeric(9, 2) CHECK (acreage > 0),
        ADD COLUMN age_qualified   boolean,
        ADD COLUMN office_phone    text CHECK (office_phone IS NULL OR btrim(office_phone) <> ''),
        ADD COLUMN website         text CHECK (website IS NULL OR website ~ '^https://'),
        ADD COLUMN description     text CHECK (description IS NULL OR length(description) <= 2000),
        ADD COLUMN amenities       text[] NOT NULL DEFAULT '{}',
        ADD COLUMN water           inventory.utility_service,
        ADD COLUMN sewer           inventory.utility_service,
        ADD COLUMN electric        inventory.utility_service,
        ADD COLUMN gas             inventory.utility_service,
        ADD COLUMN trash           inventory.utility_service,
        ADD COLUMN profile_updated_at timestamptz;

    COMMENT ON COLUMN inventory.property_profile.amenities IS
        'What the community offers its residents, in the community''s own words.';
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
