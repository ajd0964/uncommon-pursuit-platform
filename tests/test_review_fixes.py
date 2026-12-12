"""Small fixes from the codebase review of 2026-12-12 that need no database."""

from __future__ import annotations

from pathlib import Path

from upp.web import vocab
from upp.web.core import FLASHES
from upp.web.team_portfolio import UNIT_TYPES

STATIC = Path(__file__).resolve().parents[1] / "src" / "upp" / "web" / "static"


def test_every_unit_type_counts_toward_occupancy():
    """Rental homes are rentable units; amenity and event spaces are not (W2-04)."""
    assert set(UNIT_TYPES) == set(vocab.RENTABLE) - {"event_space", "amenity"}


def test_the_reach_preference_confirmation_is_registered():
    assert FLASHES["reach_saved"][0] == "ok"


def test_field_queue_keeps_actions_when_the_session_has_ended():
    """A signed-out request lands on /sign-in; the queue must not be dropped (W2 C2)."""
    js = (STATIC / "field.js").read_text()
    assert '"/sign-in"' in js
    assert 'const CACHE = "upp-field-v1"' not in (STATIC / "field-sw.js").read_text()
