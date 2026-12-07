"""UUID v7 ordered within the millisecond (decision 0018).

governance.uuid_v7() filled the 12 bits after the version with random data, so two ids made
in the same millisecond sorted in random order. Every "ORDER BY id" that stands for "in the
order recorded" (the lessees on a lease, for one) was therefore unstable for rows written
together, and test_signing failed intermittently on the order of two lessees' names.

RFC 9562 §6.2 method 3 allows those 12 bits to carry the sub-millisecond fraction of the
timestamp. This takes the microseconds from clock_timestamp(), so ids made in sequence sort
in sequence unless two fall in the same microsecond. Existing ids are unchanged and still
sort before every new one; the format is still a valid version 7 UUID.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-07
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE OR REPLACE FUNCTION governance.uuid_v7() RETURNS uuid
    LANGUAGE plpgsql VOLATILE PARALLEL SAFE AS $$
    DECLARE
        us   bigint := floor(extract(epoch FROM clock_timestamp()) * 1000000);
        ms   bigint := us / 1000;
        frac integer := ((us % 1000) * 4096 / 1000)::integer;
        b    bytea  := uuid_send(gen_random_uuid());
    BEGIN
        b := overlay(b PLACING substring(int8send(ms) FROM 3) FROM 1 FOR 6);
        b := set_byte(b, 6, 112 | (frac >> 8));
        b := set_byte(b, 7, frac & 255);
        RETURN encode(b, 'hex')::uuid;
    END $$;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
