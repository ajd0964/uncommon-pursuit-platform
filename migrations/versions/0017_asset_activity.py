"""The asset record's activity trail (decision 0017).

The audit trail (governance.audit_event) is append-only and readable only by the owner
role: it carries no property column, so row-level security cannot scope it, and granting
the application role SELECT on it would show every property's changes to every session.
This function is the one door the console uses. It answers only for a property the
calling team member is scoped to (governance.team_entities(), the same test the row-level
policies apply), and only for the records that belong to that property: its leases, their
service requests, its documents and its own particulars.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-07
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
    CREATE FUNCTION governance.property_activity(p_property uuid, p_limit integer DEFAULT 12)
    RETURNS TABLE (occurred_at timestamptz, action text, table_name text, record_id uuid,
                   actor text, reason text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
        SELECT ae.occurred_at, ae.action, ae.table_name, ae.record_id, ae.actor, ae.reason
          FROM governance.audit_event ae
         WHERE p_property = ANY (governance.team_entities())
           AND ae.actor IS NOT NULL
           AND ae.action IN ('insert', 'update', 'delete', 'export')
           AND ((ae.table_name = 'agreement.agreement' AND ae.record_id IN
                  (SELECT a.id FROM agreement.agreement a WHERE a.property_id = p_property))
             OR (ae.table_name = 'service.service_issue' AND ae.record_id IN
                  (SELECT i.id FROM service.service_issue i WHERE i.property_id = p_property))
             OR (ae.table_name = 'governance.document' AND ae.record_id IN
                  (SELECT d.id FROM governance.document d WHERE d.entity_id = p_property))
             OR (ae.table_name = 'inventory.property_profile'
                 AND ae.record_id = p_property))
         ORDER BY ae.occurred_at DESC
         LIMIT least(greatest(p_limit, 1), 100)
    $$;

    REVOKE ALL ON FUNCTION governance.property_activity(uuid, integer) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION governance.property_activity(uuid, integer) TO upp_app;
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
