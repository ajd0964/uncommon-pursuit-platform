"""Roles And Permissions (decision 0040): the roles matrix and the role editor.

An administrator defines a role (name, door, scope, focus modules) and sets Enable, View,
Add, Edit and Delete on each feature of its door. The rail, the routes and the dashboard
follow those rights for everyone holding the role. Saving writes under the administrator's
own session, so row-level security confirms they hold Roles And Permissions, and every
change lands in the audit trail."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

from upp.access.catalog import DOORS
from upp.access.roles import SCOPES
from upp.access.store import role_rights
from upp.access.widgets import assemble
from upp.web.core import Door, form_of, go, page
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team/admin/roles")

DOOR_WORDS = {
    "team": "Team",
    "resident": "Residents",
    "guest": "Guests",
    "owner": "Owners",
    "investor": "Investors",
    "vendor": "Vendors",
}
RIGHT_WORDS = {"V": "View", "A": "Add", "E": "Edit", "D": "Delete"}


def _roles(d: Door) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT r.id, r.key, r.name, r.door, r.scope, r.summary, r.focus, r.seeded, "
            "r.retired_at, r.retired_reason, r.updated_at, "
            "(SELECT count(*) FROM access.assignment a WHERE a.role_id = r.id "
            " AND a.valid @> now()) AS holders, "
            "(SELECT count(*) FROM access.grant g WHERE g.role_id = r.id AND g.enabled "
            " AND g.can_view) AS features "
            "FROM access.role r ORDER BY r.retired_at IS NOT NULL, "
            "array_position(ARRAY['team','resident','guest','owner','investor','vendor'], "
            "r.door), r.created_at"
        )
    ]


def _features(d: Door, door: str | None = None) -> list[dict]:
    return [
        dict(r)
        for r in d.rows(
            "SELECT key, module, name, door, functions, status, actions, delete_means "
            "FROM access.feature WHERE removed_at IS NULL "
            "AND (CAST(:door AS text) IS NULL OR door = :door) ORDER BY position",
            door=door,
        )
    ]


def _modules(features: list[dict]) -> list[tuple[str, list[dict]]]:
    out: dict[str, list[dict]] = {}
    for f in features:
        out.setdefault(f["module"], []).append(f)
    return list(out.items())


@router.get("")
def roles_matrix(request: Request):
    with team_door(request) as d:
        roles = _roles(d)
        team_mods = _modules(_features(d, "team"))
        cells = {}
        for r in roles:
            rights = role_rights(d.session, r["id"])
            for mod, feats in team_mods:
                got = [rights.get(f["key"], "") for f in feats]
                n = sum(1 for g in got if g)
                letters = "".join(x for x in "VAED" if any(x in g for g in got))
                full = n and all(set(f["actions"]) <= set(rights.get(f["key"], "")) for f in feats)
                cells[(r["key"], mod)] = {
                    "n": n,
                    "of": len(feats),
                    "letters": letters,
                    "cls": "full" if full else ("some" if set(letters) - {"V"} else "view"),
                }
            r["dashboard"] = assemble(rights, r["scope"], tuple(r["focus"]))
        ctx = _base(d, "roles")
        return page(
            request,
            "team/roles.html",
            d,
            roles=roles,
            modules=[m for m, _ in team_mods],
            cells=cells,
            door_words=DOOR_WORDS,
            scopes=SCOPES,
            doors=DOORS,
            **ctx,
        )


@router.post("")
async def role_create(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        name = (form.get("name") or "").strip()
        door = form.get("door") or "team"
        scope = form.get("scope") or "property"
        if door != "team":
            scope = "own"
        if not name or door not in DOORS or scope not in SCOPES or len(name) > 60:
            return go("/team/admin/roles", "role_incomplete")
        key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "role"
        if not key[0].isalpha():
            key = "r_" + key
        base = key
        n = 2
        while d.value("SELECT 1 FROM access.role WHERE key = :k", k=key):
            key = f"{base}_{n}"
            n += 1
        copy = d.row("SELECT id, door, focus FROM access.role WHERE key = :k", k=form.get("copy"))
        role_id = d.value(
            "INSERT INTO access.role (key, name, door, scope, summary, focus) "
            "VALUES (:k, :n, :door, :scope, :summary, :focus) RETURNING id",
            k=key,
            n=name,
            door=door,
            scope=scope,
            summary=(form.get("summary") or "").strip()[:300] or None,
            focus=list(copy["focus"]) if copy and copy["door"] == door else [],
        )
        if copy and copy["door"] == door:
            d.session.execute(
                text(
                    "INSERT INTO access.grant (role_id, feature_key, enabled, can_view, "
                    "can_add, can_edit, can_delete) SELECT :r, feature_key, enabled, "
                    "can_view, can_add, can_edit, can_delete FROM access.grant "
                    "WHERE role_id = :c"
                ),
                {"r": role_id, "c": copy["id"]},
            )
        return go(f"/team/admin/roles/{key}", "role_created")


def _role(d: Door, key: str) -> dict:
    r = d.row("SELECT * FROM access.role WHERE key = :k", k=key)
    if r is None:
        raise HTTPException(404, "No such role.")
    return dict(r)


@router.get("/{key}")
def role_edit(request: Request, key: str):
    with team_door(request) as d:
        role = _role(d, key)
        features = _features(d, role["door"])
        grants = {
            g["feature_key"]: dict(g)
            for g in d.rows("SELECT * FROM access.grant WHERE role_id = :r", r=role["id"])
        }
        rights = role_rights(d.session, role["id"])
        dash = assemble(rights, role["scope"], tuple(role["focus"]))
        roles = _roles(d)
        holders = next((r["holders"] for r in roles if r["key"] == key), 0)
        ctx = _base(d, "roles")
        return page(
            request,
            "team/role.html",
            d,
            role=role,
            modules=_modules(features),
            grants=grants,
            rights=rights,
            dash=dash,
            roles=roles,
            holders=holders,
            door_words=DOOR_WORDS,
            right_words=RIGHT_WORDS,
            scopes=SCOPES,
            team_features=len(features),
            **ctx,
        )


@router.post("/{key}")
async def role_save(request: Request, key: str):
    """Save the role's details and every grant on its door, as the form shows them."""
    with team_door(request) as d:
        form = await form_of(request, d)
        role = _role(d, key)
        if role["retired_at"]:
            raise HTTPException(409, "This role is retired.")
        features = _features(d, role["door"])
        modules = {f["module"] for f in features}
        name = (form.get("name") or role["name"]).strip()[:60] or role["name"]
        scope = form.get("scope") if role["door"] == "team" else "own"
        if scope not in SCOPES:
            scope = role["scope"]
        focus = [m for m in modules if form.get(f"focus:{m}")]
        d.session.execute(
            text(
                "UPDATE access.role SET name = :n, scope = :s, focus = :f, summary = :sm "
                "WHERE id = :r"
            ),
            {
                "n": name,
                "s": scope,
                "f": sorted(focus, key=[f["module"] for f in features].index),
                "sm": (form.get("summary") or "").strip()[:300] or None,
                "r": role["id"],
            },
        )
        for f in features:
            k = f["key"]
            want = {x: bool(form.get(f"{x}:{k}")) and x in f["actions"] for x in "VAED"}
            if want["A"] or want["E"] or want["D"]:
                want["V"] = True
            enabled = bool(form.get(f"on:{k}"))
            d.session.execute(
                text(
                    "INSERT INTO access.grant (role_id, feature_key, enabled, can_view, "
                    "can_add, can_edit, can_delete) VALUES (:r, :k, :on, :v, :a, :e, :d) "
                    "ON CONFLICT (role_id, feature_key) DO UPDATE SET enabled = :on, "
                    "can_view = :v, can_add = :a, can_edit = :e, can_delete = :d "
                    "WHERE (access.grant.enabled, access.grant.can_view, "
                    "access.grant.can_add, access.grant.can_edit, access.grant.can_delete) "
                    "IS DISTINCT FROM (:on, :v, :a, :e, :d)"
                ),
                {
                    "r": role["id"],
                    "k": k,
                    "on": enabled,
                    "v": want["V"],
                    "a": want["A"],
                    "e": want["E"],
                    "d": want["D"],
                },
            )
        return go(f"/team/admin/roles/{key}", "role_saved")


@router.post("/{key}/retire")
async def role_retire(request: Request, key: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        role = _role(d, key)
        why = (form.get("why") or "").strip()
        if not why:
            return go(f"/team/admin/roles/{key}", "role_retire_why")
        d.session.execute(
            text(
                "UPDATE access.role SET retired_at = now(), retired_reason = :w "
                "WHERE id = :r AND retired_at IS NULL"
            ),
            {"w": why[:300], "r": role["id"]},
        )
        return go("/team/admin/roles", "role_retired")
