"""Roles in the database (decision 0040).

The feature catalog lives in code, because features are code. `sync_catalog` writes it to
access.feature so grants can reference it; it runs in migration 0037 and in every later
migration that adds or changes a feature. `seed_roles` writes the starting roles once:
a role an administrator has changed is never overwritten.

`rights_of` reads the acting person's effective rights from the database: every role
they are assigned in force, every enabled grant, the rights of all their roles together."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from upp.access.catalog import FEATURES
from upp.access.roles import ROLES


def sync_catalog(conn: Connection) -> None:
    """Make access.feature match the catalog. A feature gone from the code is marked
    removed, never deleted, so grants that named it stay readable."""
    for i, f in enumerate(FEATURES):
        conn.execute(
            text(
                "INSERT INTO access.feature (key, module, name, door, functions, status, "
                "actions, delete_means, route, position) VALUES (:key, :module, :name, :door, "
                ":functions, :status, :actions, :delete_means, :route, :position) "
                "ON CONFLICT (key) DO UPDATE SET module = EXCLUDED.module, "
                "name = EXCLUDED.name, door = EXCLUDED.door, functions = EXCLUDED.functions, "
                "status = EXCLUDED.status, actions = EXCLUDED.actions, "
                "delete_means = EXCLUDED.delete_means, route = EXCLUDED.route, "
                "position = EXCLUDED.position, removed_at = NULL"
            ),
            {
                "key": f.key,
                "module": f.module,
                "name": f.name,
                "door": f.door,
                "functions": list(f.functions),
                "status": f.status,
                "actions": f.actions,
                "delete_means": f.delete_means or None,
                "route": f.route or None,
                "position": i,
            },
        )
    conn.execute(
        text(
            "UPDATE access.feature SET removed_at = clock_timestamp() "
            "WHERE removed_at IS NULL AND NOT (key = ANY(:keys))"
        ),
        {"keys": [f.key for f in FEATURES]},
    )


def seed_roles(conn: Connection) -> None:
    """Insert each starting role that is not yet in the database, with its grants."""
    for r in ROLES:
        role_id = conn.execute(
            text(
                "INSERT INTO access.role (key, name, door, scope, summary, focus, seeded) "
                "VALUES (:key, :name, :door, :scope, :summary, :focus, true) "
                "ON CONFLICT (key) DO NOTHING RETURNING id"
            ),
            {
                "key": r.key,
                "name": r.name,
                "door": r.door,
                "scope": r.scope,
                "summary": r.summary,
                "focus": list(r.focus),
            },
        ).scalar()
        if role_id is None:
            continue
        for key, rights in r.rights().items():
            conn.execute(
                text(
                    "INSERT INTO access.grant (role_id, feature_key, enabled, can_view, "
                    "can_add, can_edit, can_delete) VALUES (:r, :k, true, :v, :a, :e, :d)"
                ),
                {
                    "r": role_id,
                    "k": key,
                    "v": "V" in rights,
                    "a": "A" in rights,
                    "e": "E" in rights,
                    "d": "D" in rights,
                },
            )


def grant_new_feature(conn: Connection, key: str) -> None:
    """Give a feature added after the roles were seeded to each seeded role whose starting
    rights include it, where the role holds no grant for it yet. A role's other grants, and
    any role an administrator made, are left as they are."""
    for r in ROLES:
        rights = r.rights().get(key)
        if not rights:
            continue
        conn.execute(
            text(
                "INSERT INTO access.grant (role_id, feature_key, enabled, can_view, can_add, "
                "can_edit, can_delete) SELECT ro.id, :k, true, :v, :a, :e, :d "
                "FROM access.role ro WHERE ro.key = :role AND ro.seeded "
                "AND NOT EXISTS (SELECT 1 FROM access.grant g WHERE g.role_id = ro.id "
                "AND g.feature_key = :k)"
            ),
            {
                "k": key,
                "role": r.key,
                "v": "V" in rights,
                "a": "A" in rights,
                "e": "E" in rights,
                "d": "D" in rights,
            },
        )


@dataclass(frozen=True)
class Held:
    """What the acting person holds: rights by feature, and the roles behind them."""

    rights: dict[str, str]
    roles: list[dict]

    @property
    def scope(self) -> str:
        """The widest scope among the person's roles."""
        order = ("portfolio", "district", "property", "own")
        scopes = [r["scope"] for r in self.roles] or ["own"]
        return min(scopes, key=order.index)

    @property
    def focus(self) -> tuple[str, ...]:
        out: list[str] = []
        for r in self.roles:
            out += [m for m in r["focus"] if m not in out]
        return tuple(out)

    def can(self, feature: str, right: str = "V") -> bool:
        return right in self.rights.get(feature, "")


# A team member with no role assigned yet holds this role's rights, as defined in the role
# editor, until an administrator assigns one (decision 0038, ruling held for veto). It keeps
# every team member who signed in before roles existed working as before.
DEFAULT_TEAM_ROLE = "property_manager"


def rights_of(session: Session, is_team: bool = False) -> Held:
    """The acting person's effective rights, under their own session."""
    rights = {
        row.feature_key: row.rights
        for row in session.execute(text("SELECT feature_key, rights FROM access.my_rights()"))
    }
    roles = [
        dict(row._mapping)
        for row in session.execute(
            text("SELECT DISTINCT role_id, key, name, door, scope, focus FROM access.my_roles()")
        )
    ]
    if not roles and is_team:
        row = session.execute(
            text(
                "SELECT id AS role_id, key, name, door, scope, focus FROM access.role "
                "WHERE key = :k AND retired_at IS NULL"
            ),
            {"k": DEFAULT_TEAM_ROLE},
        ).one_or_none()
        if row is not None:
            roles = [dict(row._mapping)]
            rights = role_rights(session, row.role_id)
    return Held(rights, roles)


def role_rights(session: Session, role_id) -> dict[str, str]:
    """One role's enabled rights by feature, as the role editor saved them."""
    out = {}
    for g in session.execute(
        text(
            "SELECT g.feature_key, g.can_view, g.can_add, g.can_edit, g.can_delete "
            "FROM access.grant g JOIN access.feature f ON f.key = g.feature_key "
            "WHERE g.role_id = :r AND g.enabled AND g.can_view AND f.removed_at IS NULL"
        ),
        {"r": role_id},
    ):
        out[g.feature_key] = "".join(
            x
            for x, on in zip("VAED", (g.can_view, g.can_add, g.can_edit, g.can_delete), strict=True)
            if on
        )
    return out


def assign_role(session: Session, party_id, role_key: str, entity_id, start) -> None:
    """Give a person a role at an entity from `start`. Used by setup and the demo; the
    role editor writes the same row under the administrator's own session."""
    session.execute(
        text(
            "INSERT INTO access.assignment (party_id, role_id, entity_id, valid) "
            "SELECT :p, id, :e, tstzrange(:s, NULL) FROM access.role WHERE key = :k"
        ),
        {"p": party_id, "e": entity_id, "s": start, "k": role_key},
    )
