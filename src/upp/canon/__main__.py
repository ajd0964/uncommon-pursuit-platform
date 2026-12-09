"""Load the canon from a folder: `python -m upp.canon /path/to/00_Canon/Artifacts`.

Reads only the folder's own .docx files (never a subfolder, so never Archive or a reference
edition), loads each one that is not loaded yet, and prints what happened to every file. The
folder is only read. Decision 0065."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from upp.canon import store
from upp.db import make_engine, set_context


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path, help="the Artifacts root of the canon")
    ap.add_argument("--database-url", default=None)
    ap.add_argument("--actor", default="canon-load", help="recorded as loaded_by")
    args = ap.parse_args(argv)
    if not args.folder.is_dir():
        print(f"{args.folder} is not a folder.", file=sys.stderr)
        return 2
    files = sorted(p for p in args.folder.iterdir() if p.is_file() and p.suffix == ".docx")
    if not files:
        print(f"No .docx files in {args.folder}.", file=sys.stderr)
        return 2
    refused = 0
    engine = make_engine(args.database_url)
    with engine.connect() as conn:
        for path in files:
            tx = conn.begin()
            try:
                set_context(conn, actor=args.actor, reason="Canon loaded from the Artifacts root")
                got = store.load(conn, path.read_bytes(), path.name)
            except Exception:
                tx.rollback()
                raise
            if got.status == "loaded":
                tx.commit()
            else:
                tx.rollback()
            refused += got.status == "refused"
            print(f"{got.status:8} {path.name}: {got.message}")
    engine.dispose()
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
