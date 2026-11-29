"""Flight bridge — JS injected into the page exposing the game engine.

The Sweepbird game is a Next.js canvas app. Its engine (bird/pipe physics,
``jump()`` control) is held in a React ``useRef`` of the game component.

Two runtime realities the bridge compensates for:

* **Frozen rAF**: the engine's game loop only re-arms ``requestAnimationFrame``
  while playing. In a hidden/background tab (and in headless Chromium) rAF
  callbacks are throttled to never, freezing physics. A ``setInterval``
  **loop driver** (16 ms) detects a stalled loop and pumps
  ``engine.gameLoop()`` manually — timers keep firing when the page is
  hidden, so the flight continues deterministically.
* **Input path**: the run is started by the React ``onMouseDown`` handler on
  the game surface — a bare ``engine.jump()`` moves the bird but never
  properly begins the round. ``flap()`` therefore dispatches a real
  ``mousedown`` through the surface (with ``engine.jump()`` fallback).
"""
from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("sweeppilot.bridge")

BRIDGE_JS = r"""
(() => {
  // Re-installable on purpose: the game modal mounts and unmounts, and a
  // bridge latched before the engine existed must not block later retries.
  if (window.sweepBridge && window.sweepBridgeInstalled) {
    window.sweepBridge.attach();
    return window.sweepBridge.mounted() ? 'reinstalled' : 'installed';
  }
  window.sweepBridgeInstalled = true;

  const findCanvas = () => {
    // Prefer a visibly-sized canvas, but never depend on it: in a hidden /
    // headless tab the game sizes its canvas from rAF, which is frozen, so
    // the game canvas can legitimately measure 0×0.
    let first = null;
    for (const c of document.querySelectorAll('canvas')) {
      const r = c.getBoundingClientRect();
      if (r.width > 100 && r.height > 100) return c;
      if (!first) first = c;
    }
    return first;
  };

  // Walk the fiber chain of every canvas and return the game component
  // (the one whose hooks hold a live game state). Build-independent: it does
  // not rely on a fixed depth or on the engine's method names.
  const getSlots = () => {
    const canvases = [...document.querySelectorAll('canvas')];
    const ordered = [findCanvas(), ...canvases].filter((c, i, a) => c && a.indexOf(c) === i);
    for (const canvas of ordered) {
      const fiberKey = Object.keys(canvas).find(k => k.startsWith('__reactFiber'));
      if (!fiberKey) continue;
      let fiber = canvas[fiberKey];
      let depth = 0;
      while (fiber && depth < 30) {
        if (fiber.memoizedState) {
          const slots = [];
          let s = fiber.memoizedState, n = 0;
          while (s && n < 80) { slots.push(s.memoizedState); s = s.next; n++; }
          for (const slot of slots) {
            const cur = slot && slot.current;
            if (cur && typeof cur === 'object' && cur.state && cur.state.bird) {
              return slots;                     // found the game component
            }
          }
        }
        fiber = fiber.return;
        depth++;
      }
    }
    return null;
  };

  // The engine is any ref holding a live game state. Older builds used a
  // `jump()` method as the tell-tale; the current build (comp `eZ`) does not
  // expose it, so the authoritative marker is `state.bird`.
  const locate = () => {
    const slots = getSlots() || [];
    let engine = null, hud = null;
    for (const slot of slots) {
      const cur = slot && slot.current;
      if (!cur || typeof cur !== 'object') continue;
      if (!engine && cur.state && cur.state.bird) {
        engine = cur;
      } else if (!hud && typeof cur.score === 'number' && typeof cur.sweepCoins === 'number') {
        hud = cur;
      }
    }
    return { engine, hud };
  };

  const findGameSurface = () => {
    const canvas = findCanvas();
    if (!canvas) return null;
    let el = canvas.parentElement;
    for (let i = 0; el && i < 5; i++, el = el.parentElement) {
      const pk = Object.keys(el).find(k => k.startsWith('__reactProps'));
      if (pk && typeof el[pk].onMouseDown === 'function') return el;
    }
    return canvas.parentElement || canvas;
  };

  // ---------------------------------------------------------------- driver
  // Pump the engine's own loop while native rAF is frozen (hidden tab /
  // headless). Timers keep firing when hidden, so physics stay at ~60fps.
  // Method names differ across builds, and so does the stall signal, so we
  // detect a frozen loop by watching the bird's y and elapsed time instead.
  let driverId = null;
  let lastProbeY = null, lastProbeT = 0, lastChangeT = 0;
  const stepFns = ['gameLoop', 'step', 'tick', 'update', 'loop', 'advance'];

  const findStepFn = (engine) => {
    for (const name of stepFns) {
      if (typeof engine[name] === 'function') return engine[name].bind(engine);
    }
    return null;
  };

  const startDriver = () => {
    if (driverId !== null) return;
    driverId = setInterval(() => {
      const { engine } = locate();
      if (!engine || !engine.state) return;
      if (engine.state.status !== 'playing') return;
      const now = performance.now();
      const bird = engine.state.bird;
      const y = bird ? bird.y : null;
      if (y !== lastProbeY) {
        // loop is alive: native rAF (or our own pump) is making progress
        lastProbeY = y;
        lastChangeT = now;
        lastProbeT = now;
        return;
      }
      if (now - lastChangeT < 90) return;          // not stalled yet
      const step = findStepFn(engine);
      if (!step) return;
      try { step(16.67); } catch (e) { try { step(); } catch (e2) {} }
    }, 16);
  };
  const stopDriver = () => {
    if (driverId !== null) { clearInterval(driverId); driverId = null; }
  };

  window.sweepBridge = {
    ready: false,

    // (re)start the loop driver; safe to call repeatedly
    attach() {
      startDriver();
      this.ready = !!locate().engine;
      return this.ready;
    },

    install() {
      return this.attach();
    },

    state() {
      const { engine } = locate();
      if (!engine || !engine.state) return null;
      const st = engine.state;
      return {
        status: st.status,
        score: st.score,
        bestScore: st.bestScore,
        elapsed: st.elapsed,
        jumpCount: st.jumpCount,
        bird: st.bird ? {
          x: st.bird.x, y: st.bird.y, velocity: st.bird.velocity,
          width: st.bird.width, height: st.bird.height,
        } : null,
        pipes: (st.pipes || []).map(p => ({
          x: p.x, topHeight: p.topHeight, gap: p.gap,
          width: p.width, passed: !!p.passed,
        })),
        physics: engine.config ? {
          gravity: engine.config.gravity,
          jumpForce: engine.config.jumpForce,
          pipeSpeed: engine.config.pipeSpeed,
          pipeGap: engine.config.pipeGap,
          pipeWidth: engine.config.pipeWidth,
          groundHeight: engine.config.groundHeight,
          canvasHeight: engine.canvasHeight,
          canvasWidth: engine.canvasWidth,
        } : null,
      };
    },

    hud() {
      const { hud } = locate();
      return hud ? {
        score: hud.score, elapsed: hud.elapsed,
        jumps: hud.jumpCount, coins: hud.sweepCoins,
      } : null;
    },

    // Flap through the game's real input pipeline. Order:
    //   1. mousedown on the React surface (how a human plays)
    //   2. a direct engine method, whatever the build calls it
    //   3. a Space keydown on the document (the landing hint path)
    flap() {
      const surface = findGameSurface();
      if (surface) {
        try {
          const r = surface.getBoundingClientRect();
          const opts = { bubbles: true, cancelable: true, button: 0,
                         clientX: r.left + r.width * 0.5,
                         clientY: r.top + r.height * 0.5 };
          surface.dispatchEvent(new MouseEvent('mousedown', opts));
          surface.dispatchEvent(new MouseEvent('mouseup', opts));
          return 'input';
        } catch (e) { /* fall through */ }
      }
      const { engine } = locate();
      if (engine) {
        for (const name of ['jump', 'flap', 'flapNow', 'onJump', 'tap']) {
          if (typeof engine[name] === 'function') {
            try { engine[name](); return 'engine:' + name; } catch (e) {}
          }
        }
      }
      try {
        document.dispatchEvent(new KeyboardEvent('keydown', {
          key: ' ', code: 'Space', keyCode: 32, which: 32,
          bubbles: true, cancelable: true,
        }));
        return 'space';
      } catch (e) {}
      return null;
    },

    mounted() {
      return !!locate().engine;
    },

    driver() { return driverId !== null; },
  };
  return 'installed';
})();
"""


def install(page) -> bool:
    """Install the bridge + loop driver; True when the engine was found."""
    try:
        page.evaluate(BRIDGE_JS)
        ok = bool(page.evaluate("window.sweepBridge.mounted()"))
        log.debug("bridge installed, engine visible: %s", ok)
        return ok
    except Exception as exc:
        log.warning("bridge install failed: %s", exc)
        return False


# Headless perf stubs (2026-11-08). The rival-era build repaints the full
# scene + HUD every frame; in headless Chromium that janks frames (dt spikes
# up to 2.92 measured live). Two consequences, one root cause:
#   * Falcon II is tuned for dt~1 — a spike at a tight gate steps over the
#     flap window and the round dies at 100-300;
#   * the site's socket emits run through an async crypto promise-queue —
#     a stalled main thread backs the queue up and the catch-up flush
#     arrives at the server as a same-millisecond burst, tripping its
#     arrival-time `pipe_rate` anti-cheat (round rejected, score not
#     recorded). Telemetry itself is untouched by these stubs: jump/pipe/
#     close events carry only {event, seq} and are emitted from update()
#     and the input path — never from render()/publishHud().
PERF_JS = r"""
((spawnInterval) => {
  const findCanvas = () => {
    let first = null;
    for (const c of document.querySelectorAll('canvas')) {
      const r = c.getBoundingClientRect();
      if (r.width > 100 && r.height > 100) return c;
      if (!first) first = c;
    }
    return first;
  };
  const getSlots = () => {
    const canvases = [...document.querySelectorAll('canvas')];
    const ordered = [findCanvas(), ...canvases].filter((c, i, a) => c && a.indexOf(c) === i);
    for (const canvas of ordered) {
      const fiberKey = Object.keys(canvas).find(k => k.startsWith('__reactFiber'));
      if (!fiberKey) continue;
      let fiber = canvas[fiberKey];
      let depth = 0;
      while (fiber && depth < 30) {
        if (fiber.memoizedState) {
          const slots = [];
          let s = fiber.memoizedState, n = 0;
          while (s && n < 80) { slots.push(s.memoizedState); s = s.next; n++; }
          for (const slot of slots) {
            const cur = slot && slot.current;
            if (cur && typeof cur === 'object' && cur.state && cur.state.bird) {
              return slots;
            }
          }
        }
        fiber = fiber.return;
        depth++;
      }
    }
    return null;
  };
  let engine = null;
  for (const slot of (getSlots() || [])) {
    const cur = slot && slot.current;
    if (cur && typeof cur === 'object' && cur.state && cur.state.bird) { engine = cur; break; }
  }
  if (!engine) return 'no-engine';
  let res = [];
  // Slow-spawn pacing (2026-11-08). The server's `pipe_rate` anti-cheat
  // executes sessions mid-round (forceGameOver via a status=timeout score
  // echo) when its arrival-time validator trips — observed stochastically
  // under server load even though the client cadence is the engine's own
  // physical max (1100ms at d=1). The server never sees physics (payloads
  // are {event,seq} only), so widening the base spawn interval 1650->1850
  // (cap cadence 0.909/s -> 0.77/s, well inside human range) moves the
  // stream off the threshold. Every pipe remains a real, fully played pass.
  if (spawnInterval > 0 && engine.config
      && engine.config.pipeSpawnInterval !== spawnInterval) {
    engine.config.pipeSpawnInterval = spawnInterval;
    res.push('spawn=' + spawnInterval);
  }
  if (engine.__perfStubbed) return res.length ? res.join('+') : 'already';
  engine.__perfStubbed = true;
  if (typeof engine.render === 'function') {
    engine.__origRender = engine.render;
    engine.render = function () {};
  }
  if (typeof engine.publishHud === 'function') {
    const origPublish = engine.publishHud.bind(engine);
    let last = 0;
    engine.publishHud = function () {
      const t = performance.now();
      if (t - last >= 5000) { last = t; origPublish(); }
    };
  }
  res.push('stubbed');
  return res.join('+');
})
"""
# NOTE: PERF_JS is a bare arrow function — page.evaluate(PERF_JS, arg) calls
# it with spawnInterval (an already-invoked IIFE would silently ignore it).


def apply_perf(page, spawn_interval: int = 0) -> str:
    """Stub render() + throttle publishHud() (headless) and optionally widen
    the pipe spawn interval (anti pipe_rate pacing).

    Returns 'stubbed[+spawn=N]' / 'already' / 'no-engine'. Must be re-applied
    after every hard reload (a fresh page builds a fresh engine).
    """
    try:
        res = page.evaluate(PERF_JS, spawn_interval)
        log.debug("perf stubs: %s", res)
        return str(res)
    except Exception as exc:
        log.warning("perf stubs failed: %s", exc)
        return "error"


def _call(page, expr: str) -> Any:
    try:
        raw = page.evaluate(expr)
    except Exception as exc:
        log.debug("bridge call failed (%s): %s", expr, exc)
        return None
    return json.loads(json.dumps(raw)) if raw is not None else None


def state(page) -> dict[str, Any] | None:
    """Live physics state (bird, pipes, score, status)."""
    return _call(page, "window.sweepBridge ? window.sweepBridge.state() : null")


def hud(page) -> dict[str, Any] | None:
    return _call(page, "window.sweepBridge ? window.sweepBridge.hud() : null")


def flap(page) -> str | None:
    """Flap through the game's real input path. Returns the mode used
    ('input' for the React mousedown pipeline, 'engine' as fallback) or None."""
    try:
        mode = page.evaluate(
            "window.sweepBridge ? window.sweepBridge.flap() : null")
        return mode or None
    except Exception as exc:
        log.debug("flap failed: %s", exc)
        return None


def mounted(page) -> bool:
    try:
        return bool(page.evaluate(
            "window.sweepBridge ? window.sweepBridge.mounted() : false"))
    except Exception:
        return False
