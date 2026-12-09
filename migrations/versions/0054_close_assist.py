"""Close proposals: the bank matches the close computes and the variance explanations AI
drafts, each accepted or discarded by a named person (decision 0059, AI register A25 and
A27).

- `close.proposal`: one row per proposal on a close task, append-only. A `match` names an
  unmatched bank line and the postings that add to it, with the computed reason; an
  `explanation` names a flagged account. Where AI wrote the words, the ledger action is
  named (`ai.action`); a match proposal stands without AI, since the matching is computed.
- `close.proposal_decision`: the person's answer, once per proposal, append-only. Only a
  person decides (no organization, no agent).
- The fair housing wording log gains the surface `report`: close commentary is read by
  owners and investors (D06 §06), so every draft passes the wording guard under its own
  surface rather than borrowing another's.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-09
"""

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    ALTER TABLE fairhousing.wording_check DROP CONSTRAINT wording_check_surface_check;
    ALTER TABLE fairhousing.wording_check ADD CONSTRAINT wording_check_surface_check CHECK (
        surface IN ('broadcast', 'message', 'digest', 'survey', 'poll', 'amenity',
                    'community', 'criteria', 'report'));

    CREATE TABLE close.proposal (
        id               uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        task_id          uuid NOT NULL REFERENCES close.task (id),
        kind             text NOT NULL CHECK (kind IN ('match', 'explanation')),
        account_id       integer,
        bank_line_id     uuid REFERENCES ledger.bank_line (id),
        transaction_ids  integer[],
        reason           text NOT NULL CHECK (btrim(reason) <> ''),
        ai_action_id     uuid REFERENCES ai.action (id),
        created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
        created_by       text DEFAULT governance.current_actor(),
        CONSTRAINT proposal_shape CHECK (
            (kind = 'match' AND bank_line_id IS NOT NULL
                AND cardinality(transaction_ids) >= 1 AND account_id IS NULL)
            OR (kind = 'explanation' AND account_id IS NOT NULL AND ai_action_id IS NOT NULL
                AND bank_line_id IS NULL AND transaction_ids IS NULL))
    );
    CREATE INDEX proposal_task ON close.proposal (task_id, created_at);
    COMMENT ON TABLE close.proposal IS
        'What the close proposes for a person to accept or discard: a computed bank match '
        '(A25; AI may explain it) or an AI-drafted variance explanation (A27). Proposals '
        'never change the books or the reconciliation by themselves.';
    CREATE TRIGGER proposal_append_only BEFORE UPDATE OR DELETE ON close.proposal
        FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    CREATE TABLE close.proposal_decision (
        id           uuid PRIMARY KEY DEFAULT governance.uuid_v7(),
        proposal_id  uuid NOT NULL UNIQUE REFERENCES close.proposal (id),
        decision     text NOT NULL CHECK (decision IN ('accepted', 'discarded')),
        by_party     uuid NOT NULL REFERENCES identity.party (id),
        note         text,
        at           timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TRIGGER proposal_decision_append_only BEFORE UPDATE OR DELETE
        ON close.proposal_decision FOR EACH ROW EXECUTE FUNCTION close.refuse_change();

    CREATE FUNCTION close.check_decision() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT close.is_person(NEW.by_party) THEN
            RAISE EXCEPTION 'a proposal is accepted or discarded by a person';
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER proposal_decision_person BEFORE INSERT ON close.proposal_decision
        FOR EACH ROW EXECUTE FUNCTION close.check_decision();

    GRANT SELECT ON close.proposal, close.proposal_decision TO upp_app, upp_ledger_writer;
    GRANT INSERT ON close.proposal, close.proposal_decision TO upp_ledger_writer;
    ALTER TABLE close.proposal ENABLE ROW LEVEL SECURITY;
    ALTER TABLE close.proposal_decision ENABLE ROW LEVEL SECURITY;
    CREATE POLICY proposal_team ON close.proposal FOR SELECT TO upp_app
        USING (close.task_in_scope(task_id));
    CREATE POLICY proposal_decision_team ON close.proposal_decision FOR SELECT TO upp_app
        USING (close.task_in_scope((SELECT task_id FROM close.proposal p
                                     WHERE p.id = proposal_id)));
    CREATE POLICY proposal_writer ON close.proposal TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    CREATE POLICY proposal_decision_writer ON close.proposal_decision TO upp_ledger_writer
        USING (true) WITH CHECK (true);
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
