"""Release held notifications and send due summaries, or make a VAPID key.

python -m upp.notify run        release what is due now (DATABASE_URL)
python -m upp.notify vapid-key  print a fresh UPP_VAPID_PRIVATE_KEY and its public key
"""

from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine

from upp.comms.providers import configured
from upp.notify import webpush
from upp.notify.deliver import run_due


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("run", "vapid-key"))
    args = ap.parse_args(argv)
    if args.command == "vapid-key":
        private = webpush.new_private_key_b64u()
        os.environ["UPP_VAPID_PRIVATE_KEY"] = private
        print(f"UPP_VAPID_PRIVATE_KEY={private}")
        print(f"public key (derived, for the record)={webpush.public_key_b64u()}")
        return 0
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    engine = create_engine(url)
    out = run_due(engine, configured())
    print(f"released {out['released']} held deliveries, sent {out['summaries']} summaries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
