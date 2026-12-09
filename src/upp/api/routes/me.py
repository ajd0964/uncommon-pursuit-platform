"""Who is calling and what they may do (decision 0069), so an app builds its navigation
from the same grants the console's rail follows."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from upp.access.catalog import FEATURES
from upp.api.door import api_door, op

router = APIRouter(tags=["You"])


class TokenOut(BaseModel):
    id: uuid.UUID
    kind: str = Field(description="personal (issued in the console) or app (a sign-in)")
    name: str
    expires_at: datetime
    scopes: dict[str, str]


class RoleOut(BaseModel):
    key: str
    name: str
    door: str
    scope: str


class MeOut(BaseModel):
    party_id: uuid.UUID
    name: str
    properties: list[uuid.UUID] = Field(description="Properties your team role reaches")
    roles: list[RoleOut]
    rights: dict[str, str] = Field(description="Feature key to rights (VAED) for this call")
    token: TokenOut


@op(router.get, "/me", feature=None, right="V", response_model=MeOut, summary="You and your rights")
def me(request: Request):
    with api_door(request) as d:
        return MeOut(
            party_id=d.party_id,
            name=d.name,
            properties=d.all_properties,
            roles=[
                RoleOut(key=r["key"], name=r["name"], door=r["door"], scope=r["scope"])
                for r in d.held.roles
            ],
            rights=d.held.rights,
            token=TokenOut(
                id=d.token_id,
                kind=d.token_kind,
                name=d.token_name,
                expires_at=d.token_expires,
                scopes=d.token_scopes,
            ),
        )


class FeatureOut(BaseModel):
    key: str
    module: str
    name: str
    door: str
    status: str
    actions: str = Field(description="Which of V, A, E, D mean something for the feature")
    rights: str = Field(description="What this call may do on it")
    functions: list[str] = Field(description="Platform Function Register v04 rows it serves")


@op(
    router.get,
    "/features",
    feature=None,
    right="V",
    response_model=list[FeatureOut],
    summary="Every feature of the platform and your rights on each",
)
def features(request: Request):
    with api_door(request) as d:
        return [
            FeatureOut(
                key=f.key,
                module=f.module,
                name=f.name,
                door=f.door,
                status=f.status,
                actions=f.actions,
                rights=d.held.rights.get(f.key, ""),
                functions=list(f.functions),
            )
            for f in FEATURES
        ]
