"""Boarding — authentication gate before a flight.

Order of preference (fastest → most interactive):

1. **Persistent profile**: cookies/localStorage already in ``profile/``.
2. **Session vault**: ``session.vault.json`` snapshot re-seeded into the page.
3. **Credentials**: ``SWEEP_EMAIL``/``SWEEP_PASSWORD`` from ``.env``/env —
   fills the real "Welcome to Sweep" dialog.
4. **Manual**: visible browser, user logs in by hand within a time budget.

A stored session is only trusted after the site's own API accepts it: the
local ``auth-storage`` flag can be ``true`` while the server has already
invalidated the token (expired refresh / rotated session), which silently
blocks the game modal. ``session_valid()`` therefore probes
``/airdrop/flappy-bird/me`` with the stored Bearer token; a 401 sends the
flight straight to step 3.

On every successful boarding the vault is refreshed so future flights skip
straight to step 1/2.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("sweeppilot.boarding")

#: fixed, validated API endpoint used for session probing
ME_URL = "https://api.sweep.finance/airdrop/flappy-bird/me"


def is_logged_in(page) -> bool:
    """Header shows a ``@username Online`` profile link when authenticated."""
    try:
        return page.locator("header a[href^='/users/']").count() > 0
    except Exception:
        return False


def has_auth_storage(page) -> bool:
    try:
        return bool(page.evaluate(
            "() => { try {"
            " return JSON.parse(localStorage.getItem('auth-storage') || '{}')"
            "       .state?.isAuthenticated === true;"
            "} catch (e) { return false } }"
        ))
    except Exception:
        return False


def session_valid(page) -> bool:
    """True only when the site's API accepts the stored session token.

    A client-side ``isAuthenticated`` flag is not proof: the server may have
    invalidated the token. One same-origin probe with the Bearer token tells
    us the truth, and also warms the connection for the game.
    """
    try:
        res = page.evaluate(
            """async (u) => {
                let tok = null;
                try {
                  tok = JSON.parse(localStorage.getItem('auth-storage') || '{}')
                             .state?.token?.access;
                } catch (e) {}
                if (!tok) return { ok: false, reason: 'no-token' };
                const r = await fetch(u, { headers: { Authorization: 'Bearer ' + tok } });
                return { ok: r.status === 200, status: r.status };
            }""",
            ME_URL,
        )
        if not res or not res.get("ok"):
            log.info("session probe rejected (%s)", res)
            return False
        return True
    except Exception as exc:
        log.debug("session probe failed: %s", exc)
        return False


def wait_for_login(page, seconds: int, poll_s: float = 2.0,
                   label: str = "session") -> bool:
    """Poll for a *server-valid* login within a time budget."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if is_logged_in(page) and has_auth_storage(page) and session_valid(page):
                return True
            if has_auth_storage(page):
                page.wait_for_timeout(int(poll_s * 1000))
                if is_logged_in(page) and session_valid(page):
                    return True
        except Exception:
            pass
        try:
            page.wait_for_timeout(int(poll_s * 1000))
        except Exception:
            return False
    log.info("no valid login after %ss (%s)", seconds, label)
    return False


def clear_session(page) -> None:
    """Wipe the client-side session so the login dialog can be reopened."""
    try:
        page.evaluate(
            "() => { try { localStorage.removeItem('auth-storage'); } catch (e) {} }")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
    except Exception as exc:
        log.debug("clear_session failed: %s", exc)


def ui_login(page, email: str, secret: str, timeout_s: int = 90) -> bool:
    """Fill the 'Welcome to Sweep' dialog and submit."""
    try:
        if page.get_by_role("dialog").count() == 0:
            login_btn = page.get_by_role("button", name="Log In")
            if login_btn.count() == 0:
                log.warning("no Log In button — already authenticated?")
                return is_logged_in(page) or has_auth_storage(page)
            login_btn.first.click(timeout=4000)
            page.wait_for_timeout(1500)

        dialog = page.get_by_role("dialog")
        email_box = dialog.get_by_role("textbox", name="E-Mail Address")
        secret_box = dialog.get_by_role("textbox", name="Password")
        email_box.wait_for(state="visible", timeout=6000)
        email_box.fill(email)
        secret_box.fill(secret)

        dialog.get_by_role("button", name="Sign In").click(timeout=4000)
    except Exception as exc:
        log.warning("login form interaction failed: %s", exc)
        return False

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if has_auth_storage(page) and (is_logged_in(page) or session_valid(page)):
                log.info("credential login accepted")
                return True
        except Exception:
            pass
        try:
            page.wait_for_timeout(1000)
        except Exception:
            return False
    log.warning("credential login did not complete in %ss", timeout_s)
    return False


def close_login_dialog(page) -> None:
    """Dismiss the login dialog if it still covers the page."""
    try:
        if page.get_by_role("dialog").count() > 0:
            close_btn = page.get_by_role("button", name="Close modal")
            if close_btn.count() > 0:
                close_btn.first.click(timeout=2000)
                page.wait_for_timeout(500)
    except Exception:
        pass
