"""Flight log — console + file logging with SweepPilot formatting."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

FMT = "%(asctime)s | %(levelname)-7s | %(message)s"
DATEFMT = "%H:%M:%S"


def setup_logging(console: bool, flight_dir: Path, log_name: str = "flight.log") -> Path:
    """Configure root logging. Returns the flight-log file path.

    Set ``SWEEP_DEBUG=1`` to include debug-level diagnostics (open_game and
    autopilot arming attempts).
    """
    import os

    level = logging.DEBUG if os.environ.get("SWEEP_DEBUG") == "1" else logging.INFO
    handlers: list[logging.Handler] = []
    if console:
        handlers.append(logging.StreamHandler(sys.stdout))
    log_path: Path | None = None
    if flight_dir:
        flight_dir.mkdir(parents=True, exist_ok=True)
        log_path = flight_dir / log_name
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(level=level, format=FMT, datefmt=DATEFMT, handlers=handlers)
    # Quiet the noisy third-party loggers.
    for noisy in ("urllib3", "asyncio", "playwright"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_path
