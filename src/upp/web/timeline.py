"""One timeline for a household (decision 0030): everything that has happened with it, newest
first, from the records that hold it. Charges, payments and credits from the ledger; notices
(eviction steps, promises to pay); service requests and what happened on them; the lease
(signatures, moves, renewals, welcome moments); documents filed; and every recorded change
to the household's records, who made it and why; and every text, call and email, in either
direction, including the ones not sent and why (decision 0032); and survey answers and
the follow-ups they opened (decision 0039)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from upp.agreement.legal import OUTCOME_WORDS, REASON_WORDS, STAGE_WORDS
from upp.agreement.promise import promises as promises_for
from upp.comms.service import messages_for
from upp.comms.service import status_label as comm_label
from upp.receivables.methods import words as method_words
from upp.survey.service import OUTCOME_WORDS as SURVEY_OUTCOMES

KINDS = (
    ("all", "Everything"),
    ("money", "Money"),
    ("communication", "Communications"),
    ("notice", "Notices"),
    ("service", "Service"),
    ("survey", "Surveys"),
    ("lease", "Lease"),
    ("amenity", "Amenities"),
    ("document", "Documents"),
    ("change", "Changes"),
)
KIND_WORDS = dict(KINDS)

EVENT_WORDS = {
    "acknowledged": "Acknowledged",
    "responded": "Responded",
    "assigned": "Assigned",
    "update": "Update",
    "resolved": "Resolved",
    "reopened": "Reopened",
    "cancelled": "Cancelled",
    "arrived": "Arrived on site",
    "found": "Found on site",
    "parts": "Waiting on parts",
    "signed": "Resident signed off",
    "note_left": "Note left at the home",
}
MOVE_WORDS = {"move_in": "Moved in", "move_out": "Moved out", "notice": "Notice to vacate"}


def _who(actor):
    return "Demonstration setup" if actor == "demo" else actor


def _entry(at, kind, what, detail=None, href=None, amount=None, who=None, tz=None) -> dict:
    """A timeline entry. A date with no time of day sorts at the start of that day and shows
    its date only."""
    day_only = isinstance(at, date) and not isinstance(at, datetime)
    if day_only:
        stamp = datetime.combine(at, time.min, tzinfo=tz)
    elif at.tzinfo is None:
        stamp = at.replace(tzinfo=tz)
        day_only = at.time() == time.min
    else:
        stamp = at.astimezone(tz)
    return {
        "at": stamp,
        "day": stamp.date(),
        "day_only": day_only,
        "kind": kind,
        "what": what,
        "detail": detail,
        "href": href,
        "amount": amount,
        "who": _who(who),
    }


def timeline(d, prop: dict, agreement_id: uuid.UUID, today: date) -> list[dict]:
    from upp.web.team_detail import (
        documents_for,
        household_activity,
        openable,
        statement_lines,
    )

    tz = ZoneInfo(prop["time_zone"])
    out: list[dict] = []
    base = f"/team/residents/{agreement_id}"

    for line in statement_lines(d, agreement_id):
        amt = line["amount"]
        if line["method"]:
            what = f"Payment received · {method_words(line['method'])}"
        elif amt < 0:
            what = line["narration"] or "Credit"
        else:
            what = line["charge_what"] or line["narration"] or "Charge"
        out.append(
            _entry(
                line["at"],
                "money",
                what,
                f"Balance after {line['running']:,.2f}".replace("Balance after -", "Credit "),
                f"{base}/statement",
                amt,
                tz=tz,
            )
        )

    for m in d.rows("SELECT * FROM agreement.legal_matter WHERE agreement_id = :a", a=agreement_id):
        out.append(
            _entry(
                m["opened_at"],
                "notice",
                "Eviction matter opened",
                REASON_WORDS.get(m["reason"], m["reason"]),
                f"{base}#eviction",
                who=m["opened_by"],
                tz=tz,
            )
        )
        for st in d.rows(
            "SELECT * FROM agreement.legal_step WHERE matter_id = :m ORDER BY on_date",
            m=m["id"],
        ):
            out.append(
                _entry(
                    st["on_date"],
                    "notice",
                    f"Eviction · {STAGE_WORDS.get(st['stage'], st['stage'])}",
                    " · ".join(
                        x for x in ("Scheduled" if st["on_date"] > today else None, st["note"]) if x
                    )
                    or None,
                    f"{base}#eviction",
                    tz=tz,
                )
            )
        if m["closed_at"]:
            out.append(
                _entry(
                    m["closed_at"],
                    "notice",
                    "Eviction matter closed",
                    OUTCOME_WORDS.get(m["outcome"], m["outcome"]),
                    f"{base}#eviction",
                    tz=tz,
                )
            )

    for p in promises_for(d.session, [agreement_id], today):
        out.append(
            _entry(
                p["recorded_at"],
                "notice",
                f"Promise to pay ${p['amount']:,.2f} by {p['promised_on']:%b %-d}",
                (p["their_words"] or "") + (f" · {p['status'].capitalize()}"),
                f"{base}#balance",
                tz=tz,
            )
        )
        if p["withdrawn_at"]:
            out.append(
                _entry(p["withdrawn_at"], "notice", "Promise withdrawn", p["withdrawn_why"], tz=tz)
            )

    for i in d.rows(
        "SELECT id, summary, reported_at, channel::text AS channel, status::text AS status "
        "FROM service.service_issue WHERE agreement_id = :a",
        a=agreement_id,
    ):
        href = f"/team/requests/{i['id']}"
        out.append(
            _entry(
                i["reported_at"],
                "service",
                f"Request reported · {i['summary']}",
                f"By {i['channel'].replace('_', ' ')}",
                href,
                tz=tz,
            )
        )
        for e in d.rows(
            "SELECT kind, note, at FROM service.issue_event WHERE issue_id = :i ORDER BY at",
            i=i["id"],
        ):
            out.append(
                _entry(
                    e["at"],
                    "service",
                    f"{EVENT_WORDS.get(e['kind'], e['kind'].capitalize())} · {i['summary']}",
                    e["note"],
                    href,
                    tz=tz,
                )
            )

    lease = d.row(
        "SELECT reference, created_at, activated_at FROM agreement.agreement WHERE id = :a",
        a=agreement_id,
    )
    if lease and lease["activated_at"]:
        out.append(
            _entry(
                lease["activated_at"],
                "lease",
                f"Lease {lease['reference']} in force",
                None,
                f"{base}/lease",
                tz=tz,
            )
        )
    for s in d.rows(
        "SELECT sg.signed_at, sg.method, tv.version, concat_ws(' ', p.given_name, "
        "p.family_name) AS name FROM agreement.signature sg JOIN agreement.term_version tv "
        "ON tv.id = sg.term_version_id JOIN identity.party p ON p.id = sg.party_id "
        "WHERE tv.agreement_id = :a",
        a=agreement_id,
    ):
        out.append(
            _entry(
                s["signed_at"],
                "lease",
                f"Lease signed · version {s['version']}",
                f"{s['name']} · {s['method'].replace('_', ' ')}",
                f"{base}/lease",
                tz=tz,
            )
        )
    for mv in d.rows(
        "SELECT kind, occurs_on, note FROM agreement.move_event WHERE agreement_id = :a",
        a=agreement_id,
    ):
        out.append(
            _entry(
                mv["occurs_on"],
                "lease",
                MOVE_WORDS.get(mv["kind"], mv["kind"].replace("_", " ").capitalize()),
                mv["note"],
                f"{base}/lease",
                tz=tz,
            )
        )
    for r in d.rows(
        "SELECT offered_on, expires_on, decision, decided_on FROM agreement.renewal_offer "
        "WHERE agreement_id = :a AND offered_on IS NOT NULL",
        a=agreement_id,
    ):
        out.append(
            _entry(
                r["offered_on"],
                "lease",
                "Renewal offered",
                f"Expires {r['expires_on']:%b %-d, %Y}",
                f"{base}/lease",
                tz=tz,
            )
        )
        if r["decided_on"]:
            out.append(
                _entry(
                    r["decided_on"],
                    "lease",
                    f"Renewal {r['decision'] or 'decided'}",
                    None,
                    f"{base}/lease",
                    tz=tz,
                )
            )
    for w in d.rows(
        "SELECT moment, done_at, note FROM agreement.welcome_moment WHERE agreement_id = :a",
        a=agreement_id,
    ):
        out.append(
            _entry(
                w["done_at"],
                "lease",
                f"Welcome · {w['moment'].replace('_', ' ')}",
                w["note"],
                tz=tz,
            )
        )

    for doc in openable(d, documents_for(d, agreement_id)):
        out.append(
            _entry(
                doc["filed_at"],
                "document",
                f"Document filed · {doc['title']}",
                f"Under {doc['shortcode']}",
                f"/team/documents/{doc['id']}?back={base}/activity",
                tz=tz,
            )
        )

    for c in household_activity(d, prop, agreement_id, limit=None):
        out.append(
            {
                "at": c["at"],
                "day": c["day"],
                "day_only": False,
                "kind": "change",
                "what": c["what"],
                "detail": c["why"],
                "href": c["href"],
                "amount": None,
                "who": c["who"],
            }
        )

    for m in messages_for(d.session, agreement_id):
        verb = {"sms": "Text", "email": "Email", "voice": "Call"}[m["channel"]]
        towards = "to" if m["direction"] == "out" else "from"
        who_ = m["person"] or (m["from_value"] if m["direction"] == "in" else m["to_value"])
        what = f"{verb} {towards} {who_}" if who_ else verb
        if m["broadcast_id"]:
            what += " · broadcast"
        detail = " · ".join(
            x
            for x in (
                comm_label(m) if m["status"] != "received" else None,
                m["status_reason"] if m["status"] in ("suppressed", "failed") else None,
                ("“" + m["heard"][:140] + "”")
                if m.get("heard")
                else (m["subject"] + ": " if m["subject"] else "") + m["body"][:140],
            )
            if x
        )
        href = f"/team/broadcasts/{m['broadcast_id']}" if m["broadcast_id"] else f"{base}#messages"
        if m["channel"] == "voice" and (m.get("recording_id") or m.get("through_platform")):
            href = f"/team/calls/{m['id']}"
        if m.get("thread_id"):
            href = f"/team/inbox/{m['thread_id']}"
        out.append(
            _entry(m["created_at"], "communication", what, detail, href, who=m["created_by"], tz=tz)
        )

    for b in d.rows(
        "SELECT b.*, a.name AS amenity, a.unit, s.code AS unit_code FROM amenity.booking b "
        "JOIN amenity.amenity a ON a.id = b.amenity_id JOIN inventory.space s "
        "ON s.id = b.space_id WHERE b.agreement_id = :a",
        a=agreement_id,
    ):
        from upp.amenity.service import describe

        href = f"/team/amenities/bookings/{b['id']}"
        when = describe(dict(b), tz)["when"]
        verb = "Rented" if b["kind"] == "rental" else "Booked"
        out.append(
            _entry(
                b["booked_at"],
                "amenity",
                f"{verb} {b['amenity']}" + (f" {b['unit_code']}" if b["kind"] == "rental" else ""),
                " · ".join(
                    x
                    for x in (
                        when,
                        "in the portal" if b["channel"] == "portal" else None,
                        b["reference"],
                    )
                    if x
                ),
                href,
                who=b["booked_by"],
                tz=tz,
            )
        )
        if b["cancelled_at"]:
            out.append(
                _entry(
                    b["cancelled_at"],
                    "amenity",
                    f"Booking cancelled · {b['amenity']}",
                    b["cancel_why"],
                    href,
                    who=b["cancelled_by"],
                    tz=tz,
                )
            )
        if b["ended_on"]:
            out.append(
                _entry(
                    b["ended_on"], "amenity", f"Rental ended · {b['amenity']}", None, href, tz=tz
                )
            )
        if b["deposit_settled_at"] and b["deposit_status"] in ("returned", "kept", "part_kept"):
            out.append(
                _entry(
                    b["deposit_settled_at"],
                    "amenity",
                    {
                        "returned": "Deposit returned",
                        "kept": "Deposit kept",
                        "part_kept": f"Deposit settled · ${b['deposit_kept']:,.2f} kept",
                    }[b["deposit_status"]]
                    + f" · {b['amenity']}",
                    b["deposit_note"],
                    href,
                    tz=tz,
                )
            )

    # Survey answers and the follow-ups they opened (decision 0039).
    for r in d.rows(
        "SELECT r.id, r.submitted_at, s.name, s.kind, s.id AS survey_id, r.via, "
        "concat_ws(' ', p.given_name, p.family_name) "
        "AS person, (SELECT a.score FROM survey.answer a JOIN survey.question q ON q.id = "
        "a.question_id WHERE a.response_id = r.id AND q.kind = 'nps') AS nps, "
        "(SELECT string_agg(a.words, ' / ') FROM survey.answer a WHERE a.response_id = r.id "
        "AND a.words IS NOT NULL) AS words, (SELECT coalesce(a.choice, CASE WHEN a.yes "
        "THEN 'Yes' WHEN NOT a.yes THEN 'No' END) FROM survey.answer a "
        "WHERE a.response_id = r.id LIMIT 1) AS pick "
        "FROM survey.response r JOIN survey.survey s "
        "ON s.id = r.survey_id JOIN identity.party p ON p.id = r.party_id "
        "WHERE r.agreement_id = :a",
        a=agreement_id,
    ):
        if r["kind"] == "poll":
            by_text = " · by text reply" if r["via"] == "text" else ""
            out.append(
                _entry(
                    r["submitted_at"],
                    "survey",
                    f"Poll answered · {r['name']}",
                    f"{r['person']} · {r['pick']}{by_text}",
                    f"/team/polls/{r['survey_id']}",
                    tz=tz,
                )
            )
            continue
        detail = " · ".join(
            x
            for x in (
                f"Likely to recommend {r['nps']} of 10" if r["nps"] is not None else None,
                f"“{r['words'][:140]}”" if r["words"] else None,
            )
            if x
        )
        out.append(
            _entry(
                r["submitted_at"],
                "survey",
                f"Survey answered · {r['name']}",
                f"{r['person']}" + (f" · {detail}" if detail else ""),
                f"/team/survey-responses/{r['id']}",
                tz=tz,
            )
        )
    for f in d.rows(
        "SELECT f.response_id, f.kind, f.reason, f.created_at, f.closed_at, f.closed_by, "
        "f.outcome, f.note FROM survey.follow_up f WHERE f.agreement_id = :a",
        a=agreement_id,
    ):
        href = f"/team/survey-responses/{f['response_id']}"
        what = {"recovery": "Follow-up owed", "review_invite": "Ready to invite a review"}
        out.append(_entry(f["created_at"], "survey", what[f["kind"]], f["reason"], href, tz=tz))
        if f["closed_at"]:
            out.append(
                _entry(
                    f["closed_at"],
                    "survey",
                    f"Follow-up closed · {SURVEY_OUTCOMES.get(f['outcome'], f['outcome'])}",
                    f["note"],
                    href,
                    who=f["closed_by"],
                    tz=tz,
                )
            )

    out.sort(key=lambda e: e["at"], reverse=True)
    return out


def counts(entries: list[dict]) -> dict:
    c = {k: 0 for k, _ in KINDS}
    c["all"] = len(entries)
    for e in entries:
        c[e["kind"]] += 1
    return c
