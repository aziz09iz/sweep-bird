"""SweepPilot CLI — one command to fly.

    python sweeppilot.py --target 50
    python sweeppilot.py --target 100 --headless
    python sweeppilot.py --target 30 --no-retry --verify
    python sweeppilot.py --logout
"""
from __future__ import annotations

import argparse
import sys

BANNER = r"""
  _____                    _   _  __         _
 / ____|_ __ _____      _| |_| |/ /__  _ __| | __
| (___ | '__/ _ \ \ /\ / / __| ' // _ \| '__| |/ /
 \___ \| | |  __/\ V  V /| |_| . \  __/| |  |   <
 ____) |_|  \___| \_/\_/  \__|_|\_\___|_|  |_|\_\
        ~ autonomous Sweepbird pilot · sweep.finance ~
"""


def build_parser() -> argparse.ArgumentParser:
    from sweeppilot.config import BotConfig

    p = argparse.ArgumentParser(
        prog="sweeppilot",
        description="Autonomous Sweepbird pilot for the Sweep Finance airdrop.",
    )
    p.add_argument("--target", type=int, default=50,
                   help="target score (default: 50)")
    p.add_argument("--url", default=None, help="override game URL")
    p.add_argument("--headless", action="store_true",
                   help="run without a visible browser window")
    p.add_argument("--no-retry", action="store_true",
                   help="land after the first game over")
    p.add_argument("--no-verify", action="store_true",
                   help="skip the server-side score verification")
    p.add_argument("--max-stalled", type=int, default=None,
                   help="max consecutive rounds without progress")
    p.add_argument("--max-rounds", type=int, default=None,
                   help="hard cap on rounds (0 = unlimited)")
    p.add_argument("--min-round", type=int, default=None,
                   help="report any round scoring below this as a failed round")
    p.add_argument("--spawn-interval", type=int, default=None,
                   help="override the base pipe spawn interval in ms "
                        "(anti pipe_rate pacing; default from config, 0 = engine default)")
    p.add_argument("--quiet", action="store_true", help="no console output")
    p.add_argument("--logout", action="store_true",
                   help="sign out: revoke the session server-side (best-effort) "
                        "then wipe profile/ + session.vault.json and exit")
    p.add_argument("--debug", action="store_true",
                   help="verbose diagnostics (open_game/arming traces)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    import os

    if args.debug:
        os.environ["SWEEP_DEBUG"] = "1"

    from sweeppilot.config import BotConfig

    # --logout is a standalone command: sign out and exit without flying.
    if args.logout:
        from sweeppilot.logout import run_logout

        cfg = BotConfig()
        if args.url:
            cfg.game_url = args.url
        if args.quiet:
            cfg.console_log = False
        if cfg.console_log:
            print(BANNER)
        return run_logout(cfg)

    from sweeppilot.pilot import SweepPilot

    cfg = BotConfig(target_score=args.target)
    if args.url:
        cfg.game_url = args.url
    if args.headless:
        cfg.headless = True
    if args.no_retry:
        cfg.auto_retry = False
    if args.no_verify:
        cfg.verify_with_server = False
    if args.max_stalled is not None:
        cfg.max_stalled_rounds = args.max_stalled
    if args.max_rounds is not None:
        cfg.max_rounds = args.max_rounds
    if args.min_round is not None:
        cfg.min_round_score = args.min_round
    if args.spawn_interval is not None:
        cfg.spawn_interval = args.spawn_interval
    if args.quiet:
        cfg.console_log = False

    if cfg.console_log:
        print(BANNER)

    pilot = SweepPilot(cfg)
    return pilot.flight()


if __name__ == "__main__":
    raise SystemExit(main())
