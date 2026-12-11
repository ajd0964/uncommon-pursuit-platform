"""Convert a property from a saved Rent Manager pull and tie out its month end.

    python -m upp.conversion --pull ~/.upp/rm-pull/2026-12-06 --as-of 2026-11-30

Run it against a database made for the demonstration: it creates the property. If the pull
holds property1_detail.json, the property's own particulars are carried onto its profile.
If it holds assets_detail.json, homes, sites, color labels and custom fields follow
(decision 0038). The report it prints and writes carries Rent Manager ids and amounts, never
names."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from upp.conversion.home_detail import apply_pull
from upp.conversion.property_detail import DETAIL_FILE, apply, profile_from_detail, read_detail
from upp.conversion.rentmanager import convert, load_pull, tie_out
from upp.db import database_url
from upp.ledger import ledger_engine


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pull", required=True, type=Path)
    ap.add_argument("--as-of", required=True, type=date.fromisoformat)
    ap.add_argument("--report", type=Path, help="write the tie-out as JSON here")
    args = ap.parse_args()
    pull = load_pull(args.pull.expanduser(), args.as_of)
    url = database_url()
    plain, ledger = create_engine(url), ledger_engine(url)
    conv = convert(plain, ledger, pull)
    result = tie_out(ledger, pull, conv)
    detail_fields: list[str] = []
    detail = args.pull.expanduser() / DETAIL_FILE
    if detail.exists():
        values = profile_from_detail(*read_detail(detail))
        with Session(plain) as s, s.begin():
            apply(s, conv.property_id, values)
        detail_fields = sorted(values)
    home_report = None
    if (args.pull.expanduser() / "assets_detail.json").exists():
        with Session(plain) as s, s.begin():
            home_report = apply_pull(s, "KEP", args.pull.expanduser(), date.today()).__dict__
    summary = {
        "as_of": str(args.as_of),
        "spaces": conv.spaces,
        "residents": conv.residents,
        "current_leases": conv.current_leases,
        "former_residents_with_balances": conv.former_residents,
        "recurring_charges": conv.charges,
        "concessions_not_scheduled": len(pull.skipped_charges),
        "opening_postings": conv.postings,
        "property_detail_fields": detail_fields,
        "homes_sites_and_custom_fields": home_report,
        "known_differences": [
            {"item": k["item"], "amount": str(k["amount"])} for k in conv.known_differences
        ],
        "tieout": {
            "tied": result.tied,
            "lines": result.lines,
            "lines_tied": result.lines_tied,
            "net_difference": str(result.net_difference),
            "exceptions": [
                {
                    k: str(v)
                    for k, v in e.items()
                    if k
                    in (
                        "kind",
                        "external_key",
                        "external_amount",
                        "platform_amount",
                        "difference",
                        "finding",
                    )
                }
                for e in result.exceptions
            ],
        },
    }
    text = json.dumps(summary, indent=2)
    print(text)
    if args.report:
        args.report.write_text(text)
    return 0 if result.tied else 1


if __name__ == "__main__":
    raise SystemExit(main())
