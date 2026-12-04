"""ORM mappings for the entity schema. The schema itself is defined by the migrations."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Enum, ForeignKey, Numeric, Text, text
from sqlalchemy.dialects.postgresql import DATERANGE, UUID
from sqlalchemy.dialects.postgresql.ranges import Range
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class EntityKind(enum.StrEnum):
    ENTERPRISE = "enterprise"
    FUND = "fund"
    SPE = "spe"
    MANAGEMENT_COMPANY = "management_company"
    PROPERTY = "property"
    INDIVIDUAL = "individual"
    OTHER = "other"


_uuid_pk = dict(
    primary_key=True, server_default=text("governance.uuid_v7()"), type_=UUID(as_uuid=True)
)


class Entity(Base):
    __tablename__ = "entity"
    __table_args__ = {"schema": "entity"}

    id: Mapped[uuid.UUID] = mapped_column(**_uuid_pk)
    shortcode: Mapped[str] = mapped_column(Text)
    legal_name: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[EntityKind] = mapped_column(
        Enum(
            EntityKind,
            name="entity_kind",
            schema="entity",
            create_type=False,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    formed_on: Mapped[date | None]
    dissolved_on: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))


class ShortcodeAssignment(Base):
    __tablename__ = "shortcode_assignment"
    __table_args__ = {"schema": "entity"}

    shortcode: Mapped[str] = mapped_column(Text, primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("entity.entity.id"))
    assigned_at: Mapped[datetime]
    assigned_by: Mapped[str | None]
    reason: Mapped[str]
    retired_at: Mapped[datetime | None]
    retired_by: Mapped[str | None]


class Ownership(Base):
    __tablename__ = "ownership"
    __table_args__ = {"schema": "entity"}

    id: Mapped[uuid.UUID] = mapped_column(**_uuid_pk)
    parent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("entity.entity.id"))
    child_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("entity.entity.id"))
    percentage: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    valid: Mapped[Range[date]] = mapped_column(DATERANGE)
    note: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("clock_timestamp()"))
    created_by: Mapped[str | None] = mapped_column(
        server_default=text("governance.current_actor()")
    )
