"""Verify the rendered autopilot JS: format expansion + Node syntax check.

Writes the rendered controller to a temporary file so Node can parse it, then
removes it. Run: ``python verify_autopilot.py``
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from sweeppilot.autopilot import autopilot_js          # noqa: E402
from sweeppilot.config import BotConfig                # noqa: E402

cfg = BotConfig(target_score=1050)
js = autopilot_js(cfg)
print(f"rendered length: {len(js)}")
print(f"targetScore expanded: {'targetScore: 1050' in js}")

# A stray '%' means the %-formatting collided with a literal percent sign.
stray = js.count("%")
print(f"percent signs remaining: {stray}")

with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "autopilot_check.js"
    out.write_text(js, encoding="utf-8")
    res = subprocess.run(
        ["node", "--check", str(out)],
        capture_output=True, text=True,
    )

print(f"node --check exit: {res.returncode}")
if res.stdout.strip():
    print("stdout:", res.stdout.strip())
if res.stderr.strip():
    print("stderr:", res.stderr.strip())
raise SystemExit(res.returncode)
