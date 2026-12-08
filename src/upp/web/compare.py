"""The comparison selector on KPI tiles (decision 0027): every tile can be read against the
budget, last year or the market. A comparison is shown only when its data exists; until
then each tile says what it is waiting for, and a tile with no meaningful comparison on a
basis says so. Nothing is estimated.

The data each basis needs:
- vs Budget: an approved budget for the period, from the Budgets module (Accounting, not
  yet built);
- vs LY: the same figure a year earlier, so twelve months on the platform from the first
  month end it holds;
- vs Market: a market source for comparable assets (rent and occupancy comps), not yet
  connected.
"""

from __future__ import annotations

from datetime import date

BASES = (("budget", "vs Budget"), ("ly", "vs LY"), ("market", "vs Market"))
BASIS_WORDS = dict(BASES)
DEFAULT = "budget"
COOKIE = "upp_vs"

# Which tiles each basis means something for. Cash, deposits and service counts have no
# market figure; a deposits budget is not a plan anyone holds.
APPLIES = {
    "budget": {"occupancy", "charges", "income", "owed", "cash", "service", "on_time"},
    "ly": {"occupancy", "charges", "income", "owed", "deposits", "cash", "service", "on_time"},
    "market": {"occupancy", "charges", "owed"},
}


def basis_of(raw: str | None) -> str:
    return raw if raw in BASIS_WORDS else DEFAULT


def year_later(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # 29 February
        return d.replace(year=d.year + 1, day=28)


def comparisons(basis: str, *, first_month_end: date | None, year: int) -> dict[str, dict]:
    """For each tile, the comparison line: its state (waiting or not_compared) and words."""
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
        else:
            out[metric] = {"state": "waiting", "words": "No market source connected yet"}
    return out
