"""Email (decision 0055): the shared inbox, a thread, a new email, central signatures, and the
provider's inbound parse webhook."""

from __future__ import annotations

import hmac
import re
import uuid
from email.utils import getaddresses, parseaddr

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import text

from upp.comms import email as E
from upp.comms.providers import Sender, configured
from upp.comms.service import Refused
from upp.config import get_secret
from upp.fairhousing import service as fh
from upp.web.core import FLASHES, form_of, go, page, transaction
from upp.web.team import _base, properties, team_door

router = APIRouter()
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

FLASHES.update(
    {
        "mailbox_added": ("ok", "Mailbox added. Email from this community is sent from it."),
        "email_sent": ("ok", "Email sent. It is on the thread and the record."),
        "email_logged": (
            "ok",
            "Email written on the thread and the record. Email keys are not set yet, so it "
            "was not sent.",
        ),
        "email_suppressed": (
            "guidance",
            "Not sent: there is no address on file, or they opted out of email about their "
            "account. The attempt is on the record.",
        ),
        "email_failed": ("guidance", "The provider could not send it. The reason is below."),
        "email_empty": ("guidance", "Please write the email."),
        "email_subject": ("guidance", "An email needs a subject."),
        "email_address": ("guidance", "One of the addresses is not a whole email address."),
        "email_incomplete": ("guidance", "Please choose who and what it is about."),
        "email_files_too_big": ("guidance", "Attachments can be up to 25 MB in all."),
        "email_no_mailbox": ("guidance", "This community has no mailbox yet."),
        "email_unknown": ("guidance", "That conversation is not on the record."),
        "email_note_empty": ("guidance", "Please write the note."),
        "email_fair_housing": (
            "guidance",
            "Not sent. Its wording states a preference or limitation fair housing law "
            "forbids. The words and the reason are on the Fair Housing screen.",
        ),
        "email_note_saved": ("ok", "Note saved. Only the team sees it."),
        "email_status_saved": ("ok", "Conversation updated."),
        "email_filed": ("ok", "Conversation filed on the record."),
        "email_file_incomplete": ("guidance", "Choose whose record it belongs on."),
        "signature_published": (
            "ok",
            "Signature published. Every email from here on carries it; the earlier version "
            "is kept with the emails that carried it.",
        ),
        "signature_incomplete": ("guidance", "A signature needs a name and its lines."),
        "signature_placeholder": (
            "guidance",
            "Use only {name}, {title}, {phone}, {email} and {community} in a signature.",
        ),
        "signature_details_saved": ("ok", "Your signature details are saved."),
    }
)


def sender(request: Request) -> Sender:
    return getattr(request.app.state, "sender", None) or configured()


def _as(d) -> None:
    d.session.execute(text("SELECT set_config('upp.actor', :n, true)"), {"n": d.name})


def _tz(d) -> str | None:
    props = properties(d)
    return props[0]["time_zone"] if props else None


def _thread_or_404(d, thread_id: uuid.UUID) -> dict:
    t = E.thread(d.session, thread_id)
    if t is None or t["property_id"] not in d.team_properties:
        raise HTTPException(404, "No such conversation.")
    return t


async def _files(form) -> list[tuple[str, str, bytes]]:
    out = []
    for key, value in form.multi_items() if hasattr(form, "multi_items") else form.items():
        if key == "files" and not isinstance(value, str) and getattr(value, "filename", ""):
            content = await value.read()
            if content:
                out.append(
                    (value.filename, value.content_type or "application/octet-stream", content)
                )
    return out


async def _form(request: Request, d):
    """The posted form with its files (form_of checks origin and token)."""
    await form_of(request, d)
    return await request.form()


def _team(d) -> list[dict]:
    return d.rows(
        "SELECT DISTINCT p.id, concat_ws(' ', p.given_name, p.family_name) AS name "
        "FROM identity.party_role r JOIN identity.party p ON p.id = r.party_id "
        "WHERE r.role = 'team_member' AND r.entity_id = ANY(:p) AND upper_inf(r.valid) "
        "ORDER BY name",
        p=d.team_properties,
    )


def _who_has(d, address: str) -> list[dict]:
    if not address:
        return []
    return d.rows(
        "SELECT * FROM ("
        " SELECT cp.party_id, ap.agreement_id, 'resident' AS kind, concat_ws(' ', p.given_name, "
        " p.family_name) AS name FROM identity.contact_point cp JOIN identity.party p ON p.id = "
        " cp.party_id JOIN agreement.agreement_party ap ON ap.party_id = cp.party_id "
        " JOIN agreement.agreement a ON a.id = ap.agreement_id WHERE cp.channel = 'email' "
        " AND cp.retired_at IS NULL AND lower(cp.value) = :e AND a.property_id = ANY(:props) "
        " AND a.status IN ('active', 'draft', 'ended') "
        " UNION ALL SELECT v.party_id, NULL, 'vendor', p.organization_name FROM service.vendor v "
        " JOIN identity.party p ON p.id = v.party_id WHERE lower(v.email) = :e "
        " AND v.retired_at IS NULL "
        " UNION ALL SELECT cp.party_id, NULL, 'prospect', concat_ws(' ', p.given_name, "
        " p.family_name) FROM identity.contact_point cp JOIN identity.party p ON p.id = "
        " cp.party_id JOIN identity.party_role r ON r.party_id = cp.party_id AND r.role = "
        " 'prospect' WHERE cp.channel = 'email' AND lower(cp.value) = :e AND r.entity_id = "
        " ANY(:props)) x",
        e=address.lower(),
        props=d.team_properties,
    )


# The inbox ----------------------------------------------------------------------------------


@router.get("/team/inbox")
def inbox(request: Request, folder: str = "open", box: str = "", q: str = "", problem: str = ""):
    with team_door(request) as d:
        here = properties(d)
        folder = folder if folder in dict(E.FOLDERS) else "open"
        boxes = d.rows(
            "SELECT b.*, (SELECT count(*) FROM comms.email_thread t WHERE t.mailbox_id = b.id "
            "AND t.status = 'open') AS open FROM comms.mailbox b WHERE b.retired_at IS NULL "
            "ORDER BY b.owner_party NULLS FIRST, b.label"
        )
        box_id = next((b["id"] for b in boxes if str(b["id"]) == box), None)
        rows = E.threads(d.session, folder=folder, me=d.party_id, mailbox_id=box_id, find=q or None)
        return page(
            request,
            "team/inbox.html",
            d,
            **_base(d, "inbox"),
            tz=_tz(d),
            rows=rows,
            boxes=boxes,
            box=box_id,
            folder=folder,
            folders=E.FOLDERS,
            counts=E.folder_counts(d.session, d.party_id),
            statuses=E.STATUSES,
            kinds=E.RECORD_KINDS,
            q=q,
            live=type(sender(request)) is not Sender,
            prop_box=E.mailbox(d.session, here[0]["id"]) if len(here) == 1 else True,
            mailbox_problem=MAILBOX_PROBLEMS.get(problem),
        )


MAILBOX_PROBLEMS = {
    "address": "Give a whole email address, such as office@community.example.",
    "taken": "That address is already a mailbox here.",
}


@router.post("/team/inbox/mailboxes")
async def add_mailbox(request: Request):
    """A community's own mailbox (decision 0082): before this, only the demonstration setup
    wrote comms.mailbox, so a new community could not send or receive email."""
    with team_door(request) as d:
        form = await form_of(request, d)
        here = properties(d)
        if len(here) != 1:
            return go("/team/inbox")
        address = (form.get("address") or "").strip().lower()
        label = (form.get("label") or "").strip()[:80] or here[0]["name"]
        if not EMAIL.match(address):
            return go("/team/inbox?problem=address#mailbox")
        if d.value("SELECT 1 FROM comms.mailbox WHERE address = :a", a=address):
            return go("/team/inbox?problem=taken#mailbox")
        d.session.execute(
            text("INSERT INTO comms.mailbox (property_id, address, label) VALUES (:p, :a, :l)"),
            {"p": here[0]["id"], "a": address, "l": label},
        )
    return go("/team/inbox", "mailbox_added")


@router.get("/team/inbox/new")
def new_email(
    request: Request, to: str = "", party: str = "", agreement: str = "", subject: str = ""
):
    with team_door(request) as d:
        props = properties(d)
        prop = props[0] if props else None
        who = _who_has(d, to.strip())
        if party:
            who = [w for w in who if str(w["party_id"]) == party] or who
        if agreement:
            who = [w for w in who if str(w["agreement_id"]) == agreement] or who
        sig = None
        if prop:
            box = E.mailbox(d.session, prop["id"])
            sig = E.render(
                E.signature_template(d.session, prop["id"]),
                E.details(d.session, d.party_id),
                box["community"] if box else prop["name"],
                box["address"] if box else None,
            )
        return page(
            request,
            "team/email_new.html",
            d,
            **_base(d, "inbox"),
            to=to.strip(),
            subject=subject.strip()[:200],
            who=who,
            kinds=E.RECORD_KINDS,
            signature=sig,
            box=E.mailbox(d.session, prop["id"]) if prop else None,
            live=type(sender(request)) is not Sender,
        )


def _done(sent: E.Sent) -> str:
    return {"sent": "email_sent", "logged": "email_logged", "failed": "email_failed"}.get(
        sent.status, "email_suppressed"
    )


@router.post("/team/inbox/send")
async def send_new(request: Request):
    with team_door(request) as d:
        form = await _form(request, d)
        props = properties(d)
        if not props:
            raise HTTPException(404)
        files = await _files(form)
        _as(d)
        try:  # read and logged first, so a held email stays on the Fair Housing record
            fh.guard(d.session.connection(), props[0]["id"], "message", form.get("subject"),
                     form.get("body"))  # fmt: skip
        except fh.WordingHeld:
            return go("/team/inbox/new", "email_fair_housing")
        try:
            with d.session.begin_nested():
                party_id = agreement_id = kind = None
                choice = form.get("who", "")
                if choice and choice != "none":
                    kind, _, rest = choice.partition(":")
                    party_s, _, agreement_s = rest.partition(":")
                    party_id = uuid.UUID(party_s)
                    agreement_id = uuid.UUID(agreement_s) if agreement_s else None
                sent = E.send(
                    d.session,
                    sender(request),
                    property_id=props[0]["id"],
                    by_party=d.party_id,
                    subject=form.get("subject", ""),
                    body=form.get("body", ""),
                    to=E.addresses(form.get("to")),
                    cc=E.addresses(form.get("cc")),
                    party_id=party_id,
                    agreement_id=agreement_id,
                    kind=kind if party_id else None,
                    purpose=form.get("purpose", "account"),
                    files=files,
                )
        except ValueError:
            return go("/team/inbox/new", "email_incomplete")
        except Refused as refused:
            return go("/team/inbox/new", str(refused))
    return go(f"/team/inbox/{sent.thread_id}", _done(sent))


# One conversation ---------------------------------------------------------------------------


@router.get("/team/inbox/{thread_id}")
def conversation(request: Request, thread_id: uuid.UUID):
    with team_door(request) as d:
        t = _thread_or_404(d, thread_id)
        items = E.conversation(d.session, thread_id)
        last_in = next(
            (i for i in reversed(items) if i["item"] == "email" and i["direction"] == "in"), None
        )
        sig = E.render(
            E.signature_template(d.session, t["property_id"]),
            E.details(d.session, d.party_id),
            (box := E.mailbox(d.session, t["property_id"]) or {}).get("community", ""),
            box.get("address"),
        )
        return page(
            request,
            "team/email_thread.html",
            d,
            **_base(d, "inbox"),
            tz=_tz(d),
            t=t,
            items=items,
            reply_to=last_in["from_address"] if last_in else None,
            who=_who_has(d, last_in["from_address"]) if (last_in and not t["party_id"]) else [],
            team=_team(d),
            statuses=E.STATUSES,
            kinds=E.RECORD_KINDS,
            signature=sig,
            size=E.size_words,
            live=type(sender(request)) is not Sender,
        )


@router.post("/team/inbox/{thread_id}/reply")
async def reply(request: Request, thread_id: uuid.UUID):
    back = f"/team/inbox/{thread_id}"
    with team_door(request) as d:
        form = await _form(request, d)
        t = _thread_or_404(d, thread_id)
        files = await _files(form)
        _as(d)
        try:  # read and logged first, so a held email stays on the Fair Housing record
            fh.guard(d.session.connection(), t["property_id"], "message", form.get("subject"),
                     form.get("body"))  # fmt: skip
        except fh.WordingHeld:
            return go(back + "#reply", "email_fair_housing")
        try:
            with d.session.begin_nested():
                sent = E.send(
                    d.session,
                    sender(request),
                    property_id=t["property_id"],
                    by_party=d.party_id,
                    subject="Re: " + t["subject"].removeprefix("Re: "),
                    body=form.get("body", ""),
                    to=E.addresses(form.get("to")),
                    cc=E.addresses(form.get("cc")),
                    thread_id=thread_id,
                    purpose=form.get("purpose", "account"),
                    files=files,
                )
        except Refused as refused:
            return go(back + "#reply", str(refused))
    return go(back, _done(sent))


@router.post("/team/inbox/{thread_id}/note")
async def add_note(request: Request, thread_id: uuid.UUID):
    back = f"/team/inbox/{thread_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _thread_or_404(d, thread_id)
        _as(d)
        try:
            with d.session.begin_nested():
                E.note(d.session, thread_id, form.get("body", ""), d.party_id)
        except Refused as refused:
            return go(back, str(refused))
    return go(back, "email_note_saved")


@router.post("/team/inbox/{thread_id}/status")
async def status(request: Request, thread_id: uuid.UUID):
    back = f"/team/inbox/{thread_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        _thread_or_404(d, thread_id)
        _as(d)
        try:
            with d.session.begin_nested():
                if "status" in form:
                    E.set_status(d.session, thread_id, form.get("status", ""))
                if "assignee" in form:
                    a = form.get("assignee") or ""
                    E.assign(d.session, thread_id, uuid.UUID(a) if a else None)
        except (Refused, ValueError):
            return go(back, "email_incomplete")
    return go(back, "email_status_saved")


@router.post("/team/inbox/{thread_id}/file")
async def file(request: Request, thread_id: uuid.UUID):
    back = f"/team/inbox/{thread_id}"
    with team_door(request) as d:
        form = await form_of(request, d)
        t = _thread_or_404(d, thread_id)
        _as(d)
        try:
            with d.session.begin_nested():
                choice = form.get("who", "")
                if choice == "new":
                    from upp.comms.calls import new_prospect

                    party_id = new_prospect(
                        d.session,
                        t["property_id"],
                        given=form.get("given", ""),
                        family=form.get("family", ""),
                        phone=None,
                    )
                    addr = d.value(
                        "SELECT e.from_address FROM comms.email e JOIN comms.message m ON "
                        "m.id = e.message_id WHERE e.thread_id = :t AND m.direction = 'in' "
                        "ORDER BY m.created_at DESC LIMIT 1",
                        t=thread_id,
                    )
                    if addr:
                        d.session.execute(
                            text(
                                "INSERT INTO identity.contact_point (party_id, channel, value) "
                                "VALUES (:p, 'email', :v)"
                            ),
                            {"p": party_id, "v": addr},
                        )
                    agreement_id, kind = None, "prospect"
                else:
                    kind, _, rest = choice.partition(":")
                    party_s, _, agreement_s = rest.partition(":")
                    party_id = uuid.UUID(party_s)
                    agreement_id = uuid.UUID(agreement_s) if agreement_s else None
                E.file_thread(
                    d.session, thread_id, party_id=party_id, agreement_id=agreement_id, kind=kind
                )
        except ValueError:
            return go(back, "email_file_incomplete")
        except Refused as refused:
            return go(back, str(refused))
    return go(back, "email_filed")


@router.get("/team/inbox/files/{file_id}")
def attachment(request: Request, file_id: uuid.UUID):
    with team_door(request) as d:
        f = d.row(
            "SELECT f.filename, f.media_type, f.content FROM comms.email_attachment f "
            "JOIN comms.email e ON e.message_id = f.message_id JOIN comms.email_thread t "
            "ON t.id = e.thread_id WHERE f.id = :f AND t.property_id = ANY(:p)",
            f=file_id,
            p=d.team_properties,
        )
        if f is None:
            raise HTTPException(404)
        safe = "".join(ch for ch in f["filename"] if ch.isalnum() or ch in "._- ")[:120] or "file"
        return Response(
            bytes(f["content"]),
            # Files from outside are downloaded, never shown in the console's own origin.
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{safe}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )


# Signatures ---------------------------------------------------------------------------------


@router.get("/team/signatures")
def signatures(request: Request):
    with team_door(request) as d:
        props = properties(d)
        prop = props[0] if props else None
        box = E.mailbox(d.session, prop["id"]) if prop else None
        community = (box or {}).get("community") or (prop["name"] if prop else "")
        portfolio = E.signature_template(d.session, None)
        own = d.row(
            "SELECT * FROM comms.signature_template WHERE retired_at IS NULL AND property_id = :p",
            p=prop["id"] if prop else None,
        )
        history = d.rows(
            "SELECT t.*, (SELECT count(*) FROM comms.email e WHERE e.signature_id = t.id) AS "
            "carried FROM comms.signature_template t ORDER BY t.created_at DESC LIMIT 20"
        )
        me = E.details(d.session, d.party_id)
        return page(
            request,
            "team/signatures.html",
            d,
            **_base(d, "signatures"),
            tz=_tz(d),
            portfolio=portfolio,
            own=own,
            in_force=own or portfolio,
            preview=E.render(own or portfolio, me, community, (box or {}).get("address")),
            history=history,
            person=me,
            placeholders=E.PLACEHOLDERS,
        )


@router.post("/team/signatures")
async def publish(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        props = properties(d)
        scope = form.get("scope", "property")
        property_id = props[0]["id"] if (props and scope == "property") else None
        _as(d)
        try:
            with d.session.begin_nested():
                E.publish_signature(
                    d.session,
                    property_id,
                    name=form.get("name", ""),
                    body=form.get("body", ""),
                    disclaimer=form.get("disclaimer"),
                    by=d.name,
                )
        except Refused as refused:
            return go("/team/signatures", str(refused))
    return go("/team/signatures", "signature_published")


@router.post("/team/signatures/details")
async def my_details(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        _as(d)
        E.set_details(
            d.session, d.party_id, title=form.get("title", ""), phone=form.get("phone", "")
        )
    return go("/team/signatures", "signature_details_saved")


# The provider's inbound parse ---------------------------------------------------------------


def _header(raw: str, name: str) -> str | None:
    want = name.lower() + ":"
    lines = (raw or "").replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.lower().startswith(want):
            value = line[len(want) :].strip()
            for more in lines[i + 1 :]:
                if more[:1] in (" ", "\t"):
                    value += " " + more.strip()
                else:
                    break
            return value or None
    return None


@router.post("/hooks/sendgrid/inbound/{key}")
async def inbound(request: Request, key: str):
    """An email to one of our mailboxes, from SendGrid Inbound Parse. The parse webhook is
    not signed, so the URL carries a secret the server checks (UPP_SENDGRID_INBOUND_KEY)."""
    secret = get_secret("SENDGRID_INBOUND_KEY")
    if not secret or not hmac.compare_digest(secret, key):
        raise HTTPException(403, "Not from the email provider.")
    form = await request.form()
    name, address = parseaddr(form.get("from", ""))
    to = [a.lower() for _, a in getaddresses([form.get("to", "")]) if a]
    cc = [a.lower() for _, a in getaddresses([form.get("cc", "")]) if a]
    headers = form.get("headers", "")
    refs = (_header(headers, "References") or "").split()
    with transaction(request.app.state.engine, "upp_app") as s:
        mid = s.execute(
            text(
                "SELECT comms.receive_email(:f, :fn, CAST(:to AS text[]), CAST(:cc AS text[]), "
                ":sub, :t, :h, :irt, CAST(:refs AS text[]), :html)"
            ),
            {
                "f": address,
                "fn": name,
                "to": to,
                "cc": cc,
                "sub": form.get("subject", ""),
                "t": (form.get("text") or "")[:200000],
                "h": _header(headers, "Message-ID"),
                "irt": _header(headers, "In-Reply-To"),
                "refs": refs,
                "html": bool(form.get("html")),
            },
        ).scalar()
        if mid is not None:
            total = 0
            for _key, value in form.multi_items():
                if isinstance(value, str) or not getattr(value, "filename", ""):
                    continue
                content = await value.read()
                total += len(content)
                if not content or total > E.MAX_FILES_BYTES:
                    continue
                s.execute(
                    text("SELECT comms.attach_received(:m, :n, :t, :c)"),
                    {
                        "m": mid,
                        "n": value.filename[:255],
                        "t": value.content_type or "application/octet-stream",
                        "c": content,
                    },
                )
    # 200 either way: an address that is not ours is dropped, not retried.
    return PlainTextResponse("")
