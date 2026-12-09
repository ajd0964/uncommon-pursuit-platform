"""Reviews and online ratings (decision 0036).

Every property keeps the reviews written about it: by residents in the portal, and online
reviews the team brings in from public sites, each with its stars, words, date and where it
came from. The property's reply is recorded beside a review, once. Headline ratings on each
public site are kept as dated readings, so the trend stays.

Figures follow the platform's rule for small numbers: a resident rating is shown from
MIN_REVIEWS reviews in the last year, and an online rating counts while its reading is
fresh (FRESH_DAYS). Nothing is estimated.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text

SOURCES = (
    ("resident", "Resident"),
    ("google", "Google"),
    ("facebook", "Facebook"),
    ("yelp", "Yelp"),
    ("bbb", "Better Business Bureau"),
    ("other", "Other site"),
)
SOURCE_WORDS = dict(SOURCES)
PLATFORMS = tuple(s for s in SOURCES if s[0] != "resident")
PLATFORM_WORDS = dict(PLATFORMS)
SHOWS = (("all", "All"), ("waiting", "Awaiting reply"), ("low", "3 stars or fewer"))
MIN_REVIEWS = 5
FRESH_DAYS = 90
RESIDENT_GAP_DAYS = 30  # one review per person in this many days
LOW = 3


class ReviewRefused(ValueError):
    """A review, reply or rating the platform will not record, with the reason."""


def _q(conn, sql: str, **params):
    return conn.execute(text(sql), params)


def _clean(v: str | None, limit: int) -> str | None:
    v = (v or "").strip()
    return v[:limit] if v else None


def _stars(rating) -> int:
    try:
        n = int(rating)
    except (TypeError, ValueError):
        raise ReviewRefused("Please choose from one to five stars.") from None
    if not 1 <= n <= 5:
        raise ReviewRefused("Please choose from one to five stars.")
    return n


# Writing -------------------------------------------------------------------------------------


def add_online_review(
    conn,
    property_id: uuid.UUID,
    *,
    source: str,
    rating,
    reviewed_on: date,
    today: date,
    reviewer: str | None = None,
    title: str | None = None,
    body: str | None = None,
    link: str | None = None,
) -> uuid.UUID:
    """An online review brought in from a public site, as it appears there."""
    if source not in PLATFORM_WORDS:
        raise ReviewRefused("Please choose the site the review is on.")
    stars = _stars(rating)
    if reviewed_on > today:
        raise ReviewRefused("A review cannot be dated in the future.")
    link = _clean(link, 500)
    if link and not link.startswith("https://"):
        raise ReviewRefused("A link must begin with https://.")
    return _q(
        conn,
        "INSERT INTO reputation.review (property_id, source, rating, title, body, reviewer, "
        "link, reviewed_on) VALUES (:p, :s, :r, :t, :b, :w, :l, :d) RETURNING id",
        p=property_id,
        s=source,
        r=stars,
        t=_clean(title, 120),
        b=_clean(body, 4000),
        w=_clean(reviewer, 120),
        l=link,
        d=reviewed_on,
    ).scalar_one()


def last_resident_review(conn, party_id: uuid.UUID) -> dict | None:
    r = (
        _q(
            conn,
            "SELECT id, rating, title, body, reviewed_on, response, responded_at "
            "FROM reputation.review WHERE party_id = :me ORDER BY entered_at DESC LIMIT 1",
            me=party_id,
        )
        .mappings()
        .one_or_none()
    )
    return dict(r) if r else None


def resident_review(
    conn,
    *,
    property_id: uuid.UUID,
    agreement_id: uuid.UUID,
    party_id: uuid.UUID,
    rating,
    title: str | None,
    body: str | None,
    today: date,
) -> uuid.UUID:
    """A resident's own review of the community they live in."""
    stars = _stars(rating)
    last = last_resident_review(conn, party_id)
    if last and (today - last["reviewed_on"]).days < RESIDENT_GAP_DAYS:
        again = last["reviewed_on"] + timedelta(days=RESIDENT_GAP_DAYS)
        raise ReviewRefused(
            f"Thank you. You reviewed us recently; you can write another from "
            f"{again:%B} {again.day}."
        )
    return _q(
        conn,
        "INSERT INTO reputation.review (property_id, source, rating, title, body, party_id, "
        "agreement_id, reviewed_on) VALUES (:p, 'resident', :r, :t, :b, :me, :a, "
        "current_date) RETURNING id",
        p=property_id,
        r=stars,
        t=_clean(title, 120),
        b=_clean(body, 4000),
        me=party_id,
        a=agreement_id,
    ).scalar_one()


def reply(conn, property_id: uuid.UUID, review_id: uuid.UUID, words: str) -> None:
    words = _clean(words, 4000)
    if not words:
        raise ReviewRefused("A reply needs its words.")
    row = (
        _q(
            conn,
            "SELECT response FROM reputation.review WHERE id = :r AND property_id = :p",
            r=review_id,
            p=property_id,
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ReviewRefused("That review is not on this property's record.")
    if row["response"] is not None:
        raise ReviewRefused("This review already has a reply.")
    _q(
        conn,
        "UPDATE reputation.review SET response = :w, responded_at = clock_timestamp(), "
        "responded_by = governance.current_actor() WHERE id = :r",
        w=words,
        r=review_id,
    )


def record_rating(
    conn,
    property_id: uuid.UUID,
    *,
    platform: str,
    rating,
    review_count,
    observed_on: date,
    today: date,
    source_note: str | None = None,
) -> uuid.UUID:
    if platform not in PLATFORM_WORDS:
        raise ReviewRefused("Please choose the site.")
    try:
        rating = Decimal(str(rating)).quantize(Decimal("0.1"))
        review_count = int(review_count)
    except (ArithmeticError, ValueError, TypeError):
        raise ReviewRefused("The rating and the number of reviews must be numbers.") from None
    if not Decimal(1) <= rating <= Decimal(5):
        raise ReviewRefused("A site rating runs from 1.0 to 5.0.")
    if review_count < 0:
        raise ReviewRefused("The number of reviews cannot be below zero.")
    if observed_on > today:
        raise ReviewRefused("A reading cannot be dated in the future.")
    return _q(
        conn,
        "INSERT INTO reputation.platform_rating (property_id, platform, rating, review_count, "
        "observed_on, source_note) VALUES (:p, :pl, :r, :n, :d, :note) RETURNING id",
        p=property_id,
        pl=platform,
        r=rating,
        n=review_count,
        d=observed_on,
        note=_clean(source_note, 300),
    ).scalar_one()


# Reading -------------------------------------------------------------------------------------


REVIEWS_SQL = """
SELECT r.*, (SELECT s.code FROM agreement.agreement_space x JOIN inventory.space s
               ON s.id = x.space_id WHERE x.agreement_id = r.agreement_id
              ORDER BY s.code LIMIT 1) AS site
  FROM reputation.review r
 WHERE r.property_id = :p
   AND (:show = 'all' OR (:show = 'waiting' AND r.response IS NULL)
        OR (:show = 'low' AND r.rating <= :low))
 ORDER BY r.reviewed_on DESC, r.entered_at DESC
 LIMIT :n
"""


def reviews(conn, property_id: uuid.UUID, show: str = "all", limit: int = 50) -> list[dict]:
    show = show if show in dict(SHOWS) else "all"
    return [
        dict(r)
        for r in _q(conn, REVIEWS_SQL, p=property_id, show=show, low=LOW, n=limit).mappings()
    ]


def platform_ratings(conn, property_id: uuid.UUID, today: date) -> list[dict]:
    """The latest reading on each site, with the one before it for the change."""
    cutoff = today - timedelta(days=FRESH_DAYS)
    out = []
    for r in _q(
        conn,
        "SELECT DISTINCT ON (platform) platform, rating, review_count, observed_on, "
        "source_note, (SELECT p2.rating FROM reputation.platform_rating p2 "
        "  WHERE p2.property_id = p.property_id AND p2.platform = p.platform "
        "  AND (p2.observed_on, p2.entered_at) < (p.observed_on, p.entered_at) "
        "  ORDER BY p2.observed_on DESC, p2.entered_at DESC LIMIT 1) AS prior "
        "FROM reputation.platform_rating p WHERE property_id = :p "
        "ORDER BY platform, observed_on DESC, entered_at DESC",
        p=property_id,
    ).mappings():
        row = dict(r)
        row["fresh"] = row["observed_on"] >= cutoff
        row["change"] = (row["rating"] - row["prior"]) if row["prior"] is not None else None
        out.append(row)
    out.sort(key=lambda r: -r["review_count"])
    return out


def online_many(conn, property_ids: list[uuid.UUID], today: date) -> dict:
    """Each property's online rating: the review-weighted average of each site's latest
    fresh reading, with the review count and number of sites it rests on, for every property
    named in one query (decision 0070)."""
    cutoff = today - timedelta(days=FRESH_DAYS)
    sites: dict[uuid.UUID, list] = {pid: [] for pid in property_ids}
    for r in _q(
        conn,
        "SELECT DISTINCT ON (property_id, platform) property_id, rating, review_count, "
        "observed_on FROM reputation.platform_rating WHERE property_id = ANY(:p) "
        "ORDER BY property_id, platform, observed_on DESC, entered_at DESC",
        p=list(property_ids),
    ):
        if r.observed_on >= cutoff:
            sites.setdefault(r.property_id, []).append(r)
    out = {}
    for pid, rows in sites.items():
        count = sum(x.review_count for x in rows)
        online = sum(x.rating * x.review_count for x in rows) / count if count else None
        out[pid] = (online, count, len(rows))
    return out


def summary(conn, property_id: uuid.UUID, today: date) -> dict:
    year_ago = today - timedelta(days=365)
    r = (
        _q(
            conn,
            "SELECT count(*) FILTER (WHERE source = 'resident' AND reviewed_on > :y) AS res_n, "
            "avg(rating) FILTER (WHERE source = 'resident' AND reviewed_on > :y) AS res_avg, "
            "count(*) FILTER (WHERE response IS NULL) AS waiting, "
            "count(*) FILTER (WHERE response IS NULL AND rating <= :low) AS waiting_low, "
            "count(*) FILTER (WHERE reviewed_on > :q) AS last_90, "
            "count(*) AS total FROM reputation.review WHERE property_id = :p",
            p=property_id,
            y=year_ago,
            q=today - timedelta(days=90),
            low=LOW,
        )
        .mappings()
        .one()
    )
    stars = {
        s: n
        for s, n in _q(
            conn,
            "SELECT rating, count(*) FROM reputation.review WHERE property_id = :p GROUP BY rating",
            p=property_id,
        )
    }
    online, count, n_sites = online_many(conn, [property_id], today)[property_id]
    return {
        "resident_n": r["res_n"],
        "resident_avg": r["res_avg"] if r["res_n"] >= MIN_REVIEWS else None,
        "online": online,
        "online_count": count,
        "online_sites": n_sites,
        "waiting": r["waiting"],
        "waiting_low": r["waiting_low"],
        "last_90": r["last_90"],
        "total": r["total"],
        "stars": [(s, stars.get(s, 0)) for s in (5, 4, 3, 2, 1)],
    }
