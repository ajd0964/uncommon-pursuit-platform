"""The comparison selector on KPI tiles (decision 0027): every tile can be read against the
budget, last year or the market. A comparison is shown only when its data exists; until
then each tile says what it is waiting for, and a tile with no meaningful comparison on a
basis says so. Nothing is estimated.

The data each basis needs:
- vs Budget: an approved budget for the period, from the Budgets module (Accounting, not
  yet built);
- vs LY: the same figure a year earlier, so twelve months on the platform from the first
  month end it holds;
- vs Market: fresh readings from each asset's comparable properties (decision 0035): at
  least three comps observed within 90 days. Comps report rent and occupancy, so the market
  basis compares occupancy and charges (as average base rent) and nothing else.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from upp.market.service import MIN_COMPS

BASES = (("budget", "vs Budget"), ("ly", "vs LY"), ("market", "vs Market"))
BASIS_WORDS = dict(BASES)
DEFAULT = "budget"
COOKIE = "upp_vs"

# Which tiles each basis means something for. Cash, deposits and service counts have no
# market figure, and comps do not report open balance; a deposits budget is not a plan
# anyone holds.
APPLIES = {
    "budget": {"occupancy", "charges", "income", "owed", "cash", "service", "on_time"},
    "ly": {"occupancy", "charges", "income", "owed", "deposits", "cash", "service", "on_time"},
    "market": {"occupancy", "charges"},
}


def basis_of(raw: str | None) -> str:
    return raw if raw in BASIS_WORDS else DEFAULT


def year_later(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # 29 February
        return d.replace(year=d.year + 1, day=28)


def market_lines(assets: list[dict]) -> dict[str, dict]:
    """The market comparison for occupancy and charges across the assets in view. Each asset
    is a dict of units, occupied, subject (its own rent and occupancy) and market (from its
    comps). Only assets whose comps give a market figure are counted, and the line says how
    many: occupancy is weighted by units, rent by occupied units."""
    n = len(assets)
    occ = [a for a in assets if a["market"]["occupancy"] is not None and a["units"]]
    rent = [
        a
        for a in assets
        if a["market"]["rent"] is not None and a["subject"]["rent"] is not None and a["occupied"]
    ]
    out = {}
    waiting = f"Needs {MIN_COMPS} comps observed in the last 90 days"
    if occ:
        units = sum(a["units"] for a in occ)
        ours = Decimal(sum(a["occupied"] for a in occ)) / Decimal(units) * 100
        theirs = sum(a["market"]["occupancy"] * a["units"] for a in occ) / units
        out["occupancy"] = {
            "state": "shown",
            "words": f"Market {theirs:.1f}%, {ours - theirs:+.1f} pts"
            + (f" · {len(occ)} of {n} assets" if n > 1 else ""),
            "delta": ours - theirs,
        }
    else:
        out["occupancy"] = {"state": "waiting", "words": waiting}
    if rent:
        occupied = sum(a["occupied"] for a in rent)
        ours = sum(a["subject"]["rent"] * a["occupied"] for a in rent) / occupied
        theirs = sum(a["market"]["rent"] * a["occupied"] for a in rent) / occupied
        out["charges"] = {
            "state": "shown",
            "words": f"Avg rent ${ours:,.0f} vs ${theirs:,.0f}, {(ours / theirs - 1) * 100:+.1f}%"
            + (f" · {len(rent)} of {n} assets" if n > 1 else ""),
            "delta": ours - theirs,
        }
    else:
        out["charges"] = {"state": "waiting", "words": waiting}
    return out


def comparisons(
    basis: str,
    *,
    first_month_end: date | None,
    year: int,
    market: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """For each tile, the comparison line: its state (shown, waiting or not_compared) and
    words. `market` is market_lines() for the assets in view, when the basis is market."""
    out = {}
    for metric in APPLIES["ly"] | APPLIES["budget"] | APPLIES["market"]:
        if metric not in APPLIES[basis]:
            out[metric] = {"state": "not_compared", "words": "Not compared on this basis"}
        elif basis == "budget":
            out[metric] = {"state": "waiting", "words": f"No {year} budget loaded yet"}
        elif basis == "ly":
            when = (
                f"From {year_later(first_month_end):%b} {year_later(first_month_end).day}, "
                f"{year_later(first_month_end).year}"
                if first_month_end
                else "After a year on the platform"
            )
            out[metric] = {"state": "waiting", "words": when}
        elif market and metric in market:
            out[metric] = market[metric]
        else:
            out[metric] = {"state": "waiting", "words": "No comps recorded yet"}
    return out
