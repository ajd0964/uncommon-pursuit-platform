"""Custom fields on every record: the standard set and each entity's own (decision 0076).

A record's More Details screen shows every field its record type carries at the property:
the platform's standard fields (upp.fields.standard, every Rent Manager field without a
column of its own) and any field the property's team added. A standard field becomes a row
in governance.field_definition for the property the first time a value is saved or the field
is changed, so the standard set can grow without a migration. Values are superseded, never
edited, so the record's history keeps every value it ever held."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from upp.fields.master import FIELDS as MASTER_FIELDS
from upp.fields.standard import FIELDS as RENT_MANAGER_FIELDS

# Rent Manager's fields first, then the cohort's (decision 0076).
FIELDS = RENT_MANAGER_FIELDS + MASTER_FIELDS

DATA_TYPES = {
    "text": "Text",
    "number": "Number",
    "date": "Date",
    "yes_no": "Yes or no",
    "choice": "One choice from a list",
    "choices": "Several choices from a list",
    "file": "File",
}
CHOICE_SOURCES = {
    "team_member": "Team members at the property",
    "vendor": "Vendors",
    "ledger_account": "Ledger accounts",
}
RECORD_WORDS = {
    "property": "Community",
    "space": "Unit",
    "space_category": "Unit Type",
    "home": "Home",
    "party": "Person",
    "agreement": "Household and Lease",
    "vendor": "Vendor",
    "equipment": "Equipment",
    "prospect": "Prospect",
    "entity": "Entity and Owner",
    "legal_matter": "Legal Case",
    "service_issue": "Service Request",
    "inspection": "Inspection",
    "ledger_account": "Ledger Account",
    "ledger_entry": "Journal Entry",
}
TABLES = {
    "property": "entity.entity",
    "space": "inventory.space",
    "space_category": "inventory.space_category",
    "home": "inventory.home",
    "party": "identity.party",
    "agreement": "agreement.agreement",
    "vendor": "service.vendor",
    "equipment": "inventory.equipment",
    "prospect": "leasing.prospect",
    "entity": "entity.entity",
    "legal_matter": "agreement.legal_matter",
    "service_issue": "service.service_issue",
    "inspection": "service.inspection",
    "ledger_account": "ledger.account",
    "ledger_entry": "ledger.transaction",
}
RETENTION = {
    "agreement": "lease_agreement",
    "party": "resident_dossier",
    "prospect": "prospect_inquiry",
    "legal_matter": "legal_correspondence",
    "service_issue": "service_record",
    "equipment": "service_record",
    "vendor": "service_record",
    "inspection": "condition_report",
    "ledger_account": "financial_statement",
    "ledger_entry": "payment_history",
}


class FieldRefused(ValueError):
    """A value that cannot be saved, in words for the person."""


@dataclass
class Field:
    key: str
    label: str
    data_type: str
    section: str
    choices: list[str] = field(default_factory=list)
    choice_source: str | None = None
    definition_id: uuid.UUID | None = None
    required: bool = False
    decimals: int | None = None
    default_value: str | None = None
    standard: bool = False
    position: int = 0
    source_ref: str | None = None
    value: object = None
    file_name: str | None = None
    document_id: uuid.UUID | None = None


def _q(session: Session, sql: str, **params):
    return session.execute(text(sql), params)


def listed_choices(session: Session, source: str, property_id: uuid.UUID) -> list[str]:
    """The live list a dropdown draws on, as the names a person reads."""
    if source == "team_member":
        sql = (
            "SELECT DISTINCT coalesce(p.organization_name, concat_ws(' ', p.given_name, "
            "p.family_name)) AS n FROM identity.party_role r JOIN identity.party p ON "
            "p.id = r.party_id WHERE r.role = 'team_member' AND r.entity_id = :p "
            "AND r.valid @> now() "
            "ORDER BY 1"
        )
    elif source == "vendor":
        sql = (
            "SELECT DISTINCT p.organization_name AS n FROM service.vendor v JOIN "
            "identity.party p ON p.id = v.party_id WHERE v.retired_at IS NULL ORDER BY 1"
        )
    elif source == "ledger_account":
        sql = (
            "SELECT a.account_code || ' ' || a.name AS n FROM ledger.account a JOIN "
            "ledger.entity_book b ON b.ledger_entity_id = a.entity_id WHERE b.entity_id = :p "
            "ORDER BY a.account_code"
        )
    else:
        return []
    try:
        with session.begin_nested():
            return [r.n for r in _q(session, sql, p=property_id) if r.n]
    except DBAPIError:  # a list the caller cannot read leaves the field's own choices
        return []


def fields_for(
    session: Session, property_id: uuid.UUID, record_type: str, record_id: uuid.UUID | None
) -> list[Field]:
    """Every field the record type carries at the property, with the record's current
    values, in section order."""
    out: dict[str, Field] = {}
    for i, (rt, key, label, dtype, section, choices, listed, source) in enumerate(FIELDS):
        if rt == record_type:
            out[key] = Field(
                key,
                label,
                dtype,
                section,
                list(choices),
                listed,
                standard=True,
                position=i,
                source_ref=source,
            )
    for r in _q(
        session,
        "SELECT id, key, label, data_type, choices, section, position, source_ref, required, "
        "decimals, default_value, choice_source, standard_key, retired_at "
        "FROM governance.field_definition WHERE entity_id = :p AND record_type = :t",
        p=property_id,
        t=record_type,
    ).mappings():
        if r["retired_at"] is not None:
            out.pop(r["key"], None)
            continue
        f = out.get(r["key"]) or Field(
            r["key"], r["label"], r["data_type"], r["section"], position=10_000 + r["position"]
        )
        f.label, f.data_type, f.section = r["label"], r["data_type"], r["section"]
        f.choices = list(r["choices"] or f.choices)
        f.choice_source = r["choice_source"] or f.choice_source
        f.definition_id, f.required = r["id"], r["required"]
        f.decimals, f.default_value = r["decimals"], r["default_value"]
        f.source_ref = r["source_ref"] or f.source_ref
        out[r["key"]] = f
    if record_id is not None:
        ids = {f.definition_id: f for f in out.values() if f.definition_id}
        if ids:
            for v in _q(
                session,
                "SELECT definition_id, value_text, value_number, value_date, value_bool, "
                "value_choices, file_name, document_id FROM governance.field_value "
                "WHERE record_id = :r AND definition_id = ANY(:d) AND superseded_at IS NULL",
                r=record_id,
                d=list(ids),
            ).mappings():
                f = ids[v["definition_id"]]
                f.value = next(
                    (
                        v[k]
                        for k in (
                            "value_text",
                            "value_number",
                            "value_date",
                            "value_bool",
                            "value_choices",
                        )
                        if v[k] is not None
                    ),
                    None,
                )
                f.file_name, f.document_id = v["file_name"], v["document_id"]
    lists: dict[str, list[str]] = {}
    for f in out.values():
        if f.choice_source:
            if f.choice_source not in lists:
                lists[f.choice_source] = listed_choices(session, f.choice_source, property_id)
            f.choices = lists[f.choice_source]
        if f.data_type in ("choice", "choices"):
            # A value saved before its choice left the list stays choosable.
            held = f.value if isinstance(f.value, list) else [f.value] if f.value else []
            f.choices = list(dict.fromkeys([*f.choices, *[str(x) for x in held]]))
    return sorted(out.values(), key=lambda f: (f.section, f.position, f.label))


def sections(fields: list[Field]) -> list[tuple[str, list[Field]]]:
    grouped: dict[str, list[Field]] = {}
    for f in fields:
        grouped.setdefault(f.section, []).append(f)
    return list(grouped.items())


def ensure_definition(session: Session, property_id: uuid.UUID, record_type: str, f: Field):
    if f.definition_id:
        return f.definition_id
    f.definition_id = _q(
        session,
        "INSERT INTO governance.field_definition (entity_id, record_type, key, label, "
        "data_type, choices, section, position, source_ref, choice_source, standard_key) "
        "VALUES (:e, :t, :k, :l, :dt, :c, :s, :pos, :src, :cs, :std) "
        "ON CONFLICT (entity_id, record_type, key) DO UPDATE SET label = EXCLUDED.label "
        "RETURNING id",
        e=property_id,
        t=record_type,
        k=f.key,
        l=f.label,
        dt=f.data_type,
        c=(f.choices or None) if not f.choice_source else None,
        s=f.section,
        pos=min(f.position, 32000),
        src=f.source_ref,
        cs=f.choice_source,
        std=f.standard,
    ).scalar_one()
    return f.definition_id


def parse(f: Field, raw, multi: list[str] | None = None):
    """The typed value from what was entered, or None for empty."""
    if f.data_type == "choices":
        picked = [x for x in (multi or []) if x]
        bad = [x for x in picked if x not in f.choices]
        if bad:
            raise FieldRefused(f"{f.label}: choose from the list.")
        return picked or None
    raw = (raw or "").strip() if isinstance(raw, str) else raw
    if raw in ("", None):
        if f.required:
            raise FieldRefused(f"Please give the {f.label.lower()}.")
        return None
    if f.data_type == "number":
        try:
            n = Decimal(str(raw).replace(",", "").replace("$", "").replace("%", ""))
        except InvalidOperation:
            raise FieldRefused(f"{f.label} must be a number.") from None
        if f.decimals is not None:
            n = n.quantize(Decimal(1).scaleb(-f.decimals))
        return n
    if f.data_type == "date":
        try:
            return date.fromisoformat(raw)
        except ValueError:
            raise FieldRefused(f"{f.label} is not a date.") from None
    if f.data_type == "yes_no":
        if raw not in ("yes", "no"):
            raise FieldRefused(f"{f.label}: choose yes or no.")
        return raw == "yes"
    if f.data_type == "choice":
        if raw not in f.choices:
            raise FieldRefused(f"{f.label}: choose from the list.")
        return raw
    return str(raw)[:4000]


def _same(old, new) -> bool:
    if isinstance(old, Decimal) and isinstance(new, Decimal):
        return old == new
    return old == new


def save(
    session: Session,
    property_id: uuid.UUID,
    record_type: str,
    record_id: uuid.UUID,
    form,
    *,
    entity_for_files: uuid.UUID | None = None,
) -> int:
    """Save every changed field from the form; returns how many changed. All or nothing:
    one value refused refuses the form."""
    fields = fields_for(session, property_id, record_type, record_id)
    changes = []
    for f in fields:
        name = f"f_{f.key}"
        if f.data_type == "file":
            upload = form.get(name)
            clear = form.get(f"{name}__clear") == "yes"
            if upload is not None and hasattr(upload, "read") and getattr(upload, "filename", ""):
                changes.append((f, ("file", upload)))
            elif clear and (f.file_name or f.document_id):
                changes.append((f, None))
            continue
        if f.data_type == "choices":
            multi = form.getlist(name) if hasattr(form, "getlist") else form.get(name) or []
            if isinstance(multi, str):
                multi = [multi]
            if f"{name}__present" not in form:
                continue
            new = parse(f, None, multi)
        else:
            if name not in form:
                continue
            new = parse(f, form.get(name))
        if not _same(f.value, new):
            changes.append((f, new))
    for f, new in changes:
        defn = ensure_definition(session, property_id, record_type, f)
        _q(
            session,
            "UPDATE governance.field_value SET superseded_at = clock_timestamp() "
            "WHERE definition_id = :d AND record_id = :r AND superseded_at IS NULL",
            d=defn,
            r=record_id,
        )
        if new is None:
            continue
        cols = {
            "value_text": None,
            "value_number": None,
            "value_date": None,
            "value_bool": None,
            "value_choices": None,
            "file_name": None,
            "document_id": None,
        }
        if isinstance(new, tuple) and new[0] == "file":
            cols.update(
                _store_file(
                    session, entity_for_files or property_id, record_type, record_id, f, new[1]
                )
            )
        elif isinstance(new, bool):
            cols["value_bool"] = new
        elif isinstance(new, Decimal):
            cols["value_number"] = new
        elif isinstance(new, date):
            cols["value_date"] = new
        elif isinstance(new, list):
            cols["value_choices"] = new
        else:
            cols["value_text"] = new
        _q(
            session,
            "INSERT INTO governance.field_value (definition_id, record_id, property_id, "
            "value_text, value_number, value_date, value_bool, value_choices, file_name, "
            "document_id) VALUES (:d, :r, :p, :value_text, :value_number, :value_date, "
            ":value_bool, :value_choices, :file_name, :document_id)",
            d=defn,
            r=record_id,
            p=property_id,
            **cols,
        )
    return len(changes)


MAX_FILE = 15 * 1024 * 1024


def _store_file(session, entity_id, record_type, record_id, f: Field, upload) -> dict:
    from upp.governance.documents import file_document

    content = upload.file.read(MAX_FILE + 1) if hasattr(upload, "file") else b""
    if len(content) > MAX_FILE:
        raise FieldRefused(f"{f.label}: the file is larger than 15 MB.")
    if not content:
        raise FieldRefused(f"{f.label}: the file is empty.")
    media = (getattr(upload, "content_type", "") or "application/octet-stream").lower()
    if "/" not in media or not all(c.isalnum() or c in "/.+-" for c in media):
        media = "application/octet-stream"
    name = (upload.filename or f.label).rsplit("/", 1)[-1][:200]
    doc = file_document(
        session,
        entity_id,
        title=f"{f.label}: {name}",
        media_type=media,
        content=content,
        retention_class=RETENTION.get(record_type, "acquisition"),
        links=[(TABLES[record_type], record_id)],
    )
    _q(
        session,
        "INSERT INTO governance.document_content (document_id, content) VALUES (:d, :c)",
        d=doc,
        c=content,
    )
    return {"document_id": doc, "file_name": name}
