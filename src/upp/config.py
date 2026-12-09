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


class FipsRequired(RuntimeError):
    """Production must run on a FIPS 140-validated cryptographic module."""


def fips_enabled() -> bool:
    """Whether the OpenSSL that `cryptography` runs on is in FIPS mode."""
    try:
        from cryptography.hazmat.bindings._rust import openssl as rust_openssl

        return bool(rust_openssl.is_fips_enabled())
    except (ImportError, AttributeError):  # pragma: no cover - older bindings
        from cryptography.hazmat.backends.openssl.backend import backend

        return bool(getattr(backend, "_fips_enabled", False))


def fips_required() -> bool:
    """Production requires FIPS mode unless `UPP_FIPS` is explicitly `off` (decision 0062).
    Development and test require it only when `UPP_FIPS` is `on`."""
    setting = os.environ.get("UPP_FIPS", "").strip().lower()
    if setting in {"on", "required", "1", "true"}:
        return True
    if setting in {"off", "0", "false"}:
        return False
    return is_production()


def check_fips() -> None:
    """Fail closed at start-up when FIPS mode is required and absent."""
    if fips_required() and not fips_enabled():
        raise FipsRequired(
            "FIPS mode is required: run on an OpenSSL FIPS provider (FIPS 140-3) with "
            "cryptography built against it, or set UPP_FIPS=off for a non-federal deployment"
        )


def check_database_tls(url: str) -> None:
    """Production connects to the database only over verified TLS (SC-8, SC-13)."""
    if not is_production():
        return
    from urllib.parse import parse_qs, urlsplit

    parts = urlsplit(url)
    query = parse_qs(parts.query)
    host = parts.hostname or ""
    if host.startswith("/") or (not host and "host" in query and query["host"][0].startswith("/")):
        return  # a Unix socket on the same machine never crosses a network
    if query.get("sslmode", [""])[0] != "verify-full":
        raise SecretMissing(
            "DATABASE_URL must carry sslmode=verify-full outside development and test"
        )
