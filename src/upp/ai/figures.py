"""Governed figures for the copilot's questions (register A49, decision 0059).

The copilot never writes its own query. It answers from a fixed set of figures the platform
already shows on its screens, computed now for the communities in the asker's scope, each
with the screen it comes from. A question those figures cannot answer gets no line, since
an uncited line is dropped (decision 0058)."""

from __future__ import annotations

from upp.web.team import nav_counts, properties

FEATURE = "A49"

# nav count key, words, the screen that shows it
COUNTS: tuple[tuple[str, str, str], ...] = (
    ("residents", "Households with a current lease", "/team/residents"),
    ("sites", "Sites in service", "/team/sites"),
    ("homes", "Homes placed on sites", "/team/sites"),
    ("owing", "Households owing a balance", "/team/balances"),
    ("requests", "Service requests open or responded, not yet resolved", "/team/requests"),
    ("pm_overdue", "Preventive maintenance visits overdue", "/team/maintenance"),
    ("packages", "Packages waiting at the front desk", "/team/front-desk"),
    ("ap_waiting", "Vendor invoices received and waiting for approval", "/team/payables"),
    ("close_waiting", "Month-end close tasks prepared and waiting for sign-off", "/team/close"),
    ("accommodations", "Accommodation requests open", "/team/fair-housing"),
    ("follow_ups", "Survey recovery follow-ups open", "/team/surveys"),
    ("polls", "Polls open", "/team/polls"),
    ("ai_drafts", "AI drafts waiting for a decision", "/team/ai"),
    ("vendors", "Active vendors", "/team/vendors"),
    ("equipment", "Equipment in service", "/team/assets"),
    ("amenities", "Amenities", "/team/amenities"),
)

EXTRA_SQL = """
SELECT
  (SELECT coalesce(sum(b), 0) FROM (SELECT sum(signed_amount) AS b FROM ledger.journal_line
      WHERE account_type = 'RECEIVABLE' AND property_id = ANY(:p) AND agreement_id IS NOT NULL
      GROUP BY agreement_id HAVING sum(signed_amount) > 0) x) AS owed_total,
  (SELECT count(*) FROM service.service_issue i JOIN service.issue_clock c ON c.id = i.id
      WHERE i.property_id = ANY(:p) AND i.status IN ('open', 'responded')
      AND c.response_late) AS late
"""


def governed(d) -> list[tuple[str, str]]:
    """Every governed figure for the asker's scope, as (fact, screen)."""
    nc = nav_counts(d)
    extra = dict(d.row(EXTRA_SQL, p=d.team_properties) or {})
    names = [p["name"] for p in properties(d)]
    scope = ", ".join(names) if len(names) <= 3 else f"{len(names)} communities"
    facts = [(f"Scope of these figures: {scope}, as of now.", "/team/portfolio")]
    facts.append(
        (
            f"Balance owed by households, in total: ${extra.get('owed_total', 0):,.2f}.",
            "/team/balances",
        )
    )
    facts.append(
        (
            f"Open service requests past their response clock: {extra.get('late', 0)}.",
            "/team/requests",
        )
    )
    for key, words, href in COUNTS:
        if key in nc and nc[key] is not None:
            facts.append((f"{words}: {nc[key]:,}.", href))
    return facts
