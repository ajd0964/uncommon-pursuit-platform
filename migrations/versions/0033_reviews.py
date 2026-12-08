"""Reviews for every property (decision 0036).

Two records. `reputation.review` holds each review: from a resident in the portal, or an
online review the team brings in from a public site. A review's words and stars never
change; the property's reply is added beside it, once. `reputation.platform_rating` holds
dated readings of a property's headline rating and review count on each public site,
append-only like the market readings, so the trend is kept.

A resident can write a review of the community they live in and read their own; they never
see another household's.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-08
"""

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA reputation;
    GRANT USAGE ON SCHEMA reputation TO upp_app, upp_ledger_writer;

    CREATE TABLE reputation.review (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        source        text NOT NULL CHECK (source IN ('resident', 'google', 'facebook',
                          'yelp', 'bbb', 'other')),
        rating        smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
        title         text CHECK (title IS NULL OR length(title) <= 120),
        body          text CHECK (body IS NULL OR length(body) <= 4000),
        reviewer      text CHECK (reviewer IS NULL OR length(reviewer) <= 120),
        party_id      uuid REFERENCES identity.party (id),
        agreement_id  uuid REFERENCES agreement.agreement (id),
        link          text CHECK (link IS NULL OR link ~ '^https://'),
        reviewed_on   date NOT NULL CHECK (reviewed_on <= current_date),
        entered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        entered_by    text DEFAULT governance.current_actor(),
        response      text CHECK (response IS NULL OR btrim(response) <> ''),
        responded_at  timestamptz,
        responded_by  text,
        CHECK ((source = 'resident') = (party_id IS NOT NULL)),
        CHECK ((response IS NULL) = (responded_at IS NULL))
    );
    CREATE INDEX review_property ON reputation.review (property_id, reviewed_on DESC);

    -- A review's words and stars are what the reviewer said. Only the reply may be added,
    -- once.
    CREATE FUNCTION reputation.review_change() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'A review is never deleted.';
        END IF;
        IF (NEW.property_id, NEW.source, NEW.rating, NEW.title, NEW.body, NEW.reviewer,
            NEW.party_id, NEW.agreement_id, NEW.link, NEW.reviewed_on, NEW.entered_at,
            NEW.entered_by)
           IS DISTINCT FROM
           (OLD.property_id, OLD.source, OLD.rating, OLD.title, OLD.body, OLD.reviewer,
            OLD.party_id, OLD.agreement_id, OLD.link, OLD.reviewed_on, OLD.entered_at,
            OLD.entered_by) THEN
            RAISE EXCEPTION 'A review''s words and rating are never changed.';
        END IF;
        IF OLD.response IS NOT NULL THEN
            RAISE EXCEPTION 'This review already has a reply.';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER review_change BEFORE UPDATE OR DELETE ON reputation.review
        FOR EACH ROW EXECUTE FUNCTION reputation.review_change();
    CREATE TRIGGER review_audit AFTER INSERT OR UPDATE ON reputation.review
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    CREATE TABLE reputation.platform_rating (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id   uuid NOT NULL REFERENCES entity.entity (id),
        platform      text NOT NULL CHECK (platform IN ('google', 'facebook', 'yelp', 'bbb',
                          'other')),
        rating        numeric(2, 1) NOT NULL CHECK (rating BETWEEN 1 AND 5),
        review_count  integer NOT NULL CHECK (review_count >= 0),
        observed_on   date NOT NULL CHECK (observed_on <= current_date),
        source_note   text,
        entered_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        entered_by    text DEFAULT governance.current_actor()
    );
    CREATE INDEX platform_rating_latest
        ON reputation.platform_rating (property_id, platform, observed_on DESC, entered_at DESC);
    CREATE TRIGGER platform_rating_append_only BEFORE UPDATE OR DELETE
        ON reputation.platform_rating FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();
    CREATE TRIGGER platform_rating_audit AFTER INSERT ON reputation.platform_rating
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT, UPDATE ON reputation.review TO upp_app;
    GRANT SELECT, INSERT ON reputation.platform_rating TO upp_app;
    GRANT SELECT ON reputation.review, reputation.platform_rating TO upp_ledger_writer;

    ALTER TABLE reputation.review ENABLE ROW LEVEL SECURITY;
    CREATE POLICY review_team ON reputation.review TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY review_resident_read ON reputation.review FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()));
    CREATE POLICY review_resident_write ON reputation.review FOR INSERT TO upp_app
        WITH CHECK (source = 'resident'
                    AND party_id = (SELECT governance.actor_party())
                    AND response IS NULL
                    AND reviewed_on = current_date
                    AND agreement_id IN (SELECT h.agreement_id FROM agreement.my_homes() h
                                          WHERE h.property_id = review.property_id));
    CREATE POLICY review_writer ON reputation.review TO upp_ledger_writer
        USING (true) WITH CHECK (true);

    ALTER TABLE reputation.platform_rating ENABLE ROW LEVEL SECURITY;
    CREATE POLICY platform_rating_team ON reputation.platform_rating TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));
    CREATE POLICY platform_rating_writer ON reputation.platform_rating TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
