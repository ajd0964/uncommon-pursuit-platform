"""The canon library and the Experience Delivery page (decision 0065).

The governing canon documents, loaded from the Artifacts root as read-only text, word for
word, each version kept beside the file it came from and that file's SHA-256.

1. canon.document. One row per document version (D02 v157). Append-only: a new version is
   a new row, and the current version of a document is its highest loaded version
   (canon.current). Nothing is edited or deleted.
2. canon.passage. Every paragraph of a version in order, with its section, the headings
   above it and its style. Append-only. A generated tsvector carries Postgres full-text
   search, so a passage can be found and cited without any outside index.
3. Team members read the library; loading is guarded in the console by `admin.canon`
   (the Principal). Neither door role outside the team reads it: the canon is marked
   Confidential.
4. Access catalog: `experience.delivery` (every team role reads it) and `admin.canon`.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-09
"""

from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE SCHEMA canon;
    GRANT USAGE ON SCHEMA canon TO upp_app;

    CREATE TABLE canon.document (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        doc_key        text NOT NULL CHECK (doc_key ~ '^(FC|TE|D[0-9]{2})_[A-Za-z]+$'),
        code           text NOT NULL,
        version        integer NOT NULL CHECK (version > 0),
        dated          date NOT NULL,
        label          text NOT NULL DEFAULT '',
        title          text NOT NULL CHECK (title <> ''),
        tagline        text NOT NULL DEFAULT '',
        purpose        text NOT NULL DEFAULT '',
        source_name    text NOT NULL,
        source_sha256  text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
        passages       integer NOT NULL CHECK (passages > 0),
        loaded_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
        loaded_by      text DEFAULT governance.current_actor(),
        UNIQUE (doc_key, version),
        UNIQUE (source_sha256)
    );
    COMMENT ON TABLE canon.document IS
        'One version of one governing canon document, loaded word for word from the Artifacts '
        'root (decision 0065). Append-only; the highest version of a doc_key is current.';
    CREATE TRIGGER document_append_only BEFORE UPDATE OR DELETE ON canon.document
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE TABLE canon.passage (
        id             uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        document_id    uuid NOT NULL REFERENCES canon.document (id),
        ordinal        integer NOT NULL CHECK (ordinal > 0),
        section        text CHECK (section ~ '^[0-9]{2,}[A-Z]?$'),
        section_title  text,
        path           text[] NOT NULL DEFAULT '{}',
        style          text NOT NULL CHECK (style IN
                           ('heading1', 'heading2', 'heading3', 'heading4', 'text', 'list',
                            'table', 'meta')),
        body           text NOT NULL CHECK (body <> ''),
        list_format    text,
        list_level     integer NOT NULL DEFAULT 0,
        search         tsvector GENERATED ALWAYS AS (
                           setweight(to_tsvector('english', coalesce(section_title, '')), 'B')
                           || setweight(to_tsvector('english', body), 'A')) STORED,
        UNIQUE (document_id, ordinal)
    );
    COMMENT ON TABLE canon.passage IS
        'Every paragraph of a canon document version, in order, exactly as written. '
        'Append-only. Bold and italic are not carried; the words are.';
    CREATE INDEX passage_search ON canon.passage USING gin (search);
    CREATE TRIGGER passage_append_only BEFORE UPDATE OR DELETE ON canon.passage
        FOR EACH ROW EXECUTE FUNCTION identity.refuse_change();

    CREATE VIEW canon.current WITH (security_invoker = true) AS
        SELECT DISTINCT ON (doc_key) *
          FROM canon.document
         ORDER BY doc_key, version DESC;

    GRANT SELECT, INSERT ON canon.document, canon.passage TO upp_app;
    GRANT SELECT ON canon.current TO upp_app;

    -- Team members only: a resident, guest or vendor session reads nothing here.
    ALTER TABLE canon.document ENABLE ROW LEVEL SECURITY;
    CREATE POLICY document_team ON canon.document TO upp_app
        USING (cardinality((SELECT governance.team_entities())) > 0)
        WITH CHECK (cardinality((SELECT governance.team_entities())) > 0);
    ALTER TABLE canon.passage ENABLE ROW LEVEL SECURITY;
    CREATE POLICY passage_team ON canon.passage TO upp_app
        USING (cardinality((SELECT governance.team_entities())) > 0)
        WITH CHECK (cardinality((SELECT governance.team_entities())) > 0);
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "experience.delivery")
    grant_new_feature(conn, "admin.canon")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
