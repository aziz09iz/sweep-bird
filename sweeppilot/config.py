"""SweepPilot configuration.

Every tunable of a flight lives here. The config is dataclass-based so it
can be constructed programmatically, from CLI overrides, or serialized into
the flight report for reproducibility.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from pathlib import Path


@dataclass
class BotConfig:
    # ----------------------------------------------------------- mission
    #: Stop once the live score reaches this value.
    target_score: int = 50

    # -------------------------------------------------------------- page
    game_url: str = "https://sweep.finance/airdrop"
    locale: str = "en-US"
    #: Run without a visible browser window.
    headless: bool = False
    #: Headless only: stub engine.render + throttle publishHud to kill frame
    #: jank (dt spikes and socket-emit bursts that trip the server's
    #: arrival-time pipe_rate anti-cheat). See bridge.PERF_JS.
    perf_stubs: bool = True
    #: Override the engine's base pipeSpawnInterval (ms, engine default 1650;
    #: 0 = leave untouched). The late-game cadence cap is (spawn_interval-550)
    #: ms/pipe: 1650 -> 1100ms (0.909/s, the physical max, where the server's
    #: load-jittery pipe_rate validator executes sessions), 1850 -> 1300ms
    #: (0.77/s), 2250 -> 1700ms (0.59/s). 1850 and 2050 both still got
    #: round-1 SERVER-EXECUTED in the 2026-11-09/10 heavy windows, so the
    #: default moved to 2250 — the only cadence that survived clean this
    #: week. Applied via bridge.apply_perf on every page load.
    spawn_interval: int = 2250
    #: After a pipe_rate execution, widen the cadence by this many ms for the
    #: remaining rounds of the flight (retrying at the pace that just got
    #: killed only burns rounds), capped at spawn_interval_max.
    spawn_interval_step: int = 200
    spawn_interval_max: int = 2650
    #: Minimum frames between flaps (autopilot flap cooldown). The server's
    #: jump_rate validator (introduced ~2026-11-26) executes rounds whose
    #: flap rate runs hot (~2.7-3.2/s observed, or ~5-7 flaps per pipe —
    #: climb-burst patterns), while clean rounds fly the physics floor
    #: ~1.9/s (33-frame arc). 16 frames leaves steady flight untouched but
    #: spaces out climb flaps; benched 400/400 to the 1400 cap with ~3%
    #: fewer flaps. A jump_rate execution raises it adaptively (pilot.py),
    #: capped at 28.
    flap_cooldown: int = 16
    #: Wall-clock floor between flaps (ms). The frame cooldown's real-time
    #: bite scales with the frame rate (at >60fps climb bursts exceeded
    #: 4 flaps/s and jump_rate executed the session), so bursts are capped
    #: in real time instead. Clean flight's natural minimum gap is ~430ms
    #: (the 33f arc), so 420 is non-binding in normal flight; raised
    #: adaptively on jump_rate receipts (pilot.py), capped at 640.
    min_flap_ms: int = 420
    viewport_width: int = 1280
    viewport_height: int = 900

    # ------------------------------------------------------------ vault
    #: Persistent Chromium profile — keeps cookies/localStorage so logins
    #: are not repeated on every flight.
    profile_dir: str = "profile"
    #: Vault file holding an exported snapshot of localStorage + cookies
    #: (written after a successful login, reused before re-authenticating).
    vault_path: str = "session.vault.json"
    #: Seconds to wait for a stored session to hydrate before attempting
    #: an interactive/credential login.
    session_hydrate_seconds: int = 45
    #: Seconds allowed for a manual login in a visible window when no
    #: credentials are configured.
    manual_login_seconds: int = 180

    # ----------------------------------------------------------- flight
    #: Try another round after a game over instead of stopping.
    auto_retry: bool = True
    #: Hard cap on rounds for a flight (0 = unlimited). A test flight uses
    #: this to bound the run: "at most N rounds to reach the target".
    max_rounds: int = 0
    #: A round scoring below this is reported as a failed round.
    min_round_score: int = 0
    #: Give up after this many consecutive rounds without score progress.
    max_stalled_rounds: int = 8
    #: Seconds between rounds (cooling delay; looks human, avoids spam).
    inter_round_delay_s: float = 2.5
    #: Verify the final score against the server's /me endpoint.
    verify_with_server: bool = True
    #: Grace period after reaching the target for the score submission to
    #: settle before reading the server value.
    submission_grace_s: float = 8.0

    # ---------------------------------------------------------- flight log
    flight_log_dir: str = "flights"
    console_log: bool = True

    def validate(self) -> None:
        if self.target_score < 1:
            raise ValueError("target_score must be >= 1")
        if not self.game_url.startswith(("http://", "https://")):
            raise ValueError("game_url must be http/https")
        if self.max_stalled_rounds < 1:
            raise ValueError("max_stalled_rounds must be >= 1")
        if self.max_rounds < 0:
            raise ValueError("max_rounds must be >= 0")
        if self.spawn_interval < 0:
            raise ValueError("spawn_interval must be >= 0 (0 = engine default)")

    def to_dict(self) -> dict:
        return asdict(self)
