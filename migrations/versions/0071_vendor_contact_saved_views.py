"""Vendor contact details and saved list views (decision 0078).

1. Ara 2026-12-10, note 7: a vendor carries its full business contact record: mailing
   address (line 1, line 2, city, state or province, postal code, country), fax, an after-
   hours phone and its primary contact (name, title, phone, email). The people who sign in
   for a vendor stay on service.vendor_contact (decision 0066); these are the business's own
   details, kept on the vendor and audited by its existing trigger. (A CHECK on NULL passes,
   so `btrim(x) <> ''` alone refuses blanks and allows a missing value.)
2. Ara 2026-12-10, note 8: every register filters by a standard set of criteria the module
   defines, plus filters the person writes; a filtered list can be saved as a named view,
   for oneself or shared with the team. ui.saved_view keeps the view's query string, never
   rows, so a saved view always shows the record as it stands.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-11
"""

from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE service.vendor
        ADD COLUMN address_line1     text CHECK (btrim(address_line1) <> ''),
        ADD COLUMN address_line2     text CHECK (btrim(address_line2) <> ''),
        ADD COLUMN city              text CHECK (city IS NULL OR btrim(city) <> ''),
        ADD COLUMN region            text CHECK (region IS NULL OR region ~ '^[A-Z0-9]{1,3}$'),
        ADD COLUMN postal_code       text CHECK (postal_code IS NULL OR btrim(postal_code) <> ''),
        ADD COLUMN country           text NOT NULL DEFAULT 'US' CHECK (country ~ '^[A-Z]{2}$'),
        ADD COLUMN fax               text CHECK (fax IS NULL OR btrim(fax) <> ''),
        ADD COLUMN after_hours_phone text CHECK (btrim(after_hours_phone) <> ''),
        ADD COLUMN contact_name      text CHECK (btrim(contact_name) <> ''),
        ADD COLUMN contact_title     text CHECK (btrim(contact_title) <> ''),
        ADD COLUMN contact_phone     text CHECK (btrim(contact_phone) <> ''),
        ADD COLUMN contact_email     text CHECK (contact_email IS NULL
                                          OR contact_email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$');
    COMMENT ON COLUMN service.vendor.region IS
        'State or province code (USPS two letters, or the province code), from a list.';

    CREATE SCHEMA IF NOT EXISTS ui;
    GRANT USAGE ON SCHEMA ui TO upp_app;

    CREATE TABLE ui.saved_view (
        id          uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        party_id    uuid NOT NULL REFERENCES identity.party (id),
        module      text NOT NULL CHECK (module ~ '^[a-z_]{2,40}$'),
        name        text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 60),
        query       text NOT NULL CHECK (length(query) <= 2000),
        shared      boolean NOT NULL DEFAULT false,
        created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
        retired_at  timestamptz
    );
    CREATE UNIQUE INDEX saved_view_name ON ui.saved_view (party_id, module, lower(name))
        WHERE retired_at IS NULL;
    COMMENT ON TABLE ui.saved_view IS
        'A named, filtered list: the query string only. Retired, never deleted.';
    CREATE TRIGGER saved_view_refuse_delete BEFORE DELETE ON ui.saved_view
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_delete('Retire the view instead.');
    GRANT SELECT, INSERT, UPDATE ON ui.saved_view TO upp_app;

    ALTER TABLE ui.saved_view ENABLE ROW LEVEL SECURITY;
    CREATE POLICY saved_view_read ON ui.saved_view FOR SELECT TO upp_app
        USING (party_id = (SELECT governance.actor_party()) OR shared);
    CREATE POLICY saved_view_write ON ui.saved_view FOR INSERT TO upp_app
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    CREATE POLICY saved_view_own ON ui.saved_view FOR UPDATE TO upp_app
        USING (party_id = (SELECT governance.actor_party()))
        WITH CHECK (party_id = (SELECT governance.actor_party()));
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (ADR 0001).")
