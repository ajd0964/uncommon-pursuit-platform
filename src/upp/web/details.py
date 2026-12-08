"""What a record carries beyond its own columns (decision 0038): color labels, custom fields,
and a home's rooms, colors and finishes, and status history. Shared by the detail screens."""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal

from upp.conversion.rm_fields import EXTERIOR, SURFACE_WORDS

TRACK_WORDS = {
    "condition": "Condition",
    "title": "Title",
    "ownership": "Ownership",
    "readiness": "Readiness",
    "classification": "Classification",
}


def labels_for(d, record_type: str, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict]]:
    """The color labels on each record, by record id."""
    if not ids:
        return {}
    out: dict[uuid.UUID, list[dict]] = defaultdict(list)
    for r in d.rows(
        "SELECT la.record_id, l.name, l.hex FROM governance.label_assignment la "
        "JOIN governance.label l ON l.id = la.label_id WHERE la.record_type = :t "
        "AND la.record_id = ANY(:ids) AND la.removed_at IS NULL AND l.retired_at IS NULL "
        "ORDER BY l.name",
        t=record_type,
        ids=list(ids),
    ):
        out[r.record_id].append({"name": r.name, "hex": r.hex})
    return out


def _shown(r) -> str | None:
    if r.value_text is not None:
        return r.value_text
    if r.value_number is not None:
        n: Decimal = r.value_number
        return f"{n:,.0f}" if n == n.to_integral_value() else f"{n.normalize():,f}"
    if r.value_date is not None:
        return r.value_date.strftime("%B %-d, %Y")
    if r.value_bool is not None:
        return "Yes" if r.value_bool else "No"
    if r.value_choices:
        return ", ".join(r.value_choices)
    if r.file_name:
        return f"{r.file_name} (in Rent Manager)" if r.document_id is None else r.file_name
    return None


def custom_fields(d, record_type: str, record_id: uuid.UUID) -> list[dict]:
    """Custom field values on a record, grouped by section, in the definitions' order.
    Only fields with a value are listed."""
    sections: dict[str, list[dict]] = {}
    for r in d.rows(
        "SELECT fd.section, fd.label, fv.value_text, fv.value_number, fv.value_date, "
        "fv.value_bool, fv.value_choices, fv.file_name, fv.document_id "
        "FROM governance.field_value fv JOIN governance.field_definition fd "
        "ON fd.id = fv.definition_id WHERE fv.record_id = :r AND fd.record_type = :t "
        "AND fv.superseded_at IS NULL AND fd.retired_at IS NULL "
        "ORDER BY fd.section, fd.position, fd.label",
        r=record_id,
        t=record_type,
    ):
        shown = _shown(r)
        if shown is not None:
            sections.setdefault(r.section, []).append({"label": r.label, "value": shown})
    return [{"section": k, "fields": v} for k, v in sections.items()]


def home_rooms(d, home_id: uuid.UUID) -> list:
    return d.rows(
        "SELECT name, kind, length_ft, width_ft, area_sqft FROM inventory.home_room "
        "WHERE home_id = :h AND removed_at IS NULL ORDER BY position, name",
        h=home_id,
    )


def home_finishes(d, home_id: uuid.UUID) -> dict[str, list[dict]]:
    """Current colors and finishes, outside then inside, in a fixed order."""
    rows = {
        r.surface: r
        for r in d.rows(
            "SELECT surface, color, material, rating, quantity FROM inventory.home_finish "
            "WHERE home_id = :h AND superseded_at IS NULL",
            h=home_id,
        )
    }
    out: dict[str, list[dict]] = {"exterior": [], "interior": []}
    for surface, words in SURFACE_WORDS.items():
        r = rows.get(surface)
        if not r:
            continue
        detail = [
            x
            for x in (
                r.material,
                f"{r.rating} load" if r.rating else None,
                f"{r.quantity} {words.lower()}" if r.quantity else None,
            )
            if x
        ]
        out["exterior" if surface in EXTERIOR else "interior"].append(
            {"surface": words, "color": r.color, "detail": " · ".join(detail)}
        )
    return out


def statuses(d, table: str, key: str, record_id: uuid.UUID) -> dict:
    """Current status per track, and every dated status, newest first."""
    rows = d.rows(
        f"SELECT track, status, lower(during) AS since, upper(during) AS until, note "
        f"FROM inventory.{table} WHERE {key} = :r ORDER BY lower(during) DESC",
        r=record_id,
    )
    current = {}
    for r in rows:
        if r.until is None and r.track not in current:
            current[r.track] = r
    return {"current": current, "history": rows, "words": TRACK_WORDS}
