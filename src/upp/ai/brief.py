"""The brief before an interaction (register A07, decision 0057).

D04 §03: the Resident Intelligence Dossier is consulted before every interaction. The brief
reads that household's own record (balance, the last payment, open requests and promises,
recent activity and the operational Dossier entries) and returns a few lines a team member
reads before a call or a visit, each line tied to the record it came from. It records
nothing about the person (D24 §11): it is read, not kept on the household.

Discretionary Dossier entries are left out: they were shared for a stated purpose, and a
brief is not that purpose (ruling held for the owner's veto)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

FEATURE = "A07"
ASK = (
    "Write at most five short lines for a team member about to speak with this household: "
    "what is open, what was promised, what changed lately, and anything they told us they "
    "want us to know. Most useful first."
)
RECENT_DAYS = 90


def gather(d, prop: dict, agreement_id: uuid.UUID, today: date) -> tuple[list, list[str]]:
    """The numbered facts for the brief, each with a link to where it lives, and the names
    the pseudonymizer must hide."""
    from upp.agreement.promise import promises as promises_for
    from upp.web.team import _agreement_or_404
    from upp.web.team_detail import household
    from upp.web.timeline import timeline

    a = _agreement_or_404(d, agreement_id)
    base = f"/team/residents/{agreement_id}"
    people = household(d, agreement_id)
    names = [p["name"] for p in people] + [
        p["preferred_name"] for p in people if p.get("preferred_name")
    ]
    for p in people:
        names += [x for x in p["name"].split() if len(x) > 2]
    facts: list[tuple[str, str | None]] = []

    bal = a["balance"]
    owed = f"${bal:,.2f} owed" if bal > 0 else "in credit" if bal < 0 else "paid in full"
    facts.append((f"Balance today: {owed}.", f"{base}/statement"))
    for r in d.rows(
        "SELECT i.summary, i.status, i.reported_at, c.response_late FROM service.service_issue i "
        "JOIN service.issue_clock c ON c.id = i.id WHERE i.agreement_id = :a "
        "AND i.status IN ('open', 'responded') ORDER BY i.reported_at DESC LIMIT 4",
        a=agreement_id,
    ):
        late = ", response late" if r["response_late"] else ""
        facts.append(
            (
                f"Open request since {r['reported_at']:%b %d}: {r['summary']} "
                f"({r['status']}{late}).",
                f"{base}#service",
            )
        )
    for pr in promises_for(d.session, [agreement_id], today)[:3]:
        if pr["status"] in ("open", "due", "broken"):
            words = {"open": "open", "due": "due today", "broken": "not kept"}[pr["status"]]
            facts.append(
                (
                    f"Promise to pay ${pr['amount']:,.2f} by {pr['promised_on']:%b %d} "
                    f"({words}; ${pr['paid_toward']:,.2f} paid toward it).",
                    f"{base}#promise",
                )
            )
    since = today - timedelta(days=RECENT_DAYS)
    shown = 0
    for e in timeline(d, prop, agreement_id, today):
        if e["day"] < since or shown >= 8:
            break
        if e["kind"] == "money" and not e["what"].startswith("Payment received"):
            continue
        detail = f" ({e['detail']})" if e.get("detail") else ""
        facts.append((f"{e['day']:%b %d}: {e['what']}{detail}.", e.get("href") or base))
        shown += 1
    for r in d.rows(
        "SELECT body, recorded_at FROM identity.dossier_entry WHERE party_id = ANY(:p) "
        "AND audience = 'resident' AND category = 'operational' AND inactivated_at IS NULL "
        "ORDER BY recorded_at DESC LIMIT 6",
        p=[p["id"] for p in people],
    ):
        facts.append((f"They told us ({r['recorded_at']:%b %d}): {r['body']}", f"{base}#people"))
    return facts, names
