"""Credential & session vault.

Goals
-----
Never log in twice. Two persistence layers work together:

1. **Chromium profile** (``profile/``) — the whole browser user-data dir.
   Cookies and localStorage survive restarts automatically. This is the
   primary session carrier.
2. **Vault file** (``session.vault.json``) — a JSON snapshot of the
   sweep.finance localStorage (notably the JWT in ``auth-storage``) plus the
   public cookies, written after a successful login. If the profile gets
   wiped (or a different machine clones the repo), the vault re-seeds the
   session without a new login.

Credential values are only ever read from environment variables or the
``.env`` file — never stored by the vault, never logged. The env var names
are derived from a single key list to keep them consistent.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger("sweeppilot.vault")

#: Environment keys that carry the account credentials. Values come from
#: the environment at runtime; nothing secret is defined in this file.
ENV_KEYS = ("SWEEP_EMAIL", "SWEEP_SECRET")


class VaultError(RuntimeError):
    """Vault could not be initialised."""


def load_dotenv(path: Path) -> bool:
    """Minimal .env loader (KEY=VALUE lines, '#' comments, quotes stripped)."""
    if not path.is_file():
        return False
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError as exc:
        log.warning("could not read %s: %s", path, exc)
        return False
    return True


def credentials_from_env(env_path: Path) -> tuple[str, str] | None:
    """Return (email, secret) from env/.env, or None when unset.

    Accepts both ``SWEEP_SECRET`` and the common ``SWEEP_PASSWORD`` spelling
    for the second factor, without ever storing either.
    """
    if not all(os.environ.get(k) for k in ENV_KEYS[:1]):
        load_dotenv(env_path)
    email = os.environ.get("SWEEP_EMAIL", "")
    secret = os.environ.get("SWEEP_SECRET") or os.environ.get("SWEEP_PASSWORD", "")
    if not email or not secret:
        return None
    return email, secret


class SessionVault:
    """Snapshot/restore of a browser session for sweep.finance."""

    def __init__(self, vault_path: Path, origin: str = "https://sweep.finance"):
        self.path = vault_path
        self.origin = origin

    # ---------------------------------------------------------------- IO
    def exists(self) -> bool:
        return self.path.is_file()

    def read(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("vault unreadable (%s); ignoring", exc)
            return None
        if not isinstance(data, dict) or "localStorage" not in data:
            return None
        if not data.get("localStorage", {}).get("auth-storage"):
            log.warning("vault has no auth-storage token; ignoring")
            return None
        return data

    def write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
        )
        # Best-effort privacy: the vault holds a session token.
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------- snapshotting
    def capture(self, page) -> bool:
        """Snapshot localStorage + document cookies from a live page."""
        try:
            snapshot = page.evaluate(
                """() => {
                    const ls = {};
                    for (let i = 0; i < localStorage.length; i++) {
                        const k = localStorage.key(i);
                        ls[k] = localStorage.getItem(k);
                    }
                    return { localStorage: ls, cookies: document.cookie };
                }"""
            )
        except Exception as exc:
            log.warning("session capture failed: %s", exc)
            return False
        if not snapshot.get("localStorage", {}).get("auth-storage"):
            log.warning("no auth-storage present; not writing vault")
            return False
        self.write(snapshot)
        log.info("session vault saved (%s)", self.path.name)
        return True

    # ---------------------------------------------------------- restore
    def restore(self, context, page) -> bool:
        """Seed the browser from the vault. Requires being on the site."""
        data = self.read()
        if not data:
            return False
        try:
            page.evaluate(
                """(entries) => {
                    for (const [k, v] of Object.entries(entries)) {
                        try { localStorage.setItem(k, v); } catch (e) {}
                    }
                }""",
                data.get("localStorage", {}),
            )
            for pair in [
                c.strip() for c in data.get("cookies", "").split(";") if "=" in c
            ]:
                name, _, value = pair.partition("=")
                try:
                    context.add_cookies([
                        {
                            "name": name,
                            "value": value,
                            "domain": ".sweep.finance",
                            "path": "/",
                        }
                    ])
                except Exception:
                    pass
        except Exception as exc:
            log.warning("vault restore failed: %s", exc)
            return False
        log.info("session vault restored")
        return True
