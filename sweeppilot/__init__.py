"""SweepPilot — autonomous Sweepbird pilot for the Sweep Finance airdrop.

Terminology used throughout the codebase
----------------------------------------
* **Flight**      — one complete bot session: launch → login → rounds → report.
* **Round**       — one game from "ready" to "gameover" (a bird's life).
* **Bridge**      — JS injected into the page exposing the game engine
                    (bird/pipe physics) to Python through React fiber introspection.
* **Autopilot**   — the in-page rAF controller that decides flap timing.
* **Vault**       — persistent credential/session storage (profile dir +
                    ``session.vault.json``) so logins are not repeated.
* **Flight Report** — structured summary of a flight written after the run.

Public API::

    from sweeppilot import BotConfig, SweepPilot

    pilot = SweepPilot(BotConfig(target_score=100))
    pilot.preflight()      # validate environment (playwright installed etc.)
    pilot.flight()         # run the whole session
"""
from __future__ import annotations

__version__ = "1.0.0"
__title__ = "SweepPilot"
__author__ = "Sweep-Game"

from sweeppilot.config import BotConfig
from sweeppilot.pilot import SweepPilot

__all__ = ["BotConfig", "SweepPilot", "__version__", "__title__"]
