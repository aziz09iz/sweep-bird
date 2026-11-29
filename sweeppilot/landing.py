"""Landing — opening the Sweepbird runway.

Responsible for getting from "page loaded" to "game modal mounted and the
engine reachable". The PLAY NOW button is a plain DOM button; the landing
screen also accepts a Space keypress ("SPACE / CLICK TO START").
"""
from __future__ import annotations

import logging
import time

from playwright.sync_api import Error as PlaywrightError

from sweeppilot import bridge

log = logging.getLogger("sweeppilot.landing")


def install_bridge(page) -> bool:
    """Install the flight bridge and wait for the engine to appear."""
    if bridge.mounted(page) or bridge.install(page):
        return True
    return False


def open_game(page, cfg, budget_s: float = 60.0) -> bool:
    """Ensure a *playable* game is mounted.

    Handles all three on-screen states the site can show:
    * landing (``PLAY NOW``)          → click it
    * game over (``Play Again``)      → click it
    * idle/ready inside the modal     → one flap starts the round
    """
    diag = bridge.install(page)
    log.debug("open_game: bridge install -> %s (mounted=%s)", diag,
              bridge.mounted(page))
    if bridge.mounted(page):
        state = bridge.state(page)
        # already playing → nothing to do
        if state and state.get("status") in ("playing", "idle"):
            log.debug("open_game: engine already up (%s)", state.get("status"))
            return True

    started = time.time()
    attempt = 0
    while time.time() - started < budget_s:
        attempt += 1
        # 1) game-over screen (score from a previous round / run)
        try:
            again = page.get_by_role("button", name="Play Again")
            n_again = again.count()
            if n_again > 0 and again.first.is_visible():
                log.debug("open_game#%d: clicking Play Again", attempt)
                again.first.click(timeout=3000)
                page.wait_for_timeout(1200)
                bridge.install(page)
                if bridge.mounted(page):
                    return True
            # 2) landing screen
            for name in ("PLAY NOW", "Play Now", "PLAY"):
                btn = page.get_by_role("button", name=name)
                n = btn.count()
                if n == 0:
                    continue
                log.debug("open_game#%d: %r count=%d visible=%s", attempt, name, n,
                          btn.first.is_visible())
                if btn.first.is_visible():
                    btn.first.click(timeout=3000)
                    page.wait_for_timeout(1600)
                    ok = bridge.install(page)
                    log.debug("open_game#%d: after click, bridge=%s mounted=%s",
                              attempt, ok, bridge.mounted(page))
                    if bridge.mounted(page):
                        return True
        except PlaywrightError as exc:
            log.debug("open_game#%d: error %s", attempt, exc)

        # 3) modal open but idle — Space starts the run
        try:
            page.keyboard.press("Space")
            page.wait_for_timeout(1200)
            bridge.install(page)
            if bridge.mounted(page):
                return True
        except PlaywrightError:
            pass
        page.wait_for_timeout(600)
    log.warning("open_game: gave up after %d attempts", attempt)
    return bridge.mounted(page)


def click_play_again(page, budget_s: float = 12.0) -> bool:
    """Restart from the game-over screen."""
    try:
        btn = page.get_by_role("button", name="Play Again")
        btn.wait_for(state="visible", timeout=int(budget_s * 1000))
        btn.click()
        page.wait_for_timeout(1000)
        return bridge.mounted(page)
    except PlaywrightError:
        return False
