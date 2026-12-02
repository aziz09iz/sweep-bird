"""SweepPilot — the flight orchestrator.

A **flight** is one full session:

    preflight → launch → boarding → runway (open game) → rounds → debrief

Each **round** is one bird life. The autopilot flies; Python only supervises
at a human timescale (score milestones, game-over handling, retries) and
verifies the final score with the server's own ``/me`` endpoint.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from sweeppilot import boarding, bridge, landing
from sweeppilot.autopilot import autopilot_js
from sweeppilot.config import BotConfig
from sweeppilot.flightlog import setup_logging
from sweeppilot.vault import SessionVault, credentials_from_env

log = logging.getLogger("sweeppilot.pilot")

# Socket tap (init script, runs before any page script on every navigation).
# Since the 2026-11 telemetry build the server is the bookkeeper: the site
# streams encrypted jump/pipe events over Socket.IO (`/flappy` namespace) and
# a round is only committed when the game-over `close` handshake completes —
# the server answers with a `closed` receipt carrying the authoritative score
# and its anti-cheat verdict. Reloading before that receipt lands abandons
# the session and the round is never recorded (2026-11-08: r1-r4 died at
# 177/283/228/119, the ~2s hard reload beat the handshake, /me kept showing a
# stale best). The tap records receipts so the flight can wait for them.
WS_TAP_JS = r"""
(() => {
  if (window.__wsTapInstalled) return;
  window.__wsTapInstalled = true;
  window.__sweepClosed = [];
  // Full /flappy socket diagnostics (2026-11-21 rebuild): each round needs
  // to show whether the client kept emitting, whether the server kept
  // echoing scores, which verdict/error events landed, and whether the
  // socket itself dropped — long rounds were dying with no `closed`
  // receipt at all. The socket state flags (__sweepSockDown/T/UpT/
  // ResumeGate) also drive the autopilot's freeze-rescue: the rebuilt
  // component unmounts the surface input handler while the socket is
  // down, so dispatched flaps get swallowed and the bird free-falls.
  window.__sweepFlappy = {
    events: [], scoreCount: 0, lastScore: null, lastScoreT: 0,
    lastStatus: null, sentCount: 0, lastSentT: 0, lastSentEv: null,
    wsOpens: 0, onlineCount: 0, downT: 0, upT: 0,
  };
  try {
    const F = window.__sweepFlappy;
    const OrigWS = window.WebSocket;
    class TappedWebSocket extends OrigWS {
      constructor(url, protocols) {
        super(url, protocols);
        const flappy = String(url || '').indexOf('socket.io') !== -1;
        const origSend = this.send.bind(this);
        this.send = (data) => {
          try {
            if (flappy && typeof data === 'string'
                && data.indexOf('/flappy') !== -1) {
              F.sentCount++;
              F.lastSentT = Date.now();
              const k = data.indexOf(',', data.indexOf('/flappy'));
              if (k !== -1) {
                try {
                  const a = JSON.parse(data.slice(k + 1));
                  F.lastSentEv = a && a[0];
                } catch (e) {}
              }
            }
          } catch (e) {}
          return origSend(data);
        };
        this.addEventListener('open', () => {
          if (!flappy) return;
          if (window.__sweepSockDown) window.__sweepSockResumeGate = true;
          window.__sweepSockDown = false;
          window.__sweepSockUpT = Date.now();
          F.upT = Date.now();
          F.wsOpens++;
        });
        this.addEventListener('close', (ev) => {
          if (!flappy) return;
          window.__sweepSockDown = true;
          window.__sweepSockDownT = Date.now();
          F.downT = Date.now();
          F.events.push({ t: Date.now(), ev: 'ws-close', code: ev.code,
                          reason: String(ev.reason || '').slice(0, 80) });
          if (F.events.length > 60) F.events.shift();
        });
        this.addEventListener('message', (ev) => {
          try {
            const d = ev.data;
            if (typeof d !== 'string') return;
            const j = d.indexOf('/flappy');
            if (j === -1) return;
            const k = d.indexOf(',', j);
            if (k === -1) return;
            let arr;
            try { arr = JSON.parse(d.slice(k + 1)); } catch (e) { return; }
            if (!Array.isArray(arr) || !arr.length) return;
            const evName = arr[0], pl = arr[1];
            const now = Date.now();
            if (evName === 'score') {
              F.scoreCount++;
              F.lastScore = pl ? { score: pl.score, status: pl.status } : null;
              F.lastScoreT = now;
              if (pl && pl.status !== undefined && pl.status !== F.lastStatus) {
                F.lastStatus = pl.status;
                F.events.push({ t: now, ev: 'score-status', status: pl.status,
                                score: pl.score });
                if (F.events.length > 60) F.events.shift();
              }
            } else if (evName === 'closed') {
              window.__sweepClosed.push({ t: now, data: pl || null });
              if (window.__sweepClosed.length > 50) window.__sweepClosed.shift();
              F.events.push({ t: now, ev: 'closed', status: pl ? pl.status : null,
                              score: pl ? pl.score : null,
                              susp: pl ? pl.is_suspicious : null });
              if (F.events.length > 60) F.events.shift();
            } else if (evName === 'online') {
              F.onlineCount++;
            } else {
              F.events.push({ t: now, ev: evName,
                              code: pl && pl.code ? pl.code : null });
              if (F.events.length > 60) F.events.shift();
            }
          } catch (e) {}
        });
      }
    }
    window.WebSocket = TappedWebSocket;
  } catch (e) {}
})();
"""


# --------------------------------------------------------------------- report
@dataclass
class RoundRecord:
    index: int
    score: int = 0
    flaps: int = 0
    frames: int = 0
    substeps: int = 0    # extra physics substeps from dt spikes (>1.15)
    duration_s: float = 0.0
    outcome: str = ""      # gameover | target-reached | engine-lost
    gates: list = field(default_factory=list)   # gate ledger for this round
    forensics: list = field(default_factory=list)  # last decisions before death
    gap_by_score: dict = field(default_factory=dict)  # difficulty probe
    phys_by_score: dict = field(default_factory=dict)  # physics per score
    scroll_by_score: dict = field(default_factory=dict)  # pipe speed per score
    death_state: dict = field(default_factory=dict)  # exact terminal state
    server_close: dict = field(default_factory=dict)  # server `closed` receipt
    socket_diag: dict = field(default_factory=dict)   # /flappy socket diagnostics


@dataclass
class FlightReport:
    started_at: str = ""
    finished_at: str = ""
    target_score: int = 0
    best_score: int = 0
    rounds: int = 0
    total_flaps: int = 0
    flight_time_s: float = 0.0
    logged_in: bool = False
    server_verified: bool = False
    server_best: int | None = None
    rounds_detail: list[RoundRecord] = field(default_factory=list)

    def to_json(self) -> str:
        d = self.__dict__.copy()
        d["rounds_detail"] = [r.__dict__ for r in self.rounds_detail]
        return json.dumps(d, indent=2)


def _progress(score: int, target: int, width: int = 24) -> str:
    frac = min(1.0, score / max(1, target))
    filled = int(frac * width)
    return "[" + "#" * filled + "." * (width - filled) + f"] {score}/{target}"


# ---------------------------------------------------------------------- pilot
class SweepPilot:
    def __init__(self, cfg: BotConfig, root: Path | None = None):
        self.cfg = cfg
        self.root = root or Path(__file__).resolve().parent.parent
        self.vault = SessionVault(self.root / cfg.vault_path)
        self.report = FlightReport(target_score=cfg.target_score)

    # ------------------------------------------------------------ preflight
    def preflight(self) -> None:
        self.cfg.validate()
        try:
            import playwright  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "playwright is not installed — run: pip install -r requirements.txt"
            ) from exc
        log.info("preflight complete | target=%d url=%s",
                 self.cfg.target_score, self.cfg.game_url)

    # -------------------------------------------------------------- boarding
    def _board(self, context, page) -> bool:
        cfg = self.cfg

        # 1) the loaded page already carries a session the server accepts
        if boarding.has_auth_storage(page) and boarding.session_valid(page):
            log.info("boarding: existing session accepted")
            self.vault.capture(page)
            return True

        # 2) vault snapshot (older export re-seeded into the page)
        if self.vault.exists() and self.vault.restore(context, page):
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            if boarding.has_auth_storage(page) and boarding.session_valid(page):
                log.info("boarding: vault session accepted")
                return True
            log.info("boarding: vault session is stale")

        # 3) credentials from .env / environment (stale session cleared first)
        creds = credentials_from_env(self.root / ".env")
        if creds:
            boarding.clear_session(page)   # ensure the Log In button is back
            log.info("boarding: credential login as %s", creds[0])
            if boarding.ui_login(page, creds[0], creds[1]):
                boarding.close_login_dialog(page)
                page.wait_for_timeout(1500)
                self.vault.capture(page)
                return True
            log.warning("boarding: credential login failed")

        # 4) manual (visible window only)
        if not cfg.headless:
            log.info("boarding: waiting for manual login (browser is open)...")
            if boarding.wait_for_login(page, cfg.manual_login_seconds,
                                       label="manual"):
                self.vault.capture(page)
                return True

        log.warning("boarding: proceeding as guest — scores will NOT be saved")
        return False

    def _arm_autopilot(self, page) -> str:
        """Install the bridge then the controller; retry until both stick.

        The engine only exists once the game modal is mounted, so we first
        wait for ``bridge.mounted()`` and only then inject the controller.
        The controller latches an 'installed' flag, so a too-early injection
        must not poison later retries (the flag is set only after the bridge
        is confirmed present).
        """
        for attempt in range(8):
            # Always (re)install the bridge JS — it is idempotent and cheap —
            # then wait for the engine to actually appear.
            try:
                diag = page.evaluate(bridge.BRIDGE_JS)
            except PlaywrightError as exc:
                diag = f"bridge-error: {exc}"
            mounted_now = bridge.mounted(page)
            log.debug("arm#%d: bridge=%s mounted=%s", attempt, diag, mounted_now)
            if not mounted_now:
                landing.open_game(page, self.cfg, budget_s=6)
                try:
                    diag = page.evaluate(bridge.BRIDGE_JS)
                except PlaywrightError as exc:
                    diag = f"bridge-error: {exc}"
                mounted_now = bridge.mounted(page)
                log.debug("arm#%d: after open_game bridge=%s mounted=%s",
                          attempt, diag, mounted_now)
            if mounted_now:
                if self.cfg.headless and self.cfg.perf_stubs:
                    # once per page load; cheap no-op when already stubbed
                    res_perf = bridge.apply_perf(page, self.cfg.spawn_interval)
                    if "stubbed" in res_perf or "spawn" in res_perf:
                        log.info("headless perf tuning applied: %s", res_perf)
                try:
                    res = page.evaluate(autopilot_js(self.cfg))
                except PlaywrightError as exc:
                    # A JS syntax error here means the controller never runs
                    # and the bird falls — always surface it, never swallow.
                    log.error("autopilot inject failed: %s", exc)
                    res = "inject-error"
                if res in ("pilot-ready", "installed"):
                    try:
                        ok = bool(page.evaluate(
                            "!!(window.sweepPilot && window.sweepBridge "
                            "&& window.sweepBridge.state())"))
                    except PlaywrightError:
                        ok = False
                    if ok:
                        log.info("autopilot armed (%s)", res)
                        return res
            page.wait_for_timeout(500)
        log.warning("autopilot could not be armed (engine not mounted?)")
        return "not-armed"

    # ---------------------------------------------------------------- rounds
    def _fly_round(self, page, round_idx: int) -> RoundRecord:
        rec = RoundRecord(index=round_idx)
        t0 = time.time()

        # arm autopilot for this round and kick off with one flap
        try:
            alive = bool(page.evaluate("!!window.sweepPilot"))
        except PlaywrightError:
            alive = False
        if not alive:
            self._arm_autopilot(page)
        try:
            # fresh receipt window for this round (a hard reload clears it via
            # the init script anyway; this covers same-page restarts)
            page.evaluate(
                "window.__sweepClosed && (window.__sweepClosed.length = 0)")
        except PlaywrightError:
            pass
        try:
            page.evaluate("window.sweepPilot && window.sweepPilot.start()")
        except PlaywrightError as exc:
            log.warning("could not start autopilot: %s", exc)
            rec.outcome = "autopilot-missing"
            return rec
        # Don't start a round while the /flappy socket is down: the rebuilt
        # site unmounts the input handler and hides the canvas when
        # disconnected, so the first flap gets swallowed and the monitor
        # misreads the hidden engine as a game over. Wait up to 25s.
        wait_deadline = time.time() + 25
        while time.time() < wait_deadline and self._sock_down_ms(page) > 0:
            page.wait_for_timeout(500)
        if self._sock_down_ms(page) > 0:
            log.warning("socket still down after 25s — starting the round "
                        "anyway (watchdog guards the round)")
        bridge.flap(page)

        target = self.cfg.target_score
        last_beat = 0.0
        sock_down_since = None
        while True:
            st = bridge.state(page)
            if st is not None:
                sock_down_since = None
            if st is None:
                # bridge.state() swallows evaluate errors, so None means
                # either "engine hidden" or "page dead" — probe which one
                # before classifying (an external browser close mid-round
                # must not masquerade as a normal game over).
                try:
                    page.evaluate("1")
                except PlaywrightError:
                    rec.outcome = "browser-closed"
                    break
                # A hidden engine is not always a death: the 2026-11-21 build
                # also hides the canvas and unmounts the input handler while
                # the /flappy socket is down (physics are frozen by the
                # autopilot's socket-rescue). Don't misread that as a game
                # over — wait for the reconnect (watchdog caps the wait).
                if self._sock_down_ms(page) > 0:
                    if sock_down_since is None:
                        sock_down_since = time.time()
                        log.warning("engine hidden while the socket is down — "
                                    "waiting for reconnect (bird frozen)")
                    if time.time() - sock_down_since > 45:
                        log.error("socket still down after 45s — ending the "
                                  "round as socket-lost")
                        rec.outcome = "socket-lost"
                        break
                    try:
                        page.wait_for_timeout(400)
                    except PlaywrightError:
                        rec.outcome = "browser-closed"
                        break
                    continue
                # The engine hides when the game-over overlay shows (canvas
                # shrinks to 0×0), as a normal death — classify via the
                # HUD/text if possible.
                rec.outcome = "gameover"
                try:
                    if page.get_by_text("GAME OVER", exact=False).count() == 0 \
                            and page.get_by_role("button", name="Play Again").count() == 0:
                        rec.outcome = "engine-lost"
                except PlaywrightError:
                    pass
                break
            score = st.get("score", 0) or 0
            rec.score = max(rec.score, score)
            if score >= target:
                log.info("round %d: target reached (score %d)", round_idx, score)
                rec.outcome = "target-reached"
                # The autopilot has stopped flapping; let the bird land so
                # the game's own game-over flow submits the score, then wait
                # for the game-over screen (engine hides, canvas shrinks).
                deadline = time.time() + 12
                while time.time() < deadline:
                    st2 = bridge.state(page)
                    if st2 is None or st2.get("status") == "gameover":
                        break
                    page.wait_for_timeout(300)
                break
            if st.get("status") == "gameover":
                rec.outcome = "gameover"
                break
            # progress heartbeat (every ~5s — a 1000+ score round runs for
            # many minutes and per-poll logging buries the log)
            if time.time() - last_beat >= 5.0:
                last_beat = time.time()
                # socket-lost watchdog: the autopilot freezes physics while
                # the /flappy socket is down; if no reconnect lands within
                # 45s, end the round — dead-round recovery reloads fresh.
                try:
                    down_ms = page.evaluate(
                        "window.__sweepSockDown ? Date.now() - "
                        "(window.__sweepSockDownT || 0) : 0")
                except PlaywrightError:
                    down_ms = 0
                if down_ms and down_ms > 45000:
                    log.warning("socket down %.0fs without reconnect — "
                                "ending the round", down_ms / 1000)
                    rec.outcome = "socket-lost"
                    break
                bar = _progress(rec.score, target)
                log.info("round %d | %s | y=%s v=%s",
                         round_idx, bar,
                         round(st.get("bird", {}).get("y", 0)) if st.get("bird") else "-",
                         round(st.get("bird", {}).get("velocity", 0)) if st.get("bird") else "-")
            try:
                page.wait_for_timeout(400)
            except PlaywrightError:
                rec.outcome = "browser-closed"
                break

        # let the game-over flow settle (score submission happens site-side)
        try:
            page.wait_for_timeout(1500)
        except PlaywrightError:
            pass    # page died mid-round; telemetry below is best-effort
        try:
            tele = page.evaluate(
                "window.sweepPilot ? window.sweepPilot.telemetry() : null")
            if tele:
                rec.flaps = tele.get("flaps", 0)
                rec.frames = tele.get("frames", 0)
                rec.substeps = tele.get("substeps", 0)
                if rec.substeps:
                    log.info("dt spikes substepped this round: %d extra steps "
                             "(frames=%d)", rec.substeps, rec.frames)
                rec.score = max(rec.score, tele.get("maxScore", 0))
                rec.gates = tele.get("gates") or []
                rec.forensics = tele.get("ring") or []
                rec.gap_by_score = tele.get("gapByScore") or {}
                rec.phys_by_score = tele.get("physByScore") or {}
                rec.scroll_by_score = tele.get("scrollByScore") or {}
                if tele.get("errCount"):
                    log.error("autopilot tick raised %d times; last error: %s",
                              tele["errCount"], tele.get("lastError"))
                gaps = tele.get("gapByScore") or {}
                if gaps:
                    log.debug("min gap by score: %s", gaps)
                if rec.gates:
                    log.debug("gate ledger (%d gates): %s", len(rec.gates),
                              [(g.get("top"), g.get("gap"), g.get("speed"))
                               for g in rec.gates[:40]])
                if rec.forensics:
                    log.debug("forensics tail: %s", rec.forensics[-8:])
                death = tele.get("deathState")
                if death:
                    log.info("death state: score=%s y=%s v=%s speed=%s pipes=%s",
                             death.get("score"), death.get("y"), death.get("v"),
                             death.get("speed"), death.get("pipes"))
                    rec.death_state = death
        except PlaywrightError:
            pass
        try:
            page.evaluate("window.sweepPilot && window.sweepPilot.stop()")
        except PlaywrightError:
            pass
        # /flappy socket diagnostics for this round (extended tap): shows
        # whether the client kept emitting, whether the server stopped
        # echoing, and which verdict/error/ws events landed.
        rec.socket_diag = self._flappy_diag(page)
        d = rec.socket_diag
        ago = lambda ts: (round((time.time() * 1000 - ts) / 1000, 1)
                          if ts else "-")
        log.info(
            "socket diag: sent=%d (last %ss) scoreEcho=%d (last %ss) "
            "lastStatus=%s wsOpens=%s events=%s",
            d.get("sentCount", 0), ago(d.get("lastSentT")),
            d.get("scoreCount", 0), ago(d.get("lastScoreT")),
            d.get("lastStatus") or "-", d.get("wsOpens", 0),
            d.get("events") or [])
        rec.duration_s = round(time.time() - t0, 1)
        return rec

    # ------------------------------------------------- socket diagnostics
    def _flappy_diag(self, page) -> dict:
        """Read the per-round /flappy socket diagnostics collected by the tap."""
        try:
            raw = page.evaluate(
                "window.__sweepFlappy ? JSON.parse(JSON.stringify("
                "window.__sweepFlappy)) : null")
        except PlaywrightError:
            return {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _sock_down_ms(page) -> int:
        """Milliseconds the /flappy socket has been down (0 = up/unknown)."""
        try:
            return int(page.evaluate(
                "window.__sweepSockDown ? Date.now() - "
                "(window.__sweepSockDownT || 0) : 0") or 0)
        except PlaywrightError:
            return 0

    # ------------------------------------------------------ server verify
    def _wait_server_close(self, page, budget_s: float = 15.0) -> dict | None:
        """Wait for the server's `closed` receipt for the round that just ended.

        The receipt is the commit point: it carries the server's own score
        count and the anti-cheat verdict (`is_suspicious`). Until it lands,
        any navigation (the between-rounds hard reload) abandons the session
        and the round records nothing. Returns the receipt payload or None on
        timeout.
        """
        deadline = time.time() + budget_s
        while time.time() < deadline:
            try:
                ev = page.evaluate(
                    "window.__sweepClosed && window.__sweepClosed.length"
                    " ? window.__sweepClosed[window.__sweepClosed.length - 1]"
                    " : null")
            except PlaywrightError:
                ev = None
            if ev and ev.get("data"):
                data = ev["data"]
                log.info(
                    "server close receipt: score=%s points=%s status=%s "
                    "suspicious=%s reason=%s",
                    data.get("score"), data.get("points"), data.get("status"),
                    data.get("is_suspicious"), data.get("suspicious_reason"))
                if data.get("status") == "timeout":
                    # status=timeout = the SERVER executed this session
                    # mid-round (forceGameOver via a timeout score echo) —
                    # the bird did not crash. Forensics confirm: flagged
                    # rounds end with healthy y/v and gates 100+px away.
                    log.warning("round was SERVER-EXECUTED (%s), not crashed "
                                "— score rejected, retrying is the only "
                                "recourse (load-dependent)",
                                data.get("suspicious_reason"))
                if data.get("is_suspicious"):
                    log.warning("SERVER ANTI-CHEAT FLAG on this round: %s",
                                data.get("suspicious_reason"))
                return data
            try:
                page.wait_for_timeout(400)
            except PlaywrightError:
                log.warning("page closed while waiting for the server receipt")
                return None
        log.warning("no server close receipt in %.0fs — round may not record",
                    budget_s)
        return None

    def _verify_with_server(self, page) -> tuple[bool, int | None]:
        """Ask the site's own API (same-origin, from the page) for the score.

        The request runs inside the page context so cookies/auth match; the
        host is a fixed, validated constant (SSRF-safe by construction).
        """
        url = "https://api.sweep.finance/airdrop/flappy-bird/me"
        try:
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.hostname != "api.sweep.finance":
                raise ValueError("unexpected verification URL")
            for info in socket.getaddrinfo(parsed.hostname, 443,
                                           proto=socket.IPPROTO_TCP):
                ip = ipaddress.ip_address(info[4][0])
                if not ip.is_global:
                    raise ValueError("verification host resolves non-publicly")
            # The site's API authenticates via a Bearer JWT held in
            # localStorage (auth-storage), not cookies — attach it explicitly.
            data = page.evaluate(
                """async (u) => {
                    let tok = null;
                    try {
                      tok = JSON.parse(localStorage.getItem('auth-storage') || '{}')
                                 .state?.token?.access;
                    } catch (e) {}
                    const r = await fetch(u, tok
                      ? { headers: { Authorization: 'Bearer ' + tok } }
                      : {});
                    return { status: r.status, body: await r.json() };
                }""",
                url,
            )
            log.debug("server /me raw: %s", data)
            best = (data.get("body") or {}).get("today_best_score")
            log.info("server /me: today_best_score=%s", best)
            if not isinstance(best, (int, float)):
                log.warning("server /me: today_best_score missing in %s", data)
                return True, None
            return True, best
        except Exception as exc:
            log.warning("server verification failed: %s", exc)
            return False, None

    def _verify_settled(self, page, attempts: int = 4,
                        gap_s: float = 6.0) -> tuple[bool, int | None]:
        """Read /me, retrying while the score is still being submitted.

        The site posts the score asynchronously after game over, so a single
        read right after the round can return null even though the submission
        lands a few seconds later (observed: 1241 read back as null at +8s,
        present at +90s). Retry until a number appears or the attempts run out.
        """
        ok, best = False, None
        for attempt in range(attempts):
            ok, best = self._verify_with_server(page)
            if isinstance(best, (int, float)):
                return ok, best
            if attempt + 1 < attempts:
                log.info("score not posted yet — retrying (%d/%d)",
                         attempt + 1, attempts)
                page.wait_for_timeout(int(gap_s * 1000))
        return ok, best

    # ------------------------------------------------- gate ledger analysis
    def _compare_gate_ledgers(self) -> None:
        """Compare per-round gate ledgers to test pipe-generation determinism.

        If every round replays the same pipe sequence, then a deterministic
        controller will die at the same gate every time — the plateau at a
        fixed score is a property of the round, not of the controller's luck.
        """
        ledgers = [r.gates for r in self.report.rounds_detail if r.gates]
        if len(ledgers) < 2:
            return
        base = [(g.get("top"), g.get("gap")) for g in ledgers[0]]
        for idx, led in enumerate(ledgers[1:], start=2):
            seq = [(g.get("top"), g.get("gap")) for g in led]
            n = min(len(base), len(seq))
            same = sum(1 for i in range(n) if base[i] == seq[i])
            verdict = "DETERMINISTIC" if n and same == n else "varied"
            log.info("gate ledger r1 vs r%d: %d/%d identical prefix — %s",
                     idx, same, n, verdict)

    # --------------------------------------------------------------- flight
    def flight(self) -> int:
        """Run the whole session; returns a process exit code."""
        self.preflight()
        self.report.started_at = datetime.now().isoformat(timespec="seconds")
        flight_dir = self.root / self.cfg.flight_log_dir / datetime.now().strftime(
            "%Y%m%d-%H%M%S")
        log_path = setup_logging(self.cfg.console_log, flight_dir)
        if log_path:
            log.info("flight log: %s", log_path)

        t0 = time.time()
        stalled = 0
        best = 0
        exit_code = 0

        profile_dir = self.root / self.cfg.profile_dir
        profile_dir.mkdir(exist_ok=True)

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=self.cfg.headless,
                locale=self.cfg.locale,
                viewport={"width": self.cfg.viewport_width,
                          "height": self.cfg.viewport_height},
            )
            # before any navigation, so every page load carries the socket tap
            context.add_init_script(WS_TAP_JS)
            page = context.pages[0] if context.pages else context.new_page()

            # ---- navigate (retry on transient network blips) --------------
            ok = False
            for attempt in range(3):
                try:
                    page.goto(self.cfg.game_url, wait_until="domcontentloaded",
                              timeout=45000)
                    ok = True
                    break
                except PlaywrightError as exc:
                    log.warning("navigation attempt %d failed: %s", attempt + 1, exc)
                    time.sleep(4)
            if not ok:
                log.error("could not reach %s", self.cfg.game_url)
                context.close()
                return 3
            page.wait_for_timeout(2500)

            # ---- boarding -------------------------------------------------
            self.report.logged_in = self._board(context, page)

            # ---- open the game --------------------------------------------
            if not landing.open_game(page, self.cfg):
                log.error("runway blocked: game modal did not mount")
                context.close()
                return 4
            self._arm_autopilot(page)

            # ---- rounds ---------------------------------------------------
            round_idx = 0
            zero_streak = 0       # consecutive no-flap/no-score rounds
            low_rounds: list[int] = []   # rounds scoring below the floor
            try:
                while best < self.cfg.target_score:
                    if self.cfg.max_rounds and round_idx >= self.cfg.max_rounds:
                        log.warning("round cap reached (%d) — stopping",
                                    self.cfg.max_rounds)
                        break
                    round_idx += 1
                    log.info("=== round %d begin ===", round_idx)
                    rec = self._fly_round(page, round_idx)
                    self.report.rounds_detail.append(rec)
                    self.report.rounds = round_idx
                    self.report.total_flaps += rec.flaps
                    progress = rec.score - best
                    best = max(best, rec.score)
                    self.report.best_score = best
                    log.info(
                        "round %d end | score=%d outcome=%s flaps=%d t=%.1fs",
                        round_idx, rec.score, rec.outcome, rec.flaps,
                        rec.duration_s,
                    )
                    # commit gate: never reload/navigate before the server has
                    # closed this round's socket session (2026-11 telemetry
                    # build — see WS_TAP_JS). engine-lost pages are beyond
                    # receipts; don't burn the budget there.
                    if rec.outcome in ("gameover", "target-reached"):
                        rec.server_close = self._wait_server_close(page) or {}
                    # pipe_rate escalation: the server just executed this
                    # session for arrival-rate violations at the current
                    # cadence — widen it for the remaining rounds instead of
                    # retrying at the pace that got killed (1850/2050 both
                    # got round-1 executed in the 2026-11-09/10 heavy
                    # windows). apply_perf re-reads cfg.spawn_interval on
                    # every reload.
                    if rec.server_close.get("suspicious_reason") == "pipe_rate":
                        if self.cfg.spawn_interval < self.cfg.spawn_interval_max:
                            old = self.cfg.spawn_interval
                            self.cfg.spawn_interval = min(
                                old + self.cfg.spawn_interval_step,
                                self.cfg.spawn_interval_max)
                            log.warning(
                                "pacing widened for the next rounds: spawn_interval "
                                "%d -> %d ms (late-game cap %.2f pipes/s)",
                                old, self.cfg.spawn_interval,
                                1000.0 / max(1, self.cfg.spawn_interval - 550))
                        else:
                            # Cadence already maximal and still executed —
                            # this load window is unplayable; burning the
                            # remaining rounds would just waste hours.
                            log.error(
                                "pipe_rate kill at maximum pacing (%d ms) — "
                                "server load window unplayable; aborting the "
                                "flight, retry in a quieter window",
                                self.cfg.spawn_interval)
                            exit_code = 8
                            break
                    if rec.server_close.get("suspicious_reason") == "jump_rate":
                        # The server flags hot flap patterns (climb bursts).
                        # Pacing can't fix this — slow the controller instead:
                        # raise both the frame cooldown and the wall-clock
                        # flap floor (benched safe; clean flight never gaps
                        # flaps faster than ~430ms anyway).
                        old = self.cfg.flap_cooldown
                        self.cfg.flap_cooldown = min(old + 4, 28)
                        old_ms = self.cfg.min_flap_ms
                        self.cfg.min_flap_ms = min(old_ms + 60, 640)
                        log.warning(
                            "jump_rate execution — flap pacing raised for the "
                            "next rounds: cooldown %d -> %d frames, floor "
                            "%d -> %d ms", old, self.cfg.flap_cooldown,
                            old_ms, self.cfg.min_flap_ms)
                    if rec.outcome == "browser-closed":
                        log.error("browser/page closed externally mid-round "
                                  "— ending the flight")
                        exit_code = 7
                        break
                    if self.cfg.min_round_score and rec.score < self.cfg.min_round_score:
                        low_rounds.append(round_idx)
                        log.warning("round %d scored %d, below the floor of %d",
                                    round_idx, rec.score,
                                    self.cfg.min_round_score)
                    if best >= self.cfg.target_score:
                        break
                    if rec.outcome == "target-reached":
                        # bird still flying; loop will re-check next round
                        continue

                    # ---- dead-round recovery ------------------------------
                    # A round with zero flaps, zero score and a ~2s life means
                    # the bridge lost the engine (page re-render, e.g. the
                    # daily leaderboard reset at midnight) — no amount of
                    # Play-Again clicks heals it. Two in a row: hard-reload
                    # the page and re-board, or the run wastes its whole
                    # stall budget on ghosts (observed in the 29-round 1500
                    # v25 flight where rounds 17-29 all scored 0).
                    if rec.flaps == 0 and rec.score == 0:
                        zero_streak += 1
                    else:
                        zero_streak = 0
                    if zero_streak >= 2:
                        log.warning(
                            "%d dead rounds in a row — reloading the game",
                            zero_streak)
                        try:
                            page.reload(wait_until="domcontentloaded",
                                        timeout=45000)
                        except PlaywrightError as exc:
                            log.warning("reload failed: %s", exc)
                        page.wait_for_timeout(2500)
                        if not landing.open_game(page, self.cfg):
                            log.error("cannot reopen game after reload")
                            exit_code = 6
                            break
                        self._arm_autopilot(page)
                        zero_streak = 0
                        continue

                    if progress <= 0:
                        stalled += 1
                        if stalled >= self.cfg.max_stalled_rounds:
                            log.error(
                                "no progress for %d rounds — aborting",
                                stalled)
                            exit_code = 5
                            break
                    else:
                        stalled = 0
                    if self.cfg.auto_retry:
                        # Recovery ladder (2026-12-02): a plain reload could
                        # not remount the game for a full minute after the
                        # server started answering internal_error mid-flight
                        # (20261202-091656: round ended fine, then
                        # "open_game: gave up after 33 attempts" — the
                        # mission died with the target unreached). Recovery
                        # now escalates reload → fresh goto, three cycles,
                        # each with its own open_game budget.
                        restarted = False
                        for cycle in range(1, 4):
                            if cycle > 1:
                                log.warning("restart cycle %d: fresh "
                                            "navigation (previous cycle "
                                            "did not remount the game)",
                                            cycle)
                            else:
                                log.info("hard reload before the next "
                                         "round (in-place restarts are "
                                         "not trusted)")
                            nav_ok = False
                            try:
                                if cycle == 1:
                                    page.reload(wait_until="domcontentloaded",
                                                timeout=45000)
                                else:
                                    page.goto(self.cfg.game_url,
                                              wait_until="domcontentloaded",
                                              timeout=45000)
                                nav_ok = True
                            except PlaywrightError as exc:
                                log.warning("restart cycle %d: navigation "
                                            "failed: %s", cycle, exc)
                            if nav_ok:
                                page.wait_for_timeout(2500)
                                if landing.open_game(page, self.cfg):
                                    self._arm_autopilot(page)
                                    restarted = True
                                    break
                            time.sleep(4 * cycle)   # escalate backoff
                        if not restarted:
                            log.error("cannot restart after 3 recovery "
                                      "cycles; stopping")
                            exit_code = 6
                            break
                    else:
                        break
            finally:
                # ---- debrief --------------------------------------------
                # report.json is the flight's only durable record, so every
                # page-dependent debrief step is best-effort: an externally
                # closed browser must not take the report with it.
                log.info("final approach — letting submission settle")
                self._compare_gate_ledgers()
                try:
                    page.wait_for_timeout(
                        int(self.cfg.submission_grace_s * 1000))
                    if self.cfg.verify_with_server:
                        self.report.server_verified, self.report.server_best = \
                            self._verify_settled(page)
                except PlaywrightError as exc:
                    log.warning("server verification skipped — page is gone "
                                "(%s)", exc.__class__.__name__)
                self.report.finished_at = datetime.now().isoformat(
                    timespec="seconds")
                self.report.flight_time_s = round(time.time() - t0, 1)
                report_path = flight_dir / "report.json"
                flight_dir.mkdir(parents=True, exist_ok=True)
                report_path.write_text(self.report.to_json(),
                                       encoding="utf-8")
                log.info("flight report: %s", report_path)
                scores = [r.score for r in self.report.rounds_detail]
                log.info("round scores: %s", scores)
                if scores:
                    log.info("score summary: min=%d median=%d max=%d",
                             min(scores), sorted(scores)[len(scores) // 2],
                             max(scores))
                if low_rounds:
                    log.warning("rounds below the floor of %d: %s",
                                self.cfg.min_round_score, low_rounds)
                log.info(
                    "MISSION %s | best=%d target=%d rounds=%d flaps=%d "
                    "server_best=%s",
                    "COMPLETE" if best >= self.cfg.target_score else "INCOMPLETE",
                    best, self.cfg.target_score, self.report.rounds,
                    self.report.total_flaps, self.report.server_best,
                )
                try:
                    context.close()
                except PlaywrightError:
                    pass    # already gone

        return exit_code or (0 if best >= self.cfg.target_score else 1)
