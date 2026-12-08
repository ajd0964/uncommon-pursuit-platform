"""The Register diagnostic (decision 0052): marks in a draft that read as system-generated
language, which D16 §03 Rule 5 does not allow in front of a resident, guest or partner.
A finding is shown to the reviewer beside the draft; it does not stop the draft, because
the person deciding is the one who fixes it."""

from __future__ import annotations

import re

CHECKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "System phrasing",
        re.compile(
            r"\b(your (work order|request|ticket|case) (has been|was) (received|submitted|"
            r"logged|created)|ticket (number|#)|this is an automated|do not reply|"
            r"no-?reply)\b",
            re.I,
        ),
    ),
    (
        "Formula phrasing",
        re.compile(
            r"\b(please be advised|kindly|at your earliest convenience|we apologi[sz]e for any "
            r"inconvenience|thank you for your patience|valued (resident|customer|guest)|"
            r"dear (resident|tenant|occupant|customer))\b",
            re.I,
        ),
    ),
    (
        "Pressure",
        re.compile(
            r"\b(act now|limited time|don'?t miss|hurry|final notice|immediately or|"
            r"failure to comply)\b",
            re.I,
        ),
    ),
    (
        "Promotion",
        re.compile(r"\b(exclusive offer|special offer|deal|discount|promo(tion)?)\b", re.I),
    ),
    ("Tenant", re.compile(r"\btenants?\b", re.I)),
    ("Exclamation", re.compile(r"!.*!", re.S)),
    ("Placeholder", re.compile(r"\[(?!PERSON|EMAIL|PHONE|NUMBER)[A-Z _]+\]|\{\{|\}\}|TBD", re.I)),
    ("AI self-reference", re.compile(r"\b(as an ai|language model|i'?m an ai)\b", re.I)),
)


def findings(text: str) -> list[str]:
    return [name for name, pattern in CHECKS if pattern.search(text or "")]
