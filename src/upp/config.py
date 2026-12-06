"""Environment and secrets.

Every secret the platform holds (the data-encryption keys, the ledger salt) comes from the
secret store, never from source code. Until the deployment enabler (E06) wires a managed
store, the store is the process environment, read either directly (`UPP_<NAME>`) or from a
file whose path is given (`UPP_<NAME>_FILE`, the convention container orchestrators use
for mounted secrets).

The platform fails closed: unless `UPP_ENV` says `development` or `test`, a missing or
public-default secret stops the process rather than letting it run unprotected.
"""

from __future__ import annotations

import os
from pathlib import Path

NON_PRODUCTION = frozenset({"development", "test"})


class SecretMissing(RuntimeError):
    """A secret the environment requires is absent or unsafe."""


def environment() -> str:
    """The deployment environment. Unset means production, so a forgotten setting can only
    make the platform stricter."""
    return os.environ.get("UPP_ENV", "production").strip().lower() or "production"


def is_production() -> bool:
    return environment() not in NON_PRODUCTION


def get_secret(name: str) -> str | None:
    """The value of secret `name` (e.g. "LEDGER_SALT"), or None if it is not set."""
    key = f"UPP_{name}"
    path = os.environ.get(f"{key}_FILE")
    if path:
        return Path(path).read_text().strip() or None
    value = os.environ.get(key)
    return value.strip() if value and value.strip() else None
