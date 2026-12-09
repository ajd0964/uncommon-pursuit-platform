"""Service intake in the console (decision 0061; D16 §03 Rule 2; register A28).

A need from any channel lands here in the person's own words: typed in by the team, or
taken from a text, an email or a call already on the record. A named team member files it
as a request, with AI's proposal beside the words where A28 is on, or closes it with the
reason. The request's clock runs from when the need reached us."""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from upp.ai import intake as proposals
from upp.ai import service as ai
from upp.fairhousing import service as fair_housing
from upp.service import intake
from upp.web.core import FLASHES, form_of, go, page
from upp.web.team import _base, residents, team_door
from upp.web.team_comms import _as
from upp.web.team_detail import _prop_or_404

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "intake_filed": (
            "ok",
            "Filed as a service request. Its clock runs from when it reached us.",
        ),
        "intake_closed": ("ok", "Closed with its reason. The words stay on the record."),
    }
)

# A sensitive moment: what the person filing it is told, beside the words.
TOPIC_WORDS = {
    "Safety": "Safety words. Read it now; if it cannot wait, file it as an emergency.",
    "Health": "Health words. A person reads and files this; AI proposes nothing.",
    "Accommodation": "It may be a request for an accommodation. Write it down in fair housing "
    "too, so its 10-day clock starts.",
    "Fair Housing": "It may be a fair housing complaint. Tell the property manager today.",
    "Legal": "Legal words. A person reads and files this; tell the property manager.",
    "Welfare": "Someone may not be safe. Read it now and tell the property manager.",
}


def _uuid(raw: str | None, what: str = "intake") -> uuid.UUID:
    try:
        return uuid.UUID(raw or "")
    except ValueError as e:
        raise HTTPException(404, f"No such {what}.") from e


def _names(d, agreement_id, party_id) -> list[str]:
    """The names the pseudonymizer hides: the household's people, or the one sender."""
    rows = d.rows(
        "SELECT p.given_name, p.family_name, p.preferred_name FROM identity.party p "
        "WHERE p.id = :party OR p.id IN (SELECT party_id FROM agreement.agreement_party "
        "WHERE agreement_id = :a)",
        party=party_id,
        a=agreement_id,
    )
    names = []
    for r in rows:
        full = " ".join(x for x in (r["given_name"], r["family_name"]) if x)
        names += [n for n in (full, r["given_name"], r["family_name"], r["preferred_name"]) if n]
    return names


@router.get("/intake")
def intake_list(request: Request):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        props = d.team_properties
        rows = intake.waiting(d.session, props)
        for r in rows:
            r["proposal"] = proposals.proposal_for(d.session, r["id"])
        return page(
            request,
            "team/intake.html",
            d,
            **_base(d, "intake"),
            waiting=rows,
            done=intake.decided(d.session, props),
            file_as=intake.FILE_AS,
            on=ai.is_on(d.session, proposals.FEATURE, prop["id"]),
            tz=prop["time_zone"],
        )


@router.get("/intake/new")
def intake_new(request: Request, message: str | None = None, thread: str | None = None):
    with team_door(request) as d:
        prop = _prop_or_404(d)
        start = {"channel": "phone", "their_words": "", "agreement_id": None}
        if thread:
            message = str(intake.latest_inbound(d.session, _uuid(thread, "conversation")) or "")
            if not message:
                raise HTTPException(404, "No message from them in that conversation yet.")
        if message:
            got = intake.from_message(d.session, _uuid(message, "message"))
            if got is None:
                raise HTTPException(404, "No such message.")
            start = got
            prop = _prop_or_404(d, got["property_id"])
        taken = []
        if start.get("source_message_id"):
            taken = d.rows(
                "SELECT n.id, n.recorded_at FROM service.intake n WHERE n.source_message_id = :m",
                m=start["source_message_id"],
            )
        return page(
            request,
            "team/intake_new.html",
            d,
            **_base(d, "intake"),
            start=start,
            taken=taken,
            households=residents(d),
            channels=intake.CHANNELS,
            on=ai.is_on(d.session, proposals.FEATURE, prop["id"]),
            p=prop,
            tz=prop["time_zone"],
        )


def _when(raw: str | None, tz: str) -> datetime | None:
    if not raw:
        return None
    try:
        at = datetime.fromisoformat(raw)
    except ValueError as e:
        raise HTTPException(400, "Give the date and time it reached us.") from e
    if at.tzinfo is None:
        at = at.replace(tzinfo=ZoneInfo(tz))
    if at > datetime.now(ZoneInfo(tz)):
        raise HTTPException(400, "It cannot have reached us in the future.")
    return at


@router.post("/intake")
async def intake_record(request: Request):
    with team_door(request) as d:
        form = await form_of(request, d)
        source = None
        if form.get("message"):
            src = intake.from_message(d.session, _uuid(form.get("message"), "message"))
            if src is None:
                raise HTTPException(404, "No such message.")
            source = src
        prop = _prop_or_404(d, source["property_id"] if source else None)
        agreement_id = None
        if form.get("household"):
            agreement_id = _uuid(form.get("household"), "household")
            if not d.value(
                "SELECT 1 FROM agreement.agreement WHERE id = :a AND property_id = :p",
                a=agreement_id,
                p=prop["id"],
            ):
                raise HTTPException(400, "That household is not at this community.")
        _as(d)
        try:
            iid = intake.record(
                d.session,
                property_id=prop["id"],
                channel=source["channel"] if source else form.get("channel", ""),
                their_words=form.get("their_words", ""),
                received_at=source["received_at"]
                if source
                else _when(form.get("received_at"), prop["time_zone"]),
                party_id=source["party_id"] if source else None,
                agreement_id=agreement_id or (source["agreement_id"] if source else None),
                source_message_id=source["source_message_id"] if source else None,
            )
        except intake.IntakeRefused as e:
            raise HTTPException(400, str(e)) from e
        n = intake.get(d.session, iid)
        # Switched off between the page and the press: intake goes on without a proposal.
        with contextlib.suppress(ai.AIOff):
            proposals.propose(d.session, n, names=_names(d, n["agreement_id"], n["party_id"]))
        return go(f"/team/intake/{iid}")


def _intake_or_404(d, intake_id: str) -> dict:
    n = intake.get(d.session, _uuid(intake_id))
    if n is None:
        raise HTTPException(404, "No such intake.")
    return n


@router.get("/intake/{intake_id}")
def intake_detail(request: Request, intake_id: str):
    with team_door(request) as d:
        n = _intake_or_404(d, intake_id)
        prop = _prop_or_404(d, n["property_id"])
        p = proposals.proposal_for(d.session, n["id"])
        category = p.category if p and p.category else None
        if p and p.escalation == "Safety":
            category = "emergency_maintenance"  # a person confirms; AI proposed nothing
        return page(
            request,
            "team/intake_detail.html",
            d,
            **_base(d, "intake"),
            n=n,
            proposal=p,
            category=category,
            summary=(p.summary if p and p.summary else intake_summary(n["their_words"])),
            topic_words=TOPIC_WORDS,
            file_as=intake.FILE_AS,
            close_reasons=intake.CLOSE_REASONS,
            households=residents(d) if not n["agreement_id"] else [],
            on=ai.is_on(d.session, proposals.FEATURE, prop["id"]),
            p=prop,
            tz=prop["time_zone"],
        )


def intake_summary(words: str) -> str:
    first = words.strip().splitlines()[0].strip() if words.strip() else ""
    return first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "..."


@router.post("/intake/{intake_id}/file")
async def intake_file(request: Request, intake_id: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        n = _intake_or_404(d, intake_id)
        agreement_id = None
        if form.get("household"):
            agreement_id = _uuid(form.get("household"), "household")
            if not d.value(
                "SELECT 1 FROM agreement.agreement WHERE id = :a AND property_id = :p",
                a=agreement_id,
                p=n["property_id"],
            ):
                raise HTTPException(400, "That household is not at this community.")
        category = form.get("category", "")
        summary = form.get("summary", "")
        try:
            fair_housing.floor(summary)
        except fair_housing.WordingHeld as held:
            raise HTTPException(400, str(held)) from held
        _as(d)
        try:
            proposals.settle(d.session, n["id"], category=category, summary=summary)
            issue_id = intake.file_request(
                d.session,
                n["id"],
                category=category,
                summary=summary,
                agreement_id=agreement_id,
            )
        except (intake.IntakeRefused, ai.AIRefused) as e:
            raise HTTPException(400, str(e)) from e
        return go(f"/team/requests/{issue_id}", "intake_filed")


@router.post("/intake/{intake_id}/close")
async def intake_close(request: Request, intake_id: str):
    with team_door(request) as d:
        form = await form_of(request, d)
        n = _intake_or_404(d, intake_id)
        _as(d)
        try:
            intake.close(d.session, n["id"], form.get("reason", ""))
            proposals.settle(d.session, n["id"], note=form.get("reason"))
        except intake.IntakeRefused as e:
            raise HTTPException(400, str(e)) from e
        return go("/team/intake", "intake_closed")
