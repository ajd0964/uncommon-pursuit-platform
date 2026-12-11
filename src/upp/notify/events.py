"""What the platform tells people about, event by event (decision 0079).

Each function here is called from the route or service that made the event happen, looks
up what the words need, and hands one `emit` to the service. Every call is quiet: a
notification that cannot be written is logged and never undoes the work it reports, so a
resident's request is kept even when nobody could be told. Routes that finish their work
outside a door transaction (payables, the close, a resident's payment) call `system`,
which opens the ledger writer's own transaction for the telling."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from upp.comms.providers import Sender, configured
from upp.notify import service as ns
from upp.notify.service import Recipient

log = logging.getLogger("upp.notify")


def sender_of(request) -> Sender | None:
    """The app's sender if a test set one, else the one the server settings allow."""
    return getattr(request.app.state, "sender", None) or configured()


def quietly(s: Session, fn: Callable[[Session], object]) -> object | None:
    """Run `fn` in a savepoint; a failure is logged and leaves the transaction whole."""
    try:
        with s.begin_nested():
            return fn(s)
    except Exception:  # noqa: BLE001 - telling someone never undoes what happened
        log.exception("a notification could not be written")
        return None


def after(request, fn: Callable[[Session], object]) -> object | None:
    """Tell people about work a route finished outside its door transaction: a fresh
    transaction as the same signed-in person, so what they may see and send is unchanged."""
    from upp.web.core import COOKIE

    return system(request.app.state.engine, fn, token=request.cookies.get(COOKIE))


def system(engine: Engine, fn: Callable[[Session], object], *, token: str | None) -> object | None:
    """One quiet transaction as the person whose sign-in `token` names."""
    from upp.web.core import transaction

    try:
        with transaction(engine, "upp_app", token) as s:
            return quietly(s, fn)
    except Exception:  # noqa: BLE001
        log.exception("a notification could not be written")
        return None


# Lookups ------------------------------------------------------------------------------------


def _money(amount) -> str:
    return f"${Decimal(amount):,.2f}"


def _property(s: Session, property_id) -> str:
    return (
        s.execute(
            text("SELECT coalesce(display_name, legal_name) FROM entity.entity WHERE id = :p"),
            {"p": property_id},
        ).scalar()
        or ""
    )


def _household(s: Session, agreement_id) -> dict:
    row = s.execute(
        text(
            "SELECT a.property_id, "
            "(SELECT string_agg(concat_ws(' ', p.given_name, p.family_name), ' & ' "
            " ORDER BY ap.id) FROM agreement.agreement_party ap JOIN identity.party p "
            " ON p.id = ap.party_id WHERE ap.agreement_id = a.id AND ap.role = 'lessee') "
            " AS household, "
            "(SELECT string_agg(coalesce(sp.name, sp.code), ', ') FROM agreement.agreement_space "
            " ags JOIN inventory.space sp ON sp.id = ags.space_id WHERE ags.agreement_id = a.id) "
            " AS site FROM agreement.agreement a WHERE a.id = :a"
        ),
        {"a": agreement_id},
    ).mappings().one_or_none()  # fmt: skip
    return dict(row) if row else {"property_id": None, "household": "", "site": ""}


def _issue(s: Session, issue_id) -> dict | None:
    row = s.execute(
        text(
            "SELECT i.id, i.property_id, i.summary, i.agreement_id, i.party_id, i.assigned_to, "
            "i.response_due, sp.code AS site_code, coalesce(sp.name, sp.code) AS site, "
            "concat_ws(' ', ap.given_name, ap.family_name) AS owner "
            "FROM service.service_issue i LEFT JOIN inventory.space sp ON sp.id = i.space_id "
            "LEFT JOIN identity.party ap ON ap.id = i.assigned_to WHERE i.id = :i"
        ),
        {"i": issue_id},
    ).mappings().one_or_none()  # fmt: skip
    return dict(row) if row else None


def _when(s: Session, property_id, at: datetime | None) -> str:
    if at is None:
        return "soon"
    local = at.astimezone(ns._property_zone(s, property_id))
    return local.strftime("%A, %B %-d at %-I:%M %p")


def _resident_recipients(s: Session, issue: dict) -> list[Recipient]:
    if issue["agreement_id"]:
        return ns.lessees(s, issue["agreement_id"])
    if issue["party_id"]:
        return [Recipient(issue["party_id"], "resident")]
    return []


# Service ------------------------------------------------------------------------------------


def service_received(s: Session, sender, issue_id: uuid.UUID) -> None:
    def tell(s):
        i = _issue(s, issue_id)
        if i is None:
            return
        due = _when(s, i["property_id"], i["response_due"])
        href = f"/requests/{issue_id}"
        ns.emit(
            s,
            sender,
            kind="service.received",
            recipients=_resident_recipients(s, i),
            property_id=i["property_id"],
            subject=("service_issue", issue_id),
            href=href,
            summary=i["summary"],
            owner=i["owner"] or "the team",
            due=due,
        )
        hh = _household(s, i["agreement_id"])["household"] if i["agreement_id"] else ""
        ns.emit(
            s,
            sender,
            kind="service.new_at_property",
            recipients=ns.holders(s, i["property_id"], "service.requests", "E"),
            property_id=i["property_id"],
            subject=("service_issue", issue_id),
            href=f"/team/requests/{issue_id}",
            summary=i["summary"],
            household=hh or "A resident",
            due=due,
        )

    quietly(s, tell)


def service_update(s: Session, sender, issue_id: uuid.UUID, act: str, note: str) -> None:
    """`act` is respond or resolve."""

    def tell(s):
        i = _issue(s, issue_id)
        if i is None:
            return
        ns.emit(
            s,
            sender,
            kind="service.responded" if act == "respond" else "service.resolved",
            recipients=_resident_recipients(s, i),
            property_id=i["property_id"],
            subject=("service_issue", issue_id),
            href=f"/requests/{issue_id}",
            summary=i["summary"],
            note=note,
        )

    quietly(s, tell)


def service_assigned(s: Session, sender, issue_id: uuid.UUID, to_party: uuid.UUID) -> None:
    def tell(s):
        i = _issue(s, issue_id)
        if i is None:
            return
        hh = _household(s, i["agreement_id"])["household"] if i["agreement_id"] else ""
        ns.emit(
            s,
            sender,
            kind="service.assigned",
            recipients=[Recipient(to_party, "team")],
            property_id=i["property_id"],
            subject=("service_issue", issue_id),
            href=f"/team/requests/{issue_id}",
            summary=i["summary"],
            site=i["site"] or "the property",
            household=hh or "The resident",
            due=_when(s, i["property_id"], i["response_due"]),
        )

    quietly(s, tell)


# Account ------------------------------------------------------------------------------------


def payment_received(s: Session, sender, agreement_id: uuid.UUID, amount, payer=None) -> None:
    def tell(s):
        hh = _household(s, agreement_id)
        who = [Recipient(payer, "resident")] if payer else ns.lessees(s, agreement_id)
        ns.emit(
            s,
            sender,
            kind="account.payment_received",
            recipients=who,
            property_id=hh["property_id"],
            subject=("agreement", agreement_id),
            href="/pay",
            amount=_money(amount),
        )

    quietly(s, tell)


def lease_sent(s: Session, sender, agreement_id: uuid.UUID) -> None:
    def tell(s):
        hh = _household(s, agreement_id)
        ns.emit(
            s,
            sender,
            kind="account.lease_sent",
            recipients=ns.lessees(s, agreement_id),
            property_id=hh["property_id"],
            subject=("agreement", agreement_id),
            href="/lease",
        )

    quietly(s, tell)


def lease_signed(s: Session, sender, agreement_id: uuid.UUID) -> None:
    def tell(s):
        hh = _household(s, agreement_id)
        ns.emit(
            s,
            sender,
            kind="account.lease_signed",
            recipients=ns.holders(s, hh["property_id"], "leasing.leases", "E"),
            property_id=hh["property_id"],
            subject=("agreement", agreement_id),
            href=f"/team/residents/{agreement_id}",
            household=hh["household"] or "The household",
            site=hh["site"] or "",
        )

    quietly(s, tell)


def vendor_paid(s: Session, sender, run_id: uuid.UUID) -> None:
    def tell(s):
        rows = s.execute(
            text(
                "SELECT p.vendor_id, sum(p.amount) AS amount, r.property_id "
                "FROM payables.payment p JOIN payables.run r ON r.id = p.run_id "
                "WHERE p.run_id = :r AND p.status IN ('issued', 'paid') "
                "GROUP BY p.vendor_id, r.property_id"
            ),
            {"r": run_id},
        ).mappings()
        for r in rows:
            vendor = s.execute(
                text(
                    "SELECT coalesce(p.organization_name, concat_ws(' ', p.given_name, "
                    "p.family_name)) FROM service.vendor v JOIN identity.party p "
                    "ON p.id = v.party_id WHERE v.id = :v"
                ),
                {"v": r["vendor_id"]},
            ).scalar()
            ns.emit(
                s,
                sender,
                kind="account.vendor_paid",
                recipients=ns.vendor_contacts(s, r["vendor_id"]),
                property_id=r["property_id"],
                subject=("payment_run", run_id),
                href="/vendor/payments",
                in_app_only=True,
                vendor=vendor or "",
                amount=_money(r["amount"]),
                property=_property(s, r["property_id"]),
            )

    quietly(s, tell)


# Packages, bookings, community --------------------------------------------------------------


def package_arrived(s: Session, sender, property_id, package_id: uuid.UUID) -> None:
    def tell(s):
        row = s.execute(
            text("SELECT agreement_id, held_at FROM frontdesk.package WHERE id = :i"),
            {"i": package_id},
        ).mappings().one_or_none()  # fmt: skip
        if row is None:
            return
        ns.emit(
            s,
            sender,
            kind="packages.arrived",
            recipients=ns.lessees(s, row["agreement_id"]),
            property_id=property_id,
            subject=("package", package_id),
            href="/packages",
            in_app_only=True,  # the front desk's own text already carried it
            where=row["held_at"],
        )

    quietly(s, tell)


def booking_confirmed(s: Session, sender, booking_id: uuid.UUID) -> None:
    def tell(s):
        row = s.execute(
            text(
                "SELECT b.property_id, b.party_id, a.name, lower(b.during) AS starts "
                "FROM amenity.booking b JOIN amenity.amenity a ON a.id = b.amenity_id "
                "WHERE b.id = :i"
            ),
            {"i": booking_id},
        ).mappings().one_or_none()  # fmt: skip
        if row is None:
            return
        ns.emit(
            s,
            sender,
            kind="bookings.confirmed",
            recipients=[Recipient(row["party_id"], "resident")],
            property_id=row["property_id"],
            subject=("booking", booking_id),
            href="/amenities",
            amenity=row["name"],
            when=_when(s, row["property_id"], row["starts"]),
        )

    quietly(s, tell)


def broadcast_sent(s: Session, property_id, broadcast_id: uuid.UUID, people, subject, body):
    def tell(s):
        ns.emit(
            s,
            None,
            kind="community.broadcast",
            recipients=[Recipient(p["party_id"], "resident") for p in people],
            property_id=property_id,
            subject=("broadcast", broadcast_id),
            href="/messages",
            in_app_only=True,
            subject_line=(subject or "").strip() or "A note from your community",
            body=(body or "").strip()[:280],
        )

    quietly(s, tell)


def digest_sent(s: Session, property_id, day, party_ids: list[uuid.UUID]) -> None:
    def tell(s):
        ns.emit(
            s,
            None,
            kind="community.digest",
            recipients=[Recipient(p, "resident") for p in party_ids],
            property_id=property_id,
            subject=None,
            href=f"/digest?day={day}",
            in_app_only=True,
            property=_property(s, property_id),
            body=f"The Digest for {day.strftime('%A, %B %-d')} is ready to read.",
        )

    quietly(s, tell)


# Approvals ----------------------------------------------------------------------------------


def invoice_received(s: Session, sender, bill_id: uuid.UUID) -> None:
    def tell(s):
        row = s.execute(
            text(
                "SELECT b.property_id, b.amount, coalesce(p.organization_name, "
                "concat_ws(' ', p.given_name, p.family_name)) AS vendor FROM payables.bill b "
                "JOIN service.vendor v ON v.id = b.vendor_id "
                "JOIN identity.party p ON p.id = v.party_id WHERE b.id = :i"
            ),
            {"i": bill_id},
        ).mappings().one_or_none()  # fmt: skip
        if row is None:
            return
        ns.emit(
            s,
            sender,
            kind="approvals.invoice",
            recipients=ns.holders(s, row["property_id"], "acct.payables", "E"),
            property_id=row["property_id"],
            subject=("bill", bill_id),
            href=f"/team/payables/invoices/{bill_id}",
            vendor=row["vendor"],
            amount=_money(row["amount"]),
            property=_property(s, row["property_id"]),
        )

    quietly(s, tell)


def payment_requested(s: Session, sender, run_id: uuid.UUID) -> None:
    def tell(s):
        row = s.execute(
            text(
                "SELECT r.property_id, r.pay_on, count(p.id) AS vendors, "
                "coalesce(sum(p.amount), 0) AS amount FROM payables.run r "
                "LEFT JOIN payables.payment p ON p.run_id = r.id AND p.status <> 'cancelled' "
                "WHERE r.id = :i GROUP BY r.id"
            ),
            {"i": run_id},
        ).mappings().one_or_none()  # fmt: skip
        if row is None:
            return
        ns.emit(
            s,
            sender,
            kind="approvals.payment_request",
            recipients=ns.holders(s, row["property_id"], "acct.vendor_payments", "E"),
            property_id=row["property_id"],
            subject=("payment_run", run_id),
            href=f"/team/payables/requests/{run_id}",
            count=int(row["vendors"]),
            amount=_money(row["amount"]),
            property=_property(s, row["property_id"]),
            pay_on=row["pay_on"].strftime("%B %-d"),
        )

    quietly(s, tell)


def _close_run(s: Session, run_id) -> dict | None:
    row = s.execute(
        text("SELECT id, entity_id, kind, month FROM close.run WHERE id = :i"), {"i": run_id}
    ).mappings().one_or_none()  # fmt: skip
    return dict(row) if row else None


def _period(run: dict) -> str:
    return run["month"].strftime("%Y") if run["kind"] == "year" else run["month"].strftime("%B %Y")


def close_prepared(s: Session, sender, run_id: uuid.UUID, task_ids: list | None) -> None:
    """`task_ids` None means every task of the run now standing prepared."""

    def tell(s):
        run = _close_run(s, run_id)
        if run is None or task_ids == []:
            return
        titles = s.execute(
            text(
                "SELECT title FROM close.task WHERE run_id = :r AND state = 'prepared' "
                "AND (CAST(:t AS uuid[]) IS NULL OR id = ANY(:t)) ORDER BY seq"
            ),
            {"r": run_id, "t": list(task_ids) if task_ids else None},
        ).scalars().all()  # fmt: skip
        if not titles:
            return
        task = titles[0] if len(titles) == 1 else f"{len(titles)} close tasks"
        ns.emit(
            s,
            sender,
            kind="approvals.close_task",
            recipients=ns.holders(s, run["entity_id"], "acct.close", "E"),
            property_id=run["entity_id"],
            subject=("close_run", run_id),
            href=f"/team/close/{run_id}",
            task=task,
            period=_period(run),
            property=_property(s, run["entity_id"]),
        )

    quietly(s, tell)


def close_certified(s: Session, sender, run_id: uuid.UUID, by_party: uuid.UUID) -> None:
    def tell(s):
        run = _close_run(s, run_id)
        if run is None:
            return
        who = ns._given_name(s, by_party)
        ns.emit(
            s,
            sender,
            kind="approvals.close_certified",
            recipients=ns.holders(s, run["entity_id"], "acct.close", "V"),
            property_id=run["entity_id"],
            subject=("close_run", run_id),
            href=f"/team/close/{run_id}",
            period=_period(run),
            property=_property(s, run["entity_id"]),
            who=who or "a person",
        )

    quietly(s, tell)


# Steward and compliance ---------------------------------------------------------------------


def steward_drafted(s: Session, property_id, action_id: uuid.UUID, steward: str, what: str):
    def tell(s):
        ns.emit(
            s,
            None,
            kind="steward.draft",
            recipients=ns.holders(s, property_id, "ai.review", "E"),
            property_id=property_id,
            subject=("ai_action", action_id),
            href="/team/ai",
            steward=steward,
            what=what,
            property=_property(s, property_id),
        )

    quietly(s, tell)


def accommodation_asked(s: Session, sender, property_id, request_id: uuid.UUID) -> None:
    def tell(s):
        row = s.execute(
            text(
                "SELECT r.requester_name, r.agreement_id FROM fairhousing.request r WHERE r.id = :i"
            ),
            {"i": request_id},
        ).mappings().one_or_none()  # fmt: skip
        if row is None:
            return
        who = row["requester_name"] or (
            _household(s, row["agreement_id"])["household"] if row["agreement_id"] else ""
        )
        ns.emit(
            s,
            sender,
            kind="compliance.accommodation",
            recipients=ns.holders(s, property_id, "compliance.fair_housing", "E"),
            property_id=property_id,
            subject=("fair_housing_request", request_id),
            href=f"/team/fair-housing/requests/{request_id}",
            who=who or "A resident",
            property=_property(s, property_id),
        )

    quietly(s, tell)


# Security -----------------------------------------------------------------------------------


NEW_DEVICE_DAYS = 30


def device_is_new(auth: Session, account_id: uuid.UUID, agent: str | None) -> bool:
    """Run by the sign-in service's own role: has this browser signed in within
    NEW_DEVICE_DAYS? The sign-in just made is itself one event, so unseen counts one."""
    seen = auth.execute(
        text("SELECT notify.device_seen(:a, :agent, :days)"),
        {"a": account_id, "agent": (agent or "")[:200] or None, "days": NEW_DEVICE_DAYS},
    ).scalar()
    return int(seen or 0) <= 1


def signed_in(s: Session, sender, account_id: uuid.UUID, agent: str | None, ip: str | None):
    """Tell the person who just signed in from a new device (locked category). Runs in the
    new session, so the person is governance.actor_party()."""

    def tell(s):
        party = s.execute(text("SELECT governance.actor_party()")).scalar()
        if party is None:
            return
        is_team = bool(
            s.execute(text("SELECT cardinality(governance.team_entities()) > 0")).scalar()
        )
        ns.emit(
            s,
            sender,
            kind="security.signed_in",
            recipients=[Recipient(party, ns.door_kind(s, party, is_team))],
            property_id=None,
            subject=("user_account", account_id),
            href="/account",
            device=_describe(agent),
            where=ip or "an unknown address",
            when=datetime.now(UTC).strftime("%-I:%M %p UTC"),
        )

    quietly(s, tell)


def _describe(agent: str | None) -> str:
    a = agent or ""
    browser = next(
        (b for b in ("Firefox", "Edg", "Chrome", "Safari") if b in a), "an unknown browser"
    )
    system = next(
        (o for o in ("iPhone", "iPad", "Android", "Mac", "Windows", "Linux") if o in a),
        "an unknown system",
    )
    return f"{browser.replace('Edg', 'Edge')} on {system}"
