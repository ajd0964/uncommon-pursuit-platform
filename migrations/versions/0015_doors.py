"""What the first two doors (team console and resident portal) need from the database.

- governance.document_content: the bytes of a filed document, held in the database until
  the deployment enabler (E06) wires object storage. The digest must match the document
  row, and content is never changed or deleted.
- agreement.welcome_moment: the lease execution call and email the team owes the resident
  on the day the lease is executed (D03 v94, Moment Two: Lease Execution).
- agreement.my_homes(): a signed-in resident's own home: the community, the home site, the
  lease status, what they owe and the deposit held. A resident cannot read the ledger, the
  space tree or the filed document rows, so these are answered by definer functions that
  check the person first.
- agreement.signing_packet(agreement): the exact document a lessee is asked to sign, with
  its digest, only to a lessee on that agreement.
- service.my_updates(): what the team has told a resident about the requests they reported
  (the response and resolution notes), without opening the team's working record.
- agreement.activate_when_signed(agreement): moves a lease from pending signature to
  active once every lessee has signed its current terms. A lessee may call it after
  signing; the transition trigger still refuses an unsigned lease.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-06
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    -- Document content ---------------------------------------------------------------------

    CREATE TABLE governance.document_content (
        document_id  uuid PRIMARY KEY REFERENCES governance.document (id),
        content      bytea NOT NULL,
        stored_at    timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    COMMENT ON TABLE governance.document_content IS
        'The bytes of a filed document until object storage is wired (E06). The SHA-256 of '
        'the content must equal the document row''s digest. Never changed or deleted.';

    CREATE FUNCTION governance.check_document_content() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        expected bytea;
        expected_size bigint;
    BEGIN
        SELECT sha256, byte_size INTO expected, expected_size
          FROM governance.document WHERE id = NEW.document_id;
        IF expected IS NULL OR sha256(NEW.content) <> expected
           OR length(NEW.content) <> expected_size THEN
            RAISE EXCEPTION 'content does not match the filed document''s digest'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER document_content_check
        BEFORE INSERT ON governance.document_content
        FOR EACH ROW EXECUTE FUNCTION governance.check_document_content();
    CREATE TRIGGER document_content_append_only
        BEFORE UPDATE OR DELETE ON governance.document_content
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();

    GRANT SELECT, INSERT ON governance.document_content TO upp_app;
    ALTER TABLE governance.document_content ENABLE ROW LEVEL SECURITY;
    CREATE POLICY document_content_team ON governance.document_content TO upp_app
        USING (EXISTS (SELECT 1 FROM governance.document d WHERE d.id = document_id))
        WITH CHECK (EXISTS (SELECT 1 FROM governance.document d WHERE d.id = document_id));

    -- Moment Two: the lease execution call and email (D03 v94) ------------------------------

    CREATE TABLE agreement.welcome_moment (
        id            uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        agreement_id  uuid NOT NULL REFERENCES agreement.agreement (id),
        moment        text NOT NULL CHECK (moment IN ('lease_execution_call',
                                                      'lease_execution_email')),
        done_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        by_party      uuid REFERENCES identity.party (id),
        note          text,
        recorded_by   text DEFAULT governance.current_actor(),
        UNIQUE (agreement_id, moment)
    );
    COMMENT ON TABLE agreement.welcome_moment IS
        'Moment Two of the Welcome Home experience (D03 v94): a phone call and an email on '
        'the same business day the lease is executed. Append-only.';
    CREATE TRIGGER welcome_moment_append_only
        BEFORE UPDATE OR DELETE ON agreement.welcome_moment
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER welcome_moment_audit AFTER INSERT ON agreement.welcome_moment
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();

    GRANT SELECT, INSERT ON agreement.welcome_moment TO upp_app;
    ALTER TABLE agreement.welcome_moment ENABLE ROW LEVEL SECURITY;
    CREATE POLICY welcome_moment_team ON agreement.welcome_moment TO upp_app
        USING (agreement.in_scope(agreement_id, (SELECT governance.team_entities())::uuid[]))
        WITH CHECK (agreement.in_scope(agreement_id,
                                       (SELECT governance.team_entities())::uuid[]));

    -- The resident's own home ---------------------------------------------------------------

    CREATE FUNCTION agreement.my_homes()
    RETURNS TABLE (
        agreement_id      uuid,
        reference         text,
        status            agreement.agreement_status,
        property_id       uuid,
        community         text,
        home_site         text,
        time_zone         text,
        starts_on         date,
        monthly_total     numeric,
        balance           numeric,
        deposit_held      numeric,
        awaiting_my_signature boolean
    )
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        WITH me AS (SELECT governance.actor_party() AS party)
        SELECT a.id, a.reference, a.status, a.property_id,
               coalesce(e.display_name, e.legal_name),
               (SELECT sp.code FROM agreement.agreement_space s
                  JOIN inventory.space sp ON sp.id = s.space_id
                 WHERE s.agreement_id = a.id ORDER BY sp.code LIMIT 1),
               pp.time_zone,
               (SELECT lower(v.term) FROM agreement.current_version(a.id) v),
               (SELECT coalesce(sum(cs.amount), 0) FROM agreement.charge_schedule cs
                 WHERE cs.agreement_id = a.id AND cs.frequency = 'monthly'
                   AND cs.effective @> current_date),
               (SELECT coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j
                 WHERE j.agreement_id = a.id AND j.account_type = 'RECEIVABLE'),
               (SELECT -coalesce(sum(j.signed_amount), 0) FROM ledger.journal_line j
                  JOIN ledger.account acc ON acc.id = j.account_id
                 WHERE j.agreement_id = a.id
                   AND lower(acc.name) = 'security deposits held'),
               a.status = 'pending_signature'
                 AND NOT EXISTS (SELECT 1 FROM agreement.signature sg
                                  WHERE sg.term_version_id = (SELECT v.id FROM
                                        agreement.current_version(a.id) v)
                                    AND sg.party_id = me.party)
          FROM me
          JOIN agreement.agreement_party ap ON ap.party_id = me.party AND ap.role = 'lessee'
          JOIN agreement.agreement a ON a.id = ap.agreement_id
          JOIN entity.entity e ON e.id = a.property_id
          JOIN inventory.property_profile pp ON pp.entity_id = a.property_id
         WHERE me.party IS NOT NULL
           AND a.status NOT IN ('cancelled')
           AND (upper_inf(ap.valid) OR upper(ap.valid) > current_date)
         ORDER BY a.status = 'ended', a.created_at DESC
    $$;
    REVOKE ALL ON FUNCTION agreement.my_homes() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION agreement.my_homes() TO upp_app;

    -- The document a lessee is asked to sign -------------------------------------------------

    CREATE FUNCTION agreement.signing_packet(p_agreement uuid)
    RETURNS TABLE (
        term_version_id  uuid,
        version          integer,
        document_id      uuid,
        title            text,
        media_type       text,
        sha256           bytea,
        content          bytea,
        signed_by_me     boolean
    )
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT v.id, v.version, d.id, d.title, d.media_type, d.sha256, c.content,
               EXISTS (SELECT 1 FROM agreement.signature s
                        WHERE s.term_version_id = v.id
                          AND s.party_id = governance.actor_party())
          FROM agreement.current_version(p_agreement) v
          JOIN governance.document d ON d.id = v.document_id
          JOIN governance.document_content c ON c.document_id = d.id
         WHERE v.id IS NOT NULL
           AND EXISTS (SELECT 1 FROM agreement.agreement_party ap
                        WHERE ap.agreement_id = p_agreement AND ap.role = 'lessee'
                          AND ap.party_id = governance.actor_party())
    $$;
    REVOKE ALL ON FUNCTION agreement.signing_packet(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION agreement.signing_packet(uuid) TO upp_app;

    -- Activation on the last signature -----------------------------------------------------

    CREATE FUNCTION agreement.activate_when_signed(p_agreement uuid) RETURNS boolean
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
        a agreement.agreement%ROWTYPE;
    BEGIN
        SELECT * INTO a FROM agreement.agreement WHERE id = p_agreement FOR UPDATE;
        IF NOT FOUND THEN
            RETURN false;
        END IF;
        IF NOT (agreement.party_on(a.id, governance.actor_party())
                OR a.property_id = ANY (governance.team_entities())) THEN
            RAISE EXCEPTION 'not a party to this agreement or its property''s team'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF a.status = 'pending_signature' AND agreement.fully_signed(a.id) THEN
            UPDATE agreement.agreement SET status = 'active' WHERE id = a.id;
            RETURN true;
        END IF;
        RETURN a.status = 'active';
    END $$;
    REVOKE ALL ON FUNCTION agreement.activate_when_signed(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION agreement.activate_when_signed(uuid) TO upp_app;

    -- What the resident has been told --------------------------------------------------------

    CREATE FUNCTION service.my_updates()
    RETURNS TABLE (issue_id uuid, kind text, note text, at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT e.issue_id, e.kind::text, e.note, e.at
          FROM service.issue_event e
          JOIN service.service_issue i ON i.id = e.issue_id
         WHERE i.party_id = governance.actor_party()
           AND e.kind::text IN ('responded', 'resolved')
           AND e.note IS NOT NULL
         ORDER BY e.at
    $$;
    REVOKE ALL ON FUNCTION service.my_updates() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION service.my_updates() TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
