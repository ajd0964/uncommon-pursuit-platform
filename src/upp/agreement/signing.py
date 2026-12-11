"""Lease signing on the platform (F04.03): the team sends the current terms as a filed
document, each lessee reads exactly that document and signs it electronically, and the
lease becomes active on the last signature, so the rent run bills it.

What a signature records (decision 0006): the signer, the time, the SHA-256 digest of the
exact filed document shown, the signer's own consent to electronic records, and the
evidence of how they adopted the signature (the name they typed, the device, the address).
Whether this satisfies the federal and Michigan electronic-signature statutes has not been
reviewed by counsel; that review is owed before a real resident signs (decision 0011).

The lease document generated here is a specimen of the terms on record for the Kingsbrook
MVP+. It is not a legal instrument: counsel supplies the Michigan lot lease before any
resident signs for real.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.agreement.service import attach_document, send_for_signature, sign
from upp.db import set_context
from upp.governance.documents import file_document
from upp.identity.service import record_consent

# The disclosure a signer accepts before signing electronically. Its version is recorded
# with the consent, so the words accepted can always be shown again.
ELECTRONIC_RECORDS_VERSION = "2026-12-06"
ELECTRONIC_RECORDS_DISCLOSURE = (
    "I agree to receive and sign my lease and the notices about it electronically. "
    "I can ask for a paper copy at any time, at no cost, and I can withdraw this agreement "
    "by telling the community office; withdrawing does not undo anything already signed. "
    "I can read and keep these documents on this device."
)

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


# What a charge is called where a person reads it. The schedule keeps the source system's
# description; the lease and the doors use the platform's words for the common charges.
CHARGE_LABELS = {"lot_rent": "Home site rent", "home_rent": "Home rent", "trash": "Trash removal"}


def charge_label(code: str, description: str) -> str:
    return CHARGE_LABELS.get(code, description)


class SigningRefused(ValueError):
    """The signature cannot be taken as asked; the message says why, in plain words."""


@dataclass(frozen=True)
class SigningResult:
    signature_id: uuid.UUID
    activated: bool


def _rows(session: Session, sql: str, **params):
    return session.execute(text(sql), params).mappings().all()


def _row(session: Session, sql: str, **params):
    return session.execute(text(sql), params).mappings().one()


LEASE_TITLES = {
    "lot_lease": "Home Site Lease",
    "residential_lease": "Residential Lease",
    "commercial_lease": "Commercial Lease",
    "seasonal_stay": "Seasonal Stay Agreement",
}
SPACE_WORDS = {
    "lot": "home site",
    "apartment": "apartment",
    "home": "home",
    "cottage": "cottage",
    "rv_site": "RV site",
    "hotel_room": "room",
    "retail_suite": "retail suite",
    "office_suite": "office suite",
}


def lease_terms(session: Session, agreement_id: uuid.UUID) -> dict:
    """Everything the lease document states, read from the agreement as it stands."""
    a = _row(
        session,
        "SELECT a.id, a.reference, a.type::text AS type, a.status, a.jurisdiction, a.property_id, "
        "coalesce(p.display_name, p.legal_name) AS community, i.legal_name AS issuer, "
        "pp.address_line1, pp.locality, pp.region, pp.postal_code "
        "FROM agreement.agreement a JOIN entity.entity p ON p.id = a.property_id "
        "JOIN entity.entity i ON i.id = a.issuing_entity_id "
        "JOIN inventory.property_profile pp ON pp.entity_id = a.property_id WHERE a.id = :a",
        a=agreement_id,
    )
    v = _row(session, "SELECT * FROM agreement.current_version(:a)", a=agreement_id)
    lessees = _rows(
        session,
        "SELECT p.id, coalesce(p.organization_name, concat_ws(' ', p.given_name, "
        "p.family_name)) AS name, ap.role "
        "FROM agreement.agreement_party ap JOIN identity.party p ON p.id = ap.party_id "
        "WHERE ap.agreement_id = :a AND ap.role IN ('lessee', 'occupant') "
        "AND ap.valid @> :d ORDER BY ap.role, ap.id",
        a=agreement_id,
        d=v["term"].lower,
    )
    site = session.execute(
        text(
            "SELECT sp.code, sp.space_type::text AS space_type FROM agreement.agreement_space s "
            "JOIN inventory.space sp ON sp.id = s.space_id WHERE s.agreement_id = :a "
            "ORDER BY sp.code LIMIT 1"
        ),
        {"a": agreement_id},
    ).one_or_none()
    charges = _rows(
        session,
        "SELECT code, description, amount, frequency, due_day FROM agreement.charge_schedule "
        "WHERE agreement_id = :a AND (upper_inf(effective) OR upper(effective) > :d) "
        "ORDER BY amount DESC, code",
        a=agreement_id,
        d=max(v["term"].lower, date.today()),
    )
    return {
        "reference": a["reference"],
        "community": a["community"],
        "issuer": a["issuer"],
        "jurisdiction": a["jurisdiction"],
        "home_site": site[0] if site else None,
        # What the lease is called and what it leases (decision 0082): a lot lease is a Home
        # Site Lease; an apartment, a suite or a seasonal stay is named for itself.
        "type": a["type"],
        "title": LEASE_TITLES.get(a["type"], "Lease"),
        "space_word": SPACE_WORDS.get(site[1], "unit") if site else "unit",
        "version": v["version"],
        "kind": v["kind"],
        "starts_on": v["term"].lower,
        "ends_on": v["term"].upper,
        "month_to_month": v["month_to_month"],
        "notice_days": v["notice_days"],
        "lessees": [r["name"] for r in lessees if r["role"] == "lessee"],
        "occupants": [r["name"] for r in lessees if r["role"] == "occupant"],
        "charges": [
            {**dict(r), "description": charge_label(r["code"], r["description"])} for r in charges
        ],
        "monthly_total": sum(
            (r["amount"] for r in charges if r["frequency"] == "monthly"), Decimal("0")
        ),
    }


def render_lease(terms: dict) -> bytes:
    """The lease document, as UTF-8 HTML. Deterministic: the same terms give the same bytes,
    so the digest identifies the terms."""
    return _templates.get_template("lease_document.html").render(t=terms).encode("utf-8")


def send_lease(session: Session, agreement_id: uuid.UUID, *, actor: str | None = None) -> uuid.UUID:
    """File the current terms as the lease document, attach it to the unsigned version and
    send the lease for signature. Run by the property's team. Returns the document id.

    Sending again while the lease is still waiting and nobody has signed returns the
    document already sent, unless the terms have changed since, in which case the new
    terms are filed and replace it."""
    set_context(session, actor=actor, reason="lease sent for signature")
    a = _row(
        session,
        "SELECT a.status, a.property_id, v.id AS version_id, v.document_id, "
        "EXISTS (SELECT 1 FROM agreement.signature s WHERE s.term_version_id = v.id) AS signed "
        "FROM agreement.agreement a, agreement.current_version(a.id) v WHERE a.id = :a",
        a=agreement_id,
    )
    if a["status"] not in ("draft", "pending_signature"):
        raise SigningRefused("This lease is not waiting for a signature.")
    if a["signed"]:
        raise SigningRefused("Someone has already signed this version; it can no longer change.")
    terms = lease_terms(session, agreement_id)
    if not terms["lessees"]:
        raise SigningRefused("This lease has no resident named to sign it.")
    content = render_lease(terms)
    digest = hashlib.sha256(content).digest()
    if a["document_id"] is not None:
        current = session.execute(
            text("SELECT sha256 FROM governance.document WHERE id = :d"), {"d": a["document_id"]}
        ).scalar_one_or_none()
        if current == digest:
            if a["status"] == "draft":
                send_for_signature(session, agreement_id)
            return a["document_id"]
    doc = file_document(
        session,
        a["property_id"],
        title=f"{terms['title']} {terms['reference']}, version {terms['version']}",
        media_type="text/html",
        content=content,
        retention_class="lease_agreement",
        links=[("agreement.agreement", agreement_id)],
    )
    session.execute(
        text("INSERT INTO governance.document_content (document_id, content) VALUES (:d, :c)"),
        {"d": doc, "c": content},
    )
    attach_document(session, agreement_id, doc)
    if a["status"] == "draft":
        send_for_signature(session, agreement_id)
    return doc


def signing_packet(session: Session, agreement_id: uuid.UUID) -> dict | None:
    """The document the signed-in lessee is asked to sign, or None if they are not a lessee
    on this agreement or nothing has been sent."""
    row = (
        session.execute(text("SELECT * FROM agreement.signing_packet(:a)"), {"a": agreement_id})
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


def _normalise(name: str) -> str:
    return " ".join(name.casefold().split())


def sign_lease(
    session: Session,
    agreement_id: uuid.UUID,
    *,
    typed_name: str,
    shown_sha256: str,
    agreed_to_electronic_records: bool,
    device: dict | None = None,
) -> SigningResult:
    """The signed-in lessee signs the current version electronically, over the document
    they were shown, and the lease activates if theirs was the last signature needed."""
    party = session.execute(text("SELECT governance.actor_party()")).scalar_one_or_none()
    if party is None:
        raise SigningRefused("Please sign in again to sign your lease.")
    packet = signing_packet(session, agreement_id)
    if packet is None:
        raise SigningRefused("There is no lease waiting for your signature.")
    if packet["signed_by_me"]:
        raise SigningRefused("You have already signed this lease.")
    if packet["sha256"].hex() != shown_sha256:
        raise SigningRefused(
            "The lease changed while you were reading it. Please review the current version."
        )
    if not agreed_to_electronic_records:
        raise SigningRefused("Please agree to sign electronically, or ask us for paper.")
    name = session.execute(
        text("SELECT concat_ws(' ', given_name, family_name) FROM identity.party WHERE id = :p"),
        {"p": party},
    ).scalar_one()
    if _normalise(typed_name) != _normalise(name):
        raise SigningRefused(f"Please type your name exactly as it appears: {name}.")

    set_context(session, actor=f"party:{party}", reason="lease signed electronically")
    consent = record_consent(
        session,
        party,
        "electronic_records",
        granted=True,
        evidence=f"Accepted the electronic records disclosure, version "
        f"{ELECTRONIC_RECORDS_VERSION}, before signing {packet['title']}.",
    )
    evidence = {
        "adopted_by": "typed_name",
        "typed_name": typed_name.strip(),
        "document_title": packet["title"],
        "document_sha256": packet["sha256"].hex(),
        "disclosure_version": ELECTRONIC_RECORDS_VERSION,
        **({"device": device} if device else {}),
    }
    signature = sign(
        session,
        agreement_id,
        party,
        document_sha256=packet["sha256"],
        method="electronic",
        electronic_consent=consent,
        evidence=json.loads(json.dumps(evidence, default=str)),
    )
    activated = session.execute(
        text("SELECT agreement.activate_when_signed(:a)"), {"a": agreement_id}
    ).scalar_one()
    return SigningResult(signature, bool(activated))


def record_welcome_moment(
    session: Session,
    agreement_id: uuid.UUID,
    moment: str,
    *,
    note: str | None = None,
) -> uuid.UUID:
    """The team made the lease execution call or sent the email (D03 v94, Moment Two)."""
    party = session.execute(text("SELECT governance.actor_party()")).scalar_one_or_none()
    made = session.execute(
        text(
            "INSERT INTO agreement.welcome_moment (agreement_id, moment, by_party, note) "
            "VALUES (:a, :m, :p, :n) ON CONFLICT (agreement_id, moment) DO NOTHING RETURNING id"
        ),
        {"a": agreement_id, "m": moment, "p": party, "n": note},
    ).scalar_one_or_none()
    if made is not None:
        return made
    return session.execute(
        text("SELECT id FROM agreement.welcome_moment WHERE agreement_id = :a AND moment = :m"),
        {"a": agreement_id, "m": moment},
    ).scalar_one()
