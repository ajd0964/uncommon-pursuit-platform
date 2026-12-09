"""The email client and central email signatures (decision 0054).

The team works email inside the platform: a shared mailbox per community, threads, files,
assignment, internal notes, and every message filed on the resident's, vendor's or
prospect's record beside their calls and texts. Outbound email follows the same consent
rules as every other message (decision 0032): an opt-out of account email suppresses it,
required notices still go, and the attempt is on the record.

Signatures are central. One template is in force for the portfolio and, where a community
publishes its own, for that community; each is filled from the sender's own name, title,
direct line and email and the community's name. A template is never edited: a change is a
new version and the old one retires, and every message sent names the version it carried.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from upp.comms.providers import EmailOut, Sender
from upp.comms.service import Refused, contact, may_reach

MAX_FILES_BYTES = 25_000_000
FOLDERS = (
    ("open", "Open"),
    ("waiting", "Waiting On Them"),
    ("mine", "Assigned To Me"),
    ("unfiled", "Not Yet Filed"),
    ("closed", "Closed"),
    ("all", "Everything"),
)
STATUSES = {"open": "Open", "waiting": "Waiting", "closed": "Closed"}
RECORD_KINDS = {"resident": "Resident", "vendor": "Vendor", "prospect": "Prospect"}
PLACEHOLDERS = ("name", "title", "phone", "email", "community")
_ADDRESS = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


@dataclass
class Sent:
    message_id: uuid.UUID
    thread_id: uuid.UUID
    status: str
    reason: str | None


def addresses(raw: str | None) -> list[str]:
    """Addresses typed into a To or Cc line, separated by commas, semicolons or spaces."""
    out = []
    for part in re.split(r"[,;\s]+", raw or ""):
        part = part.strip().strip("<>").lower()
        if part:
            if not _ADDRESS.match(part):
                raise Refused("email_address")
            if part not in out:
                out.append(part)
    return out


# Signatures ---------------------------------------------------------------------------------


def signature_template(s: Session, property_id: uuid.UUID | None) -> dict | None:
    """The template in force: the community's own, else the portfolio's."""
    r = (
        s.execute(
            text(
                "SELECT * FROM comms.signature_template WHERE retired_at IS NULL AND "
                "(property_id = :p OR property_id IS NULL) ORDER BY property_id NULLS LAST "
                "LIMIT 1"
            ),
            {"p": property_id},
        )
        .mappings()
        .first()
    )
    return dict(r) if r else None


def details(s: Session, party_id: uuid.UUID) -> dict:
    """A person's name, email, title and direct line for their signature."""
    r = (
        s.execute(
            text(
                "SELECT concat_ws(' ', p.given_name, p.family_name) AS name, d.title, d.phone, "
                "(SELECT value FROM identity.contact_point c WHERE c.party_id = p.id AND "
                " c.channel = 'email' AND c.retired_at IS NULL ORDER BY c.created_at DESC "
                " LIMIT 1) AS email FROM identity.party p LEFT JOIN LATERAL (SELECT * FROM "
                "comms.signature_details x WHERE x.party_id = p.id ORDER BY x.created_at DESC, "
                "x.id DESC LIMIT 1) d ON true WHERE p.id = :p"
            ),
            {"p": party_id},
        )
        .mappings()
        .first()
    )
    return dict(r) if r else {"name": "", "title": None, "phone": None, "email": None}


def render(template: dict | None, person: dict, community: str, address: str | None = None) -> str:
    """The template filled for one person. {email} is the address the email goes out from
    (replies come back to the shared mailbox), else the person's own. A line whose
    placeholder is empty is left out, so a signature never shows a blank."""
    if template is None:
        return ""
    values = {
        "name": person.get("name") or "",
        "title": person.get("title") or "",
        "phone": person.get("phone") or "",
        "email": address or person.get("email") or "",
        "community": community or "",
    }
    lines = []
    for line in template["body"].splitlines():
        used = re.findall(r"\{(\w+)\}", line)
        if any(u in values and not values[u] for u in used):
            continue
        lines.append(re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), line))
    out = "\n".join(lines).strip()
    if template.get("disclaimer"):
        out += "\n\n" + template["disclaimer"].strip()
    return out


def publish_signature(
    s: Session,
    property_id: uuid.UUID | None,
    *,
    name: str,
    body: str,
    disclaimer: str | None,
    by: str,
) -> uuid.UUID:
    name, body = (name or "").strip(), (body or "").strip()
    disclaimer = (disclaimer or "").strip() or None
    if not name or not body:
        raise Refused("signature_incomplete")
    unknown = set(re.findall(r"\{(\w+)\}", body)) - set(PLACEHOLDERS)
    if unknown:
        raise Refused("signature_placeholder")
    old = s.execute(
        text(
            "SELECT id FROM comms.signature_template WHERE retired_at IS NULL AND "
            "property_id IS NOT DISTINCT FROM :p"
        ),
        {"p": property_id},
    ).scalar()
    if old is not None:
        s.execute(
            text(
                "UPDATE comms.signature_template SET retired_at = clock_timestamp(), "
                "retired_by = :b WHERE id = :i"
            ),
            {"i": old, "b": by},
        )
    return s.execute(
        text(
            "INSERT INTO comms.signature_template (property_id, name, body, disclaimer, "
            "replaces) VALUES (:p, :n, :b, :d, :r) RETURNING id"
        ),
        {"p": property_id, "n": name, "b": body, "d": disclaimer, "r": old},
    ).scalar_one()


def set_details(s: Session, party_id: uuid.UUID, *, title: str, phone: str) -> None:
    s.execute(
        text(
            "INSERT INTO comms.signature_details (party_id, title, phone) "
            "VALUES (:p, nullif(:t, ''), nullif(:ph, ''))"
        ),
        {"p": party_id, "t": (title or "").strip()[:120], "ph": (phone or "").strip()[:40]},
    )


# Mailboxes and sending ----------------------------------------------------------------------


def mailbox(s: Session, property_id: uuid.UUID) -> dict | None:
    r = (
        s.execute(
            text(
                "SELECT m.*, coalesce(e.display_name, e.legal_name) AS community FROM "
                "comms.mailbox m JOIN entity.entity e ON e.id = m.property_id WHERE "
                "m.property_id = :p AND m.retired_at IS NULL ORDER BY m.owner_party NULLS "
                "FIRST LIMIT 1"
            ),
            {"p": property_id},
        )
        .mappings()
        .first()
    )
    return dict(r) if r else None


def address_for(s: Session, party_id: uuid.UUID) -> str | None:
    a = contact(s, party_id, "email")
    if a:
        return a.lower()
    v = s.execute(
        text("SELECT email FROM service.vendor WHERE party_id = :p AND retired_at IS NULL"),
        {"p": party_id},
    ).scalar()
    return v.lower() if v else None


def send(
    s: Session,
    sender: Sender,
    *,
    property_id: uuid.UUID,
    by_party: uuid.UUID,
    subject: str,
    body: str,
    to: list[str] | None = None,
    cc: list[str] | None = None,
    party_id: uuid.UUID | None = None,
    agreement_id: uuid.UUID | None = None,
    kind: str | None = None,
    thread_id: uuid.UUID | None = None,
    purpose: str = "account",
    files: list[tuple[str, str, bytes]] | None = None,
) -> Sent:
    """Send one email, new or a reply, with the sender's signature, and keep it."""
    body = (body or "").strip()
    subject = (subject or "").strip()
    files = files or []
    if not body:
        raise Refused("email_empty")
    if purpose not in ("account", "legal"):
        raise Refused("email_incomplete")
    if sum(len(f[2]) for f in files) > MAX_FILES_BYTES:
        raise Refused("email_files_too_big")
    box = mailbox(s, property_id)
    if box is None:
        raise Refused("email_no_mailbox")
    thread = None
    if thread_id is not None:
        thread = (
            s.execute(text("SELECT * FROM comms.email_thread WHERE id = :t"), {"t": thread_id})
            .mappings()
            .first()
        )
        if thread is None:
            raise Refused("email_unknown")
        subject = subject or thread["subject"]
        party_id = party_id or thread["party_id"]
        agreement_id = agreement_id or thread["agreement_id"]
        kind = kind or thread["record_kind"]
    if not subject:
        raise Refused("email_subject")
    to = list(to or [])
    if not to and party_id is not None:
        a = address_for(s, party_id)
        if a:
            to = [a]
    if thread is not None and not to:
        last_in = s.execute(
            text(
                "SELECT e.from_address FROM comms.email e JOIN comms.message m ON m.id = "
                "e.message_id WHERE e.thread_id = :t AND m.direction = 'in' ORDER BY "
                "m.created_at DESC LIMIT 1"
            ),
            {"t": thread_id},
        ).scalar()
        if last_in:
            to = [last_in]
    if party_id is not None and kind is None:
        kind = (
            "resident"
            if agreement_id
            else (
                "vendor"
                if s.execute(
                    text("SELECT 1 FROM service.vendor WHERE party_id = :p"), {"p": party_id}
                ).scalar()
                else "prospect"
            )
        )
    me = details(s, by_party)
    tmpl = signature_template(s, property_id)
    signature = render(tmpl, me, box["community"], box["address"])
    full = body + ("\n\n-- \n" + signature if signature else "")
    domain = box["address"].split("@", 1)[1]
    header_id = f"<{uuid.uuid4()}@{domain}>"
    in_reply_to, references = None, ()
    if thread is not None:
        refs = (
            s.execute(
                text(
                    "SELECT e.header_id FROM comms.email e JOIN comms.message m ON m.id = "
                    "e.message_id WHERE e.thread_id = :t AND e.header_id IS NOT NULL ORDER BY "
                    "m.created_at"
                ),
                {"t": thread_id},
            )
            .scalars()
            .all()
        )
        references = tuple(refs[-10:])
        in_reply_to = refs[-1] if refs else None
    if not to:
        status, reason, outcome = "suppressed", "No email address on file", None
    elif party_id is not None and not may_reach(s, party_id, purpose, "email"):
        status, reason, outcome = "suppressed", "Opted out of account and service by email", None
    else:
        outcome = sender.send_email(
            EmailOut(
                from_address=box["address"],
                from_name=f"{me['name']} · {box['community']}"
                if me.get("name")
                else box["community"],
                to=tuple(to),
                cc=tuple(cc or ()),
                subject=subject,
                text=full,
                header_id=header_id,
                in_reply_to=in_reply_to,
                references=references,
                attachments=tuple(files),
            )
        )
        status, reason = outcome.status, outcome.reason
    if thread is None:
        thread_id = s.execute(
            text(
                "INSERT INTO comms.email_thread (property_id, mailbox_id, subject, status, "
                "assignee, party_id, agreement_id, record_kind) VALUES (:p, :b, :s, 'waiting', "
                ":me, :party, :a, :k) RETURNING id"
            ),
            {
                "p": property_id,
                "b": box["id"],
                "s": subject,
                "me": by_party,
                "party": party_id,
                "a": agreement_id,
                "k": kind if party_id else None,
            },
        ).scalar_one()
    else:
        s.execute(
            text(
                "UPDATE comms.email_thread SET status = 'waiting', last_at = clock_timestamp() "
                "WHERE id = :t"
            ),
            {"t": thread_id},
        )
    mid = s.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
            "direction, purpose, to_value, from_value, subject, body, status, status_reason, "
            "provider, provider_id) VALUES (:prop, :p, :a, 'email', 'out', :u, :to, :fr, :sub, "
            ":b, :st, :why, :pv, :pid) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": party_id,
            "a": agreement_id,
            "u": purpose,
            "to": ", ".join(to) or None,
            "fr": box["address"],
            "sub": subject,
            "b": full,
            "st": status,
            "why": reason,
            "pv": outcome.provider if outcome else None,
            "pid": outcome.provider_id if outcome else None,
        },
    ).scalar_one()
    s.execute(
        text(
            "INSERT INTO comms.email (message_id, thread_id, mailbox_id, from_address, "
            "from_name, to_addresses, cc_addresses, header_id, in_reply_to, signature_id, "
            "sent_by) VALUES (:m, :t, :b, :fa, :fn, :to, :cc, :h, :irt, :sig, :by)"
        ),
        {
            "m": mid,
            "t": thread_id,
            "b": box["id"],
            "fa": box["address"],
            "fn": me.get("name") or None,
            "to": to,
            "cc": list(cc or []),
            "h": header_id,
            "irt": in_reply_to,
            "sig": tmpl["id"] if tmpl else None,
            "by": by_party,
        },
    )
    for name, media, content in files:
        s.execute(
            text(
                "INSERT INTO comms.email_attachment (message_id, filename, media_type, content) "
                "VALUES (:m, :n, :t, :c)"
            ),
            {"m": mid, "n": name[:255], "t": media or "application/octet-stream", "c": content},
        )
    return Sent(mid, thread_id, status, reason)


# Working a thread ---------------------------------------------------------------------------


def note(s: Session, thread_id: uuid.UUID, body: str, by_party: uuid.UUID) -> None:
    body = (body or "").strip()
    if not body:
        raise Refused("email_note_empty")
    s.execute(
        text("INSERT INTO comms.email_note (thread_id, body, by_party) VALUES (:t, :b, :p)"),
        {"t": thread_id, "b": body[:4000], "p": by_party},
    )


def set_status(s: Session, thread_id: uuid.UUID, status: str) -> None:
    if status not in STATUSES:
        raise Refused("email_incomplete")
    s.execute(
        text("UPDATE comms.email_thread SET status = :s WHERE id = :t"),
        {"s": status, "t": thread_id},
    )


def assign(s: Session, thread_id: uuid.UUID, party_id: uuid.UUID | None) -> None:
    s.execute(
        text("UPDATE comms.email_thread SET assignee = :p WHERE id = :t"),
        {"p": party_id, "t": thread_id},
    )


def file_thread(
    s: Session,
    thread_id: uuid.UUID,
    *,
    party_id: uuid.UUID,
    agreement_id: uuid.UUID | None,
    kind: str,
) -> None:
    if kind not in RECORD_KINDS or (kind == "resident") != (agreement_id is not None):
        raise Refused("email_file_incomplete")
    s.execute(
        text(
            "UPDATE comms.email_thread SET party_id = :p, agreement_id = :a, record_kind = :k "
            "WHERE id = :t"
        ),
        {"p": party_id, "a": agreement_id, "k": kind, "t": thread_id},
    )


_THREADS = (
    "SELECT t.*, coalesce(nullif(concat_ws(' ', p.given_name, p.family_name), ''), "
    "p.organization_name) AS person, concat_ws(' ', ap.given_name, ap.family_name) AS "
    "assignee_name, b.address AS mailbox_address, b.label AS mailbox_label, "
    "last.body AS last_body, last.direction AS last_direction, last.from_value AS last_from, "
    "(SELECT count(*) FROM comms.email e WHERE e.thread_id = t.id) AS messages, "
    "EXISTS (SELECT 1 FROM comms.email e JOIN comms.email_attachment f ON f.message_id = "
    " e.message_id WHERE e.thread_id = t.id) AS has_files, "
    "(SELECT sp.code FROM agreement.agreement_space x JOIN inventory.space sp ON sp.id = "
    " x.space_id WHERE x.agreement_id = t.agreement_id ORDER BY sp.code LIMIT 1) AS site "
    "FROM comms.email_thread t JOIN comms.mailbox b ON b.id = t.mailbox_id "
    "LEFT JOIN identity.party p ON p.id = t.party_id "
    "LEFT JOIN identity.party ap ON ap.id = t.assignee "
    "LEFT JOIN LATERAL (SELECT m.body, m.direction, m.from_value FROM comms.email e JOIN "
    " comms.message m ON m.id = e.message_id WHERE e.thread_id = t.id ORDER BY m.created_at "
    " DESC LIMIT 1) last ON true "
)


def threads(
    s: Session,
    *,
    folder: str = "open",
    me: uuid.UUID | None = None,
    mailbox_id: uuid.UUID | None = None,
    find: str | None = None,
    party_id: uuid.UUID | None = None,
    limit: int = 200,
) -> list[dict]:
    where, params = ["true"], {"n": limit}
    if folder in STATUSES:
        where.append("t.status = :f")
        params["f"] = folder
    elif folder == "mine":
        where.append("t.assignee = :me AND t.status <> 'closed'")
        params["me"] = me
    elif folder == "unfiled":
        where.append("t.party_id IS NULL")
    if mailbox_id is not None:
        where.append("t.mailbox_id = :b")
        params["b"] = mailbox_id
    if party_id is not None:
        where.append("t.party_id = :p")
        params["p"] = party_id
    if find:
        where.append(
            "(t.subject ILIKE :q OR p.given_name ILIKE :q OR p.family_name ILIKE :q OR "
            "p.organization_name ILIKE :q OR EXISTS (SELECT 1 FROM comms.email e JOIN "
            "comms.message m ON m.id = e.message_id WHERE e.thread_id = t.id AND "
            "(m.body ILIKE :q OR e.from_address ILIKE :q)))"
        )
        params["q"] = f"%{find.strip()}%"
    return [
        dict(r)
        for r in s.execute(
            text(
                _THREADS
                + "WHERE "
                + " AND ".join(where)
                + " ORDER BY t.last_at DESC, t.id DESC LIMIT :n"
            ),
            params,
        ).mappings()
    ]


def thread(s: Session, thread_id: uuid.UUID) -> dict | None:
    r = s.execute(text(_THREADS + "WHERE t.id = :t"), {"t": thread_id}).mappings().first()
    return dict(r) if r else None


def folder_counts(s: Session, me: uuid.UUID) -> dict:
    r = (
        s.execute(
            text(
                "SELECT count(*) FILTER (WHERE status = 'open') AS open, "
                "count(*) FILTER (WHERE status = 'waiting') AS waiting, "
                "count(*) FILTER (WHERE status = 'closed') AS closed, "
                "count(*) FILTER (WHERE assignee = :me AND status <> 'closed') AS mine, "
                "count(*) FILTER (WHERE party_id IS NULL) AS unfiled, count(*) AS all "
                "FROM comms.email_thread"
            ),
            {"me": me},
        )
        .mappings()
        .first()
    )
    return dict(r)


def conversation(s: Session, thread_id: uuid.UUID) -> list[dict]:
    """Messages and internal notes, oldest first, each message with its files."""
    items = [
        dict(r, item="email", files=[])
        for r in s.execute(
            text(
                "SELECT m.id, m.direction, m.status, m.status_reason, m.subject, m.body, "
                "m.created_at AS at, e.from_address, e.from_name, e.to_addresses, "
                "e.cc_addresses, e.html_received, e.signature_id, st.name AS signature_name, "
                "st.retired_at AS signature_retired FROM comms.email e JOIN comms.message m "
                "ON m.id = e.message_id LEFT JOIN comms.signature_template st ON st.id = "
                "e.signature_id WHERE e.thread_id = :t ORDER BY m.created_at, m.id"
            ),
            {"t": thread_id},
        ).mappings()
    ]
    by_id = {i["id"]: i for i in items}
    for f in s.execute(
        text(
            "SELECT f.id, f.message_id, f.filename, f.media_type, octet_length(f.content) AS "
            "size FROM comms.email_attachment f JOIN comms.email e ON e.message_id = "
            "f.message_id WHERE e.thread_id = :t ORDER BY f.added_at"
        ),
        {"t": thread_id},
    ).mappings():
        by_id[f["message_id"]]["files"].append(dict(f))
    notes = [
        dict(r, item="note")
        for r in s.execute(
            text(
                "SELECT n.id, n.body, n.created_at AS at, concat_ws(' ', p.given_name, "
                "p.family_name) AS who FROM comms.email_note n LEFT JOIN identity.party p ON "
                "p.id = n.by_party WHERE n.thread_id = :t"
            ),
            {"t": thread_id},
        ).mappings()
    ]
    return sorted(items + notes, key=lambda x: x["at"])


def size_words(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1000:
        return f"{n // 1000} KB"
    return f"{n} bytes"
