"""The Spanish drafts that ship with the platform (decision 0063).

`load_drafts` records every string of po/<lang>.po as a machine draft. In production they
wait on /team/translations for a fluent reviewer. `approve_for_demo` approves them under a
named demonstration reviewer so the synthetic community can be seen in Spanish; it refuses
to run outside development and test."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from upp.config import environment
from upp.locale.catalog import load_po

PO = Path(__file__).resolve().parent / "po"
MACHINE = "machine-draft"
DEMO_REVIEWER = "demo-reviewer (synthetic data only)"


def load_drafts(conn, language: str = "es") -> int:
    conn.execute(text("SELECT set_config('upp.actor', :a, true)"), {"a": MACHINE})
    return load_po(conn, PO / f"{language}.po", language, source="machine")


def approve_for_demo(conn, language: str = "es") -> int:
    if environment() not in ("development", "test"):
        raise RuntimeError("demonstration approval runs only in development or test")
    conn.execute(text("SELECT set_config('upp.actor', :a, true)"), {"a": DEMO_REVIEWER})
    return conn.execute(
        text(
            "UPDATE locale.message SET status = 'approved' WHERE language = :l "
            "AND status = 'draft' AND drafted_by = :m"
        ),
        {"l": language, "m": MACHINE},
    ).rowcount
