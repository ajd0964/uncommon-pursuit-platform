"""Foundation: domain schemas, time-ordered UUIDs and shared guard functions.

Revision ID: 0001
Revises:
Create Date: 2026-12-04
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
    CREATE EXTENSION IF NOT EXISTS btree_gist;

    -- One schema per domain of the core data model. Domains not yet built are created
    -- empty so grants and search paths are settled from the first migration.
    CREATE SCHEMA governance;
    CREATE SCHEMA entity;
    CREATE SCHEMA identity;
    CREATE SCHEMA inventory;
    CREATE SCHEMA agreement;
    CREATE SCHEMA ledger;
    CREATE SCHEMA service;

    -- Time-ordered UUID (RFC 9562 version 7), so keys sort by creation and records
    -- created offline sync without collision. PostgreSQL 16 has no built-in generator.
    CREATE FUNCTION governance.uuid_v7() RETURNS uuid
    LANGUAGE plpgsql VOLATILE PARALLEL SAFE AS $$
    DECLARE
        ms bigint := floor(extract(epoch FROM clock_timestamp()) * 1000);
        b  bytea  := uuid_send(gen_random_uuid());
    BEGIN
        b := overlay(b PLACING substring(int8send(ms) FROM 3) FROM 1 FOR 6);
        b := set_byte(b, 6, (get_byte(b, 6) & 15) | 112);
        RETURN encode(b, 'hex')::uuid;
    END $$;

    -- The acting user or process, set per transaction by the application with
    -- set_config('upp.actor', ..., true). NULL when unset.
    CREATE FUNCTION governance.current_actor() RETURNS text
    LANGUAGE sql STABLE AS $$
        SELECT nullif(current_setting('upp.actor', true), '')
    $$;

    -- Refuses DELETE on tables whose rows are retired, never removed.
    CREATE FUNCTION governance.refuse_delete() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% rows are never deleted', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation',
                  HINT = coalesce(TG_ARGV[0], 'Retire the row instead.');
    END $$;

    CREATE FUNCTION governance.touch_updated_at() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        NEW.updated_at := clock_timestamp();
        RETURN NEW;
    END $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
