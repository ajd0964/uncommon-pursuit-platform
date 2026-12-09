"""Service intake from any channel (decision 0060, AI Strategy PR AI-3, register A28).

- `service.intake`: a need as it reached us, in the person's own words, by text, email, a
  call, a voicemail, a letter or a word in person, before anyone has filed it. The words
  are kept exactly as received; the time it reached us is kept so the request's response
  clock runs from arrival, not from when the team got to it (D02 §06, D16 §03 Rule 2).
- `service.intake_outcome`: what a named team member did with it: filed it as a service
  request, or closed it with the reason (not a service need, or already filed). One
  outcome per intake. Both tables are append-only.

AI proposes the category, a one-line summary and the one question to ask; the proposal is
an ordinary draft in the AI ledger (subject 'intake'). Safety, health, accommodation, fair
housing, legal and welfare words go to a person with no proposal at all. Intake works the
same with AI switched off.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-09
"""

from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE TABLE service.intake (
        id                 uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        property_id        uuid NOT NULL REFERENCES inventory.property_profile (entity_id),
        channel            service.channel NOT NULL,
        their_words        text NOT NULL CHECK (btrim(their_words) <> ''
                               AND char_length(their_words) <= 20000),
        party_id           uuid REFERENCES identity.party (id),
        agreement_id       uuid REFERENCES agreement.agreement (id),
        source_message_id  uuid REFERENCES comms.message (id),
        received_at        timestamptz NOT NULL,
        recorded_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
        recorded_by        text NOT NULL DEFAULT governance.current_actor(),
        CHECK (received_at <= recorded_at + interval '1 minute')
    );
    CREATE INDEX intake_property ON service.intake (property_id, received_at);
    CREATE INDEX intake_source ON service.intake (source_message_id);
    COMMENT ON TABLE service.intake IS
        'A need as it reached us, in the person''s own words, before it is filed. The '
        'request filed from it keeps received_at as its reported time, so its clock runs '
        'from arrival.';
    CREATE TRIGGER intake_append_only BEFORE UPDATE OR DELETE ON service.intake
        FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER intake_audit AFTER INSERT ON service.intake
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT ON service.intake TO upp_app;
    ALTER TABLE service.intake ENABLE ROW LEVEL SECURITY;
    CREATE POLICY intake_team ON service.intake TO upp_app
        USING (property_id = ANY ((SELECT governance.team_entities())::uuid[]))
        WITH CHECK (property_id = ANY ((SELECT governance.team_entities())::uuid[]));

    CREATE TABLE service.intake_outcome (
        intake_id     uuid PRIMARY KEY REFERENCES service.intake (id),
        issue_id      uuid UNIQUE REFERENCES service.service_issue (id),
        closed_reason text CHECK (closed_reason IS NULL OR btrim(closed_reason) <> ''),
        decided_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
        decided_by    text NOT NULL DEFAULT governance.current_actor(),
        CHECK ((issue_id IS NULL) <> (closed_reason IS NULL))
    );
    COMMENT ON TABLE service.intake_outcome IS
        'What a named team member did with an intake: filed it as a request or closed it '
        'with the reason. One outcome per intake; never changed.';
    CREATE TRIGGER intake_outcome_append_only BEFORE UPDATE OR DELETE
        ON service.intake_outcome FOR EACH ROW EXECUTE FUNCTION governance.refuse_change();
    CREATE TRIGGER intake_outcome_audit AFTER INSERT ON service.intake_outcome
        FOR EACH ROW EXECUTE FUNCTION governance.audit_row();
    GRANT SELECT, INSERT ON service.intake_outcome TO upp_app;
    ALTER TABLE service.intake_outcome ENABLE ROW LEVEL SECURITY;
    CREATE POLICY intake_outcome_team ON service.intake_outcome TO upp_app
        USING (EXISTS (SELECT 1 FROM service.intake n WHERE n.id = intake_id))
        WITH CHECK (EXISTS (SELECT 1 FROM service.intake n WHERE n.id = intake_id));
    """
    )
    from upp.access.store import grant_new_feature, sync_catalog

    conn = op.get_bind()
    sync_catalog(conn)
    grant_new_feature(conn, "service.intake")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
