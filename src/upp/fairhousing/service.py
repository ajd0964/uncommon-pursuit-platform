"""Fair housing records and checks (decision 0053).

The reasonable accommodation log, the household animal register, housing-for-older-persons
verification, annual training, the published screening criteria and the wording check
that every published text passes through. See migration 0047 for the rules the database
holds and upp.fairhousing.wording for the wording lists.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from upp.fairhousing import wording

KINDS = (
    ("accommodation", "A change in a rule, policy, practice or service"),
    ("modification", "A physical change to the home or a common area"),
    ("animal", "An assistance animal"),
)
KIND_WORDS = dict(KINDS)
CHANNELS = (
    ("in_person", "In person"),
    ("phone", "Phone call"),
    ("text", "Text message"),
    ("email", "Email"),
    ("letter", "Letter"),
    ("portal", "Resident portal"),
    ("other", "Some other way"),
)
CHANNEL_WORDS = dict(CHANNELS)
STATUS_WORDS = {
    "open": "Open",
    "granted": "Granted",
    "granted_alternative": "Granted another way",
    "denied": "Denied",
    "withdrawn": "Withdrawn",
}
# The only grounds on which a request may be denied (HUD/DOJ Joint Statement on Reasonable
# Accommodations, 2004, Q4, Q7, Q8; 42 U.S.C. 3604(f)(9)).
DENIAL_GROUNDS = (
    ("no_disability", "The person does not have a disability as the law defines it"),
    ("no_related_need", "No disability-related need for what was asked"),
    ("undue_burden", "An undue financial and administrative burden"),
    ("fundamental_alteration", "A fundamental alteration of the property's operations"),
    ("direct_threat", "A direct threat no accommodation can reduce, on individual evidence"),
)
DENIAL_WORDS = dict(DENIAL_GROUNDS)
STEPS = (
    ("counsel_told", "Principal and counsel told"),
    ("verification_requested", "Verification of need asked for"),
    ("verification_received", "Verification received"),
    ("interactive", "Talked it through with the person"),
    ("counsel_reviewed", "Counsel reviewed"),
    ("note", "Note"),
)
STEP_WORDS = dict(STEPS)
AGE_METHODS = (
    ("drivers_license", "Driver's license"),
    ("birth_certificate", "Birth certificate"),
    ("passport", "Passport"),
    ("immigration_card", "Immigration card"),
    ("military_id", "Military identification"),
    ("other_official_document", "Other official document with a date of birth"),
    ("signed_certification", "Signed certification by an adult in the home"),
)
AGE_METHOD_WORDS = dict(AGE_METHODS)
AGE_SHARE = Decimal("80")  # 24 CFR 100.305(a)
AGE_SURVEY_YEARS = 2  # 24 CFR 100.307(c)
TRAINING_MONTHS = 12  # D02: at hire and annually
LOOKBACK_YEARS = 7  # ruling held for Ara's veto (decision 0053)


class FairHousingRefused(ValueError):
    """Something the fair housing records will not take, in the team's words."""


class WordingHeld(ValueError):
    """Published words the wording check held. The message names each phrase and why."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def _clean(v, limit: int) -> str | None:
    v = " ".join((v or "").split()) if limit <= 300 else (v or "").strip()
    return v[:limit] if v else None


def _date(v, what: str, required: bool = True) -> date | None:
    if isinstance(v, date):
        return v
    v = (v or "").strip()
    if not v:
        if required:
            raise FairHousingRefused(f"Please give the date {what}.")
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise FairHousingRefused(f"Please give the date {what} as a date.") from None


def _money(v, what: str) -> Decimal:
    v = (str(v) if v is not None else "").replace("$", "").replace(",", "").strip()
    if not v:
        return Decimal("0")
    try:
        d = Decimal(v)
    except InvalidOperation:
        raise FairHousingRefused(f"Please give the {what} as an amount.") from None
    if d < 0:
        raise FairHousingRefused(f"The {what} cannot be negative.")
    return d


# Housing for older persons ----------------------------------------------------------------


def age_status(conn, property_id, today: date) -> dict:
    """Whether the community may hold itself out as 55 and over: it says so in its profile,
    it publishes the policy (24 CFR 100.306), at least 80% of occupied homes have a verified
    occupant 55 or over (100.305(a)), and every verification is under two years old
    (100.307(c))."""
    p = (
        _q(
            conn,
            "SELECT pp.age_qualified, fp.older_persons_policy_on, fp.poster_displayed_on "
            "FROM inventory.property_profile pp LEFT JOIN fairhousing.property_policy fp "
            "ON fp.property_id = pp.entity_id WHERE pp.entity_id = :p",
            p=property_id,
        )
        .mappings()
        .one_or_none()
    ) or {}
    since = today - timedelta(days=365 * AGE_SURVEY_YEARS)
    row = (
        _q(
            conn,
            """
            WITH homes AS (
                SELECT DISTINCT a.id FROM agreement.agreement a
                  JOIN agreement.agreement_space x ON x.agreement_id = a.id
                 WHERE a.property_id = :p AND a.status IN ('active', 'notice_given')),
            latest AS (
                SELECT DISTINCT ON (v.agreement_id) v.agreement_id, v.verified_on,
                       v.occupant_55_plus FROM fairhousing.age_verification v
                 WHERE v.property_id = :p ORDER BY v.agreement_id, v.verified_on DESC,
                       v.recorded_at DESC)
            SELECT (SELECT count(*) FROM homes) AS occupied,
                   count(*) FILTER (WHERE l.occupant_55_plus AND l.verified_on >= :since)
                       AS verified_55,
                   count(*) FILTER (WHERE l.verified_on >= :since) AS verified,
                   count(*) FILTER (WHERE l.verified_on < :since) AS stale,
                   min(l.verified_on) AS oldest
              FROM homes h LEFT JOIN latest l ON l.agreement_id = h.id
             WHERE l.agreement_id IS NOT NULL
            """,
            p=property_id,
            since=since,
        )
        .mappings()
        .one()
    )
    occupied = row["occupied"] or 0
    share = (Decimal(row["verified_55"]) * 100 / occupied) if occupied else None
    gaps = []
    if not p.get("age_qualified"):
        gaps.append("The community profile does not say 55 and over.")
    if p.get("older_persons_policy_on") is None:
        gaps.append("No published 55-and-over policy is on file (24 CFR 100.306).")
    if share is None or share < AGE_SHARE:
        gaps.append(
            "Fewer than 80% of occupied homes have a verified occupant 55 or over (24 CFR 100.305)."
        )
    if row["stale"]:
        gaps.append(
            f"{row['stale']} verification{'s are' if row['stale'] != 1 else ' is'} more than "
            "two years old (24 CFR 100.307)."
        )
    return {
        "claimed": bool(p.get("age_qualified")),
        "policy_on": p.get("older_persons_policy_on"),
        "poster_on": p.get("poster_displayed_on"),
        "occupied": occupied,
        "verified": row["verified"] or 0,
        "verified_55": row["verified_55"] or 0,
        "unverified": occupied - (row["verified"] or 0),
        "share": share,
        "oldest": row["oldest"],
        "survey_due": (row["oldest"] + timedelta(days=365 * AGE_SURVEY_YEARS))
        if row["oldest"]
        else None,
        "qualified": not gaps,
        "gaps": gaps,
    }


def record_age(conn, property_id, agreement_id, *, verified_on, method, occupant_55_plus):
    if method not in AGE_METHOD_WORDS:
        raise FairHousingRefused("Choose the document or certification that showed it.")
    on = _date(verified_on, "it was verified")
    if _household(conn, property_id, agreement_id) is None:
        raise FairHousingRefused("Choose a household living at this community.")
    _q(
        conn,
        "INSERT INTO fairhousing.age_verification (property_id, agreement_id, verified_on, "
        "method, occupant_55_plus) VALUES (:p, :a, :d, :m, :o)",
        p=property_id,
        a=agreement_id,
        d=on,
        m=method,
        o=bool(occupant_55_plus),
    )


def save_policy(conn, property_id, *, older_persons_policy_on, poster_displayed_on, note):
    _q(
        conn,
        "INSERT INTO fairhousing.property_policy (property_id, older_persons_policy_on, "
        "older_persons_policy_note, poster_displayed_on) VALUES (:p, :o, :n, :d) "
        "ON CONFLICT (property_id) DO UPDATE SET older_persons_policy_on = EXCLUDED."
        "older_persons_policy_on, older_persons_policy_note = EXCLUDED."
        "older_persons_policy_note, poster_displayed_on = EXCLUDED.poster_displayed_on, "
        "updated_at = clock_timestamp(), updated_by = governance.current_actor()",
        p=property_id,
        o=_date(older_persons_policy_on, "the policy was published", required=False),
        n=_clean(note, 600),
        d=_date(poster_displayed_on, "the poster went up", required=False),
    )


# The wording check -------------------------------------------------------------------------


def guard(conn, property_id, surface: str, *texts, today: date | None = None) -> list:
    """Read the words before they are published. Held words raise WordingHeld and are
    logged; flagged words are logged and returned. Nothing is logged for clean words."""
    words = "\n".join(t for t in texts if t and t.strip())
    if not words.strip():
        return []
    qualified = False
    norm = wording._norm(words)
    if any(r.age_qualified_ok and r.pattern.search(norm) for r in wording.RULES):
        qualified = age_status(conn, property_id, today or date.today())["qualified"]
    found = wording.check(words, age_qualified=qualified)
    if not found:
        return []
    outcome = wording.HELD if wording.held(found) else wording.FLAGGED
    _q(
        conn,
        "INSERT INTO fairhousing.wording_check (property_id, surface, outcome, excerpt, "
        "findings) VALUES (:p, :s, :o, :e, CAST(:f AS jsonb))",
        p=property_id,
        s=surface,
        o=outcome,
        e=words[:4000],
        f=json.dumps([f.as_dict() for f in found]),
    )
    if outcome == wording.HELD:
        raise WordingHeld(wording.explain(found))
    return found


def floor(*texts) -> None:
    """The check every sender applies whatever screen it was called from: held words raise
    WordingHeld. It does not log (the console's guard does, before the send) and it leaves
    age-qualified wording to the guard, which knows whether the community is verified."""
    found = wording.held(wording.check("\n".join(t for t in texts if t), age_qualified=True))
    if found:
        raise WordingHeld(wording.explain(found))


def refuse_protected_field(name: str) -> None:
    """For any screen that lets the team define a field on a person or household: a field
    that records a protected characteristic or a stand-in for one is refused (D04: captured
    only as the resident shares it, never as a basis for treatment)."""
    if wording.protected_field(name):
        raise FairHousingRefused(
            f"A field named “{name}” would record a characteristic fair housing law "
            "protects, or a stand-in for one. The platform keeps none of these on a person "
            "or household."
        )


# The accommodation log ---------------------------------------------------------------------


def _household(conn, property_id, agreement_id) -> dict | None:
    if agreement_id is None:
        return None
    return (
        _q(
            conn,
            "SELECT a.id, a.property_id FROM agreement.agreement a WHERE a.id = :a "
            "AND a.property_id = :p",
            a=agreement_id,
            p=property_id,
        )
        .mappings()
        .one_or_none()
    )


def households(conn, property_id) -> list[dict]:
    """Households living at the community, for the forms: site and names."""
    return [
        dict(r)
        for r in _q(
            conn,
            """
            SELECT a.id, min(s.code) AS site,
                   string_agg(DISTINCT concat_ws(' ', p.given_name, p.family_name), ' & ')
                       AS names,
                   (array_agg(ap.party_id ORDER BY ap.party_id))[1] AS party_id
              FROM agreement.agreement a
              JOIN agreement.agreement_space x ON x.agreement_id = a.id
              JOIN inventory.space s ON s.id = x.space_id
              LEFT JOIN agreement.agreement_party ap ON ap.agreement_id = a.id
                   AND ap.role = 'lessee' AND ap.valid @> current_date
              LEFT JOIN identity.party p ON p.id = ap.party_id
             WHERE a.property_id = :p AND a.status IN ('active', 'notice_given',
                   'pending_signature')
             GROUP BY a.id ORDER BY min(s.code)
            """,
            p=property_id,
        ).mappings()
    ]


def record_request(
    conn,
    property_id,
    *,
    kind: str,
    asked: str,
    channel: str,
    agreement_id=None,
    party_id=None,
    requester_name: str | None = None,
    received_at: datetime | None = None,
) -> uuid.UUID:
    """A request as it was made, in any form (Joint Statement Q12): written down at once,
    put in front of the Principal and counsel, with its response date."""
    if kind not in KIND_WORDS:
        raise FairHousingRefused("Choose what kind of request it is.")
    if channel not in CHANNEL_WORDS:
        raise FairHousingRefused("Choose how the request was made.")
    asked = _clean(asked, 2000)
    if not asked:
        raise FairHousingRefused("Write down what was asked, in the person's own words.")
    name = _clean(requester_name, 120)
    if agreement_id:
        if _household(conn, property_id, agreement_id) is None:
            raise FairHousingRefused("Choose a household at this community.")
        if party_id is None:
            party_id = _q(
                conn,
                "SELECT party_id FROM agreement.agreement_party WHERE agreement_id = :a "
                "AND role = 'lessee' AND valid @> current_date ORDER BY party_id LIMIT 1",
                a=agreement_id,
            ).scalar()
    if party_id is None and not name:
        raise FairHousingRefused("Choose the household, or write the person's name.")
    rid = _q(
        conn,
        "INSERT INTO fairhousing.request (property_id, agreement_id, party_id, "
        "requester_name, kind, asked, channel, received_at, due_on) VALUES (:p, :a, :party, "
        ":n, :k, :q, :c, coalesce(:at, clock_timestamp()), current_date) RETURNING id",
        p=property_id,
        a=agreement_id,
        party=party_id,
        n=name if party_id is None else None,
        k=kind,
        q=asked,
        c=channel,
        at=received_at,
    ).scalar_one()
    _q(
        conn,
        "INSERT INTO fairhousing.request_event (request_id, kind, body) VALUES (:r, "
        "'received', :b)",
        r=rid,
        b=f"Received by {CHANNEL_WORDS[channel].lower()}. On the Principal's list for a "
        "decision with counsel.",
    )
    return rid


def resident_request(conn, party_id, home: dict, *, kind: str, asked: str) -> uuid.UUID:
    """A resident's own request from the portal."""
    if kind not in KIND_WORDS:
        raise FairHousingRefused("Choose what you are asking for.")
    asked = _clean(asked, 2000)
    if not asked:
        raise FairHousingRefused("Tell us what would help, in your own words.")
    rid = _q(
        conn,
        "INSERT INTO fairhousing.request (property_id, agreement_id, party_id, kind, asked, "
        "channel, due_on) VALUES (:p, :a, :party, :k, :q, 'portal', current_date) "
        "RETURNING id",
        p=home["property_id"],
        a=home["agreement_id"],
        party=party_id,
        k=kind,
        q=asked,
    ).scalar_one()
    _q(
        conn,
        "INSERT INTO fairhousing.request_event (request_id, kind, body) VALUES (:r, "
        "'received', 'Received through the resident portal.')",
        r=rid,
    )
    return rid


def requests(conn, property_ids, today: date, open_only: bool = False) -> list[dict]:
    rows = _q(
        conn,
        """
        SELECT r.*, coalesce(concat_ws(' ', p.given_name, p.family_name), r.requester_name)
                   AS person,
               (SELECT min(s.code) FROM agreement.agreement_space x JOIN inventory.space s
                 ON s.id = x.space_id WHERE x.agreement_id = r.agreement_id) AS site
          FROM fairhousing.request r LEFT JOIN identity.party p ON p.id = r.party_id
         WHERE r.property_id = ANY(:p) AND (NOT :o OR r.status = 'open')
         ORDER BY r.status <> 'open', r.due_on, r.received_at DESC LIMIT 200
        """,
        p=list(property_ids),
        o=open_only,
    ).mappings()
    out = []
    for r in rows:
        r = dict(r)
        r["overdue"] = r["status"] == "open" and r["due_on"] < today
        r["days_left"] = (r["due_on"] - today).days if r["status"] == "open" else None
        out.append(r)
    return out


def request(conn, request_id, property_id) -> dict | None:
    rows = [r for r in requests(conn, [property_id], date.today()) if r["id"] == request_id]
    if rows:
        return rows[0]
    row = (
        _q(
            conn,
            "SELECT r.*, coalesce(concat_ws(' ', p.given_name, p.family_name), "
            "r.requester_name) AS person, NULL AS site FROM fairhousing.request r "
            "LEFT JOIN identity.party p ON p.id = r.party_id WHERE r.id = :r "
            "AND r.property_id = :p",
            r=request_id,
            p=property_id,
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    r = dict(row)
    r["overdue"], r["days_left"] = False, None
    return r


def events(conn, request_id) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT kind, body, at, by_actor FROM fairhousing.request_event "
            "WHERE request_id = :r ORDER BY at",
            r=request_id,
        ).mappings()
    ]


def my_requests(conn, party_id) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT id, kind, asked, received_at, due_on, status, decision FROM "
            "fairhousing.request WHERE party_id = :p ORDER BY received_at DESC LIMIT 20",
            p=party_id,
        ).mappings()
    ]


def step(conn, request_id, property_id, kind: str, *, on=None, body: str | None = None):
    """A step on an open request: counsel told, verification asked for or received, the
    interactive discussion, counsel's review, or a note. Never a diagnosis (D04)."""
    if kind not in STEP_WORDS:
        raise FairHousingRefused("Choose the step.")
    r = request(conn, request_id, property_id)
    if r is None:
        raise FairHousingRefused("No such request at this community.")
    if r["status"] != "open":
        raise FairHousingRefused("This request is decided. Open a new one for anything new.")
    body = _clean(body, 2000)
    if kind == "note" and not body:
        raise FairHousingRefused("Write the note.")
    when = _date(on, "of this step", required=False) or date.today()
    column = {
        "counsel_told": "counsel_told_on",
        "interactive": "interactive_on",
        "counsel_reviewed": "counsel_reviewed_on",
    }.get(kind)
    if column:
        _q(conn, f"UPDATE fairhousing.request SET {column} = :d WHERE id = :r", d=when,
           r=request_id)  # fmt: skip
    if kind in ("verification_requested", "verification_received"):
        _q(
            conn,
            "UPDATE fairhousing.request SET verification = :v WHERE id = :r",
            v=kind.split("_")[1],
            r=request_id,
        )
    _q(
        conn,
        "INSERT INTO fairhousing.request_event (request_id, kind, body) VALUES (:r, :k, :b)",
        r=request_id,
        k=kind,
        b=body or (f"{STEP_WORDS[kind]} on {when:%-d %B %Y}." if kind != "note" else None),
    )


def decide(conn, request_id, property_id, *, status: str, decision: str, denial_ground=None):
    """The Principal's decision (D02). A denial names a lawful ground, explains it, and
    follows the interactive discussion and counsel's review; another way of meeting the need
    follows the discussion (Joint Statement Q7)."""
    if status not in ("granted", "granted_alternative", "denied", "withdrawn"):
        raise FairHousingRefused("Choose the decision.")
    r = request(conn, request_id, property_id)
    if r is None:
        raise FairHousingRefused("No such request at this community.")
    if r["status"] != "open":
        raise FairHousingRefused("This request is already decided.")
    decision = _clean(decision, 2000)
    if status != "withdrawn" and not decision:
        raise FairHousingRefused("Write the decision as the person will read it.")
    ground = None
    if status == "denied":
        ground = denial_ground if denial_ground in DENIAL_WORDS else None
        if ground is None:
            raise FairHousingRefused("A denial names one of the lawful grounds.")
        if r["interactive_on"] is None:
            raise FairHousingRefused(
                "Talk it through with the person first, and look for another way to meet the "
                "need (Joint Statement Q7)."
            )
        if r["counsel_reviewed_on"] is None:
            raise FairHousingRefused("Counsel reviews every denial before it is made.")
        if len(decision) < 40:
            raise FairHousingRefused("Explain the denial in full, in plain words.")
    if status == "granted_alternative" and r["interactive_on"] is None:
        raise FairHousingRefused("Meeting the need another way follows a talk with the person.")
    _q(
        conn,
        "UPDATE fairhousing.request SET status = :s, decision = :d, denial_ground = :g, "
        "decided_at = clock_timestamp(), decided_by = coalesce(governance.current_actor(), "
        "current_user) "
        "WHERE id = :r",
        s=status,
        d=decision,
        g=ground,
        r=request_id,
    )
    _q(
        conn,
        "INSERT INTO fairhousing.request_event (request_id, kind, body) VALUES (:r, 'decided', :b)",
        r=request_id,
        b=f"{STATUS_WORDS[status]}." + (f" {decision}" if decision else ""),
    )


# Animals ------------------------------------------------------------------------------------


def animals(conn, property_id) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            """
            SELECT an.*, (SELECT min(s.code) FROM agreement.agreement_space x
                    JOIN inventory.space s ON s.id = x.space_id
                    WHERE x.agreement_id = an.agreement_id) AS site
              FROM fairhousing.animal an WHERE an.property_id = :p AND an.retired_at IS NULL
             ORDER BY 2, an.name
            """,
            p=property_id,
        ).mappings()
    ]


def add_animal(conn, property_id, agreement_id, *, name, species, description=None,
               kind="pet", request_id=None, monthly_fee=None, one_time_fee=None,
               deposit=None) -> uuid.UUID:  # fmt: skip
    """An animal in a household. A pet carries the property's pet terms; an assistance
    animal stands on its granted request and carries none (D17, D22)."""
    if kind not in ("pet", "assistance"):
        raise FairHousingRefused("Choose pet or assistance animal.")
    if _household(conn, property_id, agreement_id) is None:
        raise FairHousingRefused("Choose a household at this community.")
    name, species = _clean(name, 80), _clean(species, 60)
    if not name or not species:
        raise FairHousingRefused("Give the animal's name and what kind of animal it is.")
    fees = [_money(v, w) for v, w in ((monthly_fee, "monthly pet rent"),
            (one_time_fee, "one-time pet fee"), (deposit, "pet deposit"))]  # fmt: skip
    if kind == "assistance":
        if any(fees):
            raise FairHousingRefused(
                "An assistance animal carries no pet rent, fee or deposit (D17; D22)."
            )
        if request_id is None:
            raise FairHousingRefused("An assistance animal stands on its granted request.")
        ok = _q(
            conn,
            "SELECT 1 FROM fairhousing.request WHERE id = :r AND property_id = :p AND "
            "kind = 'animal' AND status IN ('granted', 'granted_alternative')",
            r=request_id,
            p=property_id,
        ).first()
        if not ok:
            raise FairHousingRefused("An assistance animal stands on a granted request for it.")
    return _q(
        conn,
        "INSERT INTO fairhousing.animal (property_id, agreement_id, name, species, "
        "description, kind, request_id, monthly_fee, one_time_fee, deposit) VALUES (:p, :a, "
        ":n, :s, :d, :k, :r, :m, :o, :dep) RETURNING id",
        p=property_id,
        a=agreement_id,
        n=name,
        s=species,
        d=_clean(description, 300),
        k=kind,
        r=request_id if kind == "assistance" else None,
        m=fees[0],
        o=fees[1],
        dep=fees[2],
    ).scalar_one()


def retire_animal(conn, property_id, animal_id) -> None:
    n = _q(
        conn,
        "UPDATE fairhousing.animal SET retired_at = clock_timestamp() WHERE id = :a "
        "AND property_id = :p AND retired_at IS NULL",
        a=animal_id,
        p=property_id,
    ).rowcount
    if not n:
        raise FairHousingRefused("No such animal on this community's register.")


# Training -----------------------------------------------------------------------------------


def record_training(conn, property_id, party_id, *, completed_on, provider) -> None:
    on = _date(completed_on, "the training was completed")
    provider = _clean(provider, 120)
    if not provider:
        raise FairHousingRefused("Name who gave the training.")
    if on > date.today():
        raise FairHousingRefused("Training is recorded once it is complete.")
    member = _q(
        conn,
        "SELECT 1 FROM identity.party_role WHERE party_id = :m AND entity_id = :p "
        "AND role = 'team_member' AND valid @> now()",
        m=party_id,
        p=property_id,
    ).first()
    if not member:
        raise FairHousingRefused("Choose a team member at this community.")
    _q(
        conn,
        "INSERT INTO fairhousing.training (property_id, party_id, completed_on, provider) "
        "VALUES (:p, :m, :d, :v)",
        p=property_id,
        m=party_id,
        d=on,
        v=provider,
    )


def training_status(conn, property_id, today: date) -> list[dict]:
    """Every team member at the community, with their last fair housing training and
    whether it is within the year (D02; S-17 Annual Training Confirmation)."""
    rows = _q(
        conn,
        """
        SELECT p.id, concat_ws(' ', p.given_name, p.family_name) AS name,
               lower(r.valid) AS since,
               (SELECT max(t.completed_on) FROM fairhousing.training t
                 WHERE t.party_id = p.id) AS last_on
          FROM identity.party_role r JOIN identity.party p ON p.id = r.party_id
         WHERE r.entity_id = :p AND r.role = 'team_member' AND r.valid @> now()
         ORDER BY 2
        """,
        p=property_id,
    ).mappings()
    out = []
    for r in rows:
        r = dict(r)
        since = r["since"].date() if isinstance(r["since"], datetime) else r["since"]
        # At hire, then within each year (D02).
        r["due_on"] = r["last_on"] + timedelta(days=365) if r["last_on"] else since
        r["current"] = r["last_on"] is not None and r["due_on"] >= today
        out.append(r)
    return out


# Screening criteria -------------------------------------------------------------------------


def current_criteria(conn, property_id, today: date) -> dict | None:
    row = (
        _q(
            conn,
            "SELECT * FROM fairhousing.screening_criteria WHERE property_id = :p "
            "AND effective_on <= :t ORDER BY effective_on DESC LIMIT 1",
            p=property_id,
            t=today,
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


def criteria_history(conn, property_id) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT * FROM fairhousing.screening_criteria WHERE property_id = :p "
            "ORDER BY effective_on DESC",
            p=property_id,
        ).mappings()
    ]


def publish_criteria(conn, property_id, form: dict, today: date) -> uuid.UUID:
    """A new version of the written criteria, applied to every applicant from its date (D02
    Application Screening). The words pass the wording check; criminal history counts
    convictions only, never arrests, inside a look-back period; occupancy is at least two
    per bedroom; an income test counts every lawful source and applies a voucher's or
    subsidy's share only to the resident's portion (MCL 37.2502(3)(f))."""
    effective = _date(form.get("effective_on"), "the criteria take effect")
    if effective < today:
        raise FairHousingRefused("Criteria take effect today or later; past versions stand.")
    rules = {k: (form.get(k) or "").strip() for k in ("income_rule", "credit_rule",
             "rental_history_rule", "criminal_rule")}  # fmt: skip
    if not all(rules.values()):
        raise FairHousingRefused("Write each rule: income, credit, rental history and criminal.")
    if any(len(v) > 1500 for v in rules.values()):
        raise FairHousingRefused("Keep each rule to 1,500 characters.")
    if "arrest" in rules["criminal_rule"].lower():
        raise FairHousingRefused(
            "Criminal history counts convictions only. An arrest is not a conviction and is "
            "never a reason to deny."
        )
    try:
        multiple = Decimal(form["income_multiple"]) if form.get("income_multiple") else None
        lookback = int(form.get("criminal_lookback_years") or LOOKBACK_YEARS)
        per_bedroom = int(form.get("occupancy_per_bedroom") or 2)
    except (InvalidOperation, ValueError):
        raise FairHousingRefused(
            "Use numbers for the income multiple, look-back and occupancy."
        ) from None
    if multiple is not None and not Decimal("1") <= multiple <= Decimal("4"):
        raise FairHousingRefused("An income multiple is between 1 and 4 times the rent.")
    if not 1 <= lookback <= 10:
        raise FairHousingRefused("The criminal look-back is between 1 and 10 years.")
    if per_bedroom < 2:
        raise FairHousingRefused(
            "Occupancy is at least two people per bedroom; a tighter limit shuts out families."
        )
    fee = _money(form.get("application_fee"), "application fee") if form.get(
        "application_fee") else None  # fmt: skip
    guard(conn, property_id, "criteria", *rules.values(), today=today)
    try:
        return _q(
            conn,
            "INSERT INTO fairhousing.screening_criteria (property_id, effective_on, "
            "income_multiple, income_rule, credit_rule, rental_history_rule, criminal_rule, "
            "criminal_lookback_years, occupancy_per_bedroom, application_fee, "
            "counsel_reviewed_on) VALUES (:p, :e, :m, :i, :c, :r, :k, :l, :o, :f, :cr) "
            "RETURNING id",
            p=property_id,
            e=effective,
            m=multiple,
            i=rules["income_rule"],
            c=rules["credit_rule"],
            r=rules["rental_history_rule"],
            k=rules["criminal_rule"],
            l=lookback,
            o=per_bedroom,
            f=fee,
            cr=_date(form.get("counsel_reviewed_on"), "counsel reviewed", required=False),
        ).scalar_one()
    except Exception as e:  # the one unique key: a version already starts that day
        if "screening_criteria_property_id_effective_on_key" in str(e):
            raise FairHousingRefused("A version already takes effect that day.") from None
        raise


def income_qualifies(*, rent, monthly_income, subsidy=0, multiple) -> bool:
    """Whether a household meets an income multiple. Every lawful source counts as income;
    where a voucher or subsidy pays part of the rent, the multiple applies only to the
    resident's share (MCL 37.2502(3)(f))."""
    rent, income, paid = (Decimal(str(v or 0)) for v in (rent, monthly_income, subsidy))
    share = max(rent - paid, Decimal("0"))
    return income >= share * Decimal(str(multiple))


# The screen ---------------------------------------------------------------------------------


def wording_log(conn, property_id, limit: int = 40) -> list[dict]:
    return [
        dict(r)
        for r in _q(
            conn,
            "SELECT surface, outcome, excerpt, findings, checked_at, checked_by FROM "
            "fairhousing.wording_check WHERE property_id = :p ORDER BY checked_at DESC "
            "LIMIT :n",
            p=property_id,
            n=limit,
        ).mappings()
    ]


# Protected class registry (decision 0056) -----------------------------------------------------

PLACE_LEVELS = ("county", "municipal")
_PLACE = re.compile(r"^US-[A-Z]{2}/\S.{0,118}$")


def places(conn, property_id) -> dict:
    """The county and municipality the property sits in, as recorded."""
    rows = conn.execute(
        text("SELECT level, place FROM fairhousing.property_place WHERE property_id = :p"),
        {"p": property_id},
    ).all()
    return {r.level: r.place for r in rows}


def set_place(conn, property_id, level: str, place: str | None) -> None:
    """Record (or clear) the county or municipality, written as `US-MI/Kent County` or
    `US-MI/City of Grand Rapids`. The state must be the property's own."""
    if level not in PLACE_LEVELS:
        raise FairHousingRefused("Choose county or municipality.")
    place = (place or "").strip()
    if not place:
        conn.execute(
            text("DELETE FROM fairhousing.property_place WHERE property_id = :p AND level = :l"),
            {"p": property_id, "l": level},
        )
        return
    state = conn.execute(
        text("SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p"),
        {"p": property_id},
    ).scalar()
    if not _PLACE.match(place) or not state or not place.startswith(state + "/"):
        raise FairHousingRefused(
            f"Write the place as {state or 'US-MI'}/ followed by its name, such as "
            f"{state or 'US-MI'}/City of Grand Rapids."
        )
    conn.execute(
        text(
            "INSERT INTO fairhousing.property_place (property_id, level, place) "
            "VALUES (:p, :l, :pl) ON CONFLICT (property_id, level) DO UPDATE "
            "SET place = EXCLUDED.place, recorded_at = clock_timestamp(), "
            "recorded_by = governance.current_actor()"
        ),
        {"p": property_id, "l": level, "pl": place},
    )


def protections(conn, property_id, today: date) -> dict:
    """The property's Protected Class Registry (D17 S-17): the federal baseline, its state's
    additions and any county or municipal ordinance, each with its source. `gaps` names
    what is missing: an unrecorded county or municipality, or a place with nothing
    researched yet."""
    state = conn.execute(
        text("SELECT jurisdiction FROM inventory.property_profile WHERE entity_id = :p"),
        {"p": property_id},
    ).scalar()
    where = places(conn, property_id)
    wanted = ["US"] + ([state] if state else []) + [where[k] for k in PLACE_LEVELS if k in where]
    rows = [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT place, level, protected_class, applies_when, source_citation, "
                "source_url, verified_on, confidence, counsel_review "
                "FROM fairhousing.protected_class WHERE place = ANY(:w) AND effective @> :d "
                "ORDER BY array_position(ARRAY['federal','state','county','municipal'], level), "
                "protected_class"
            ),
            {"w": wanted, "d": today},
        ).mappings()
    ]
    reviews = {
        r["place"]: dict(r)
        for r in conn.execute(
            text(
                "SELECT DISTINCT ON (place) place, reviewed_on, result, note, counsel_review "
                "FROM fairhousing.place_review WHERE place = ANY(:w) "
                "ORDER BY place, reviewed_on DESC, recorded_at DESC"
            ),
            {"w": wanted},
        ).mappings()
    }
    gaps, found = [], []
    for level, label in (("county", "county"), ("municipal", "city, village or township")):
        if level not in where:
            gaps.append(f"The {label} is not recorded, so any local ordinance is not applied.")
        elif not any(r["place"] == where[level] for r in rows):
            name = where[level].split("/", 1)[1]
            review = reviews.get(where[level])
            if review is None:
                gaps.append(f"{name} has not been searched for local ordinances yet.")
            elif review["result"] == "none_found":
                found.append(f"{name}: no local ordinance found (searched "
                             f"{review['reviewed_on']:%B} {review['reviewed_on'].day}, "
                             f"{review['reviewed_on'].year}).")  # fmt: skip
    for p in [where[k] for k in PLACE_LEVELS if k in where]:
        if reviews.get(p, {}).get("note"):
            found.append(f"{p.split('/', 1)[1]}: {reviews[p]['note']}")
    return {"rows": rows, "places": where, "state": state, "gaps": gaps, "found": found,
            "pending": sum(1 for r in rows if r["counsel_review"] == "pending")}  # fmt: skip
