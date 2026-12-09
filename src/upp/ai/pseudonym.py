"""Pseudonymize before any model call, restore after (decision 0053).

Names the caller knows (the people the draft is about), email addresses, phone numbers and
any run of digits long enough to be an account, card, routing or Social Security number
are replaced by tokens such as [PERSON 1] before text leaves the platform, and put back in
what comes back. The model never sees who anyone is (D07 §14, D24 §09)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")
SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
DIGITS = re.compile(r"(?<!\d)(?:\d[ -]?){8,19}\d(?!\d)")


@dataclass
class Pseudonymizer:
    names: list[str] = field(default_factory=list)
    _forward: dict[str, str] = field(default_factory=dict)
    _back: dict[str, str] = field(default_factory=dict)
    _counts: dict[str, int] = field(default_factory=dict)

    def _token(self, kind: str, value: str) -> str:
        key = value
        if key not in self._forward:
            self._counts[kind] = self._counts.get(kind, 0) + 1
            token = f"[{kind} {self._counts[kind]}]"
            self._forward[key] = token
            self._back[token] = value
        return self._forward[key]

    def strip(self, text: str) -> str:
        out = EMAIL.sub(lambda m: self._token("EMAIL", m.group(0)), text)
        out = SSN.sub(lambda m: self._token("NUMBER", m.group(0)), out)
        out = PHONE.sub(lambda m: self._token("PHONE", m.group(0)), out)
        out = DIGITS.sub(lambda m: self._token("NUMBER", m.group(0)), out)
        # Longest names first, so "Maria Ortega" is one person, not "Maria" and "Ortega".
        names = sorted({n.strip() for n in self.names if n and n.strip()}, key=len, reverse=True)
        for name in names:
            pattern = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE)
            out = pattern.sub(lambda m: self._token("PERSON", m.group(0)), out)
        return out

    def restore(self, text: str) -> str:
        out = text
        for token, value in self._back.items():
            out = out.replace(token, value)
        return out

    @property
    def replaced(self) -> int:
        return len(self._back)
