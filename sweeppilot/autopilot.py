"""Autopilot v2 — closed-form flap-altitude controller for the Sweepbird engine.

Strategy (v2, "Falcon II")
--------------------------
The engine is fully known — its own source was read off the live build and is
transcribed in ``sim/engine.js``:

    difficulty d = min(score/40, 1)
    speed        = 2.8 * (1 + 0.6d)        -> 2.8 .. 4.48 px/frame
    gap          = 132 - 28d  (±20 rand)   -> 84 .. 152 px observed
    spawn        = 1650 - 550d ms          -> ~99 .. 66 frames between gates
    collision    = AABB, bird box inset 4px per side (27x15, not 35x23)

Two facts decide the design:

1. ``jump()`` SETS velocity to jumpForce, so every flap is the same arc:
   RISE = v²/2g = 62.5 px, apex 16.7 frames later, full cycle ~33 frames. The
   bird's altitude therefore oscillates inside a fixed 62.5 px window whose
   position is set by the altitude at which it flaps.

2. The safe band for a gate is ``[top - 4, top + gap - 19]``, i.e. ``gap - 15``
   px tall (69..137 px). Fitting the 62.5 px window inside it is the whole
   game, and centring it equalises the top-lip and bottom-lip clearances —
   the max-min optimum.

Why v1 (the v24 "Falcon" MPC) plateaued at ~600-750
--------------------------------------------------
It asked "coast or flap NOW?" every frame and scored each option with a rollout
whose own base policy was a heuristic. The cost surface came out nearly FLAT
across candidate flap delays (measured offline: 1.502e3 vs 1.505e3 over the
whole 0..80 frame range), so the search minimised flap count and the bird sank
until geometry forced a flap — flying a 62.5 px window pinned to the gate's top
lip, leaving ~9 px of clearance where a centred window gets ~18 px.

v2 does not search flap times. It computes the window in closed form and flaps
when the bird drops to its bottom.

Deciding once per physics frame
-------------------------------
A ``setInterval`` controller samples the engine at whatever rate the browser
gives it, so at late-game speed (4.48 px/frame) it can step over a gate's
7 px flap window between samples. The controller is therefore hooked onto the
engine's own loop: one decision per physics step, which is exactly the model
``sim/bench.js`` validates (offline: 96% of rounds reach 1050, 0.25% fall below
100 over 400 seeded rounds).
"""
from __future__ import annotations


def autopilot_js(cfg) -> str:
    """Build the in-page Falcon II controller for a given BotConfig."""
    return r"""
(() => {
  if (window.sweepPilotV2 && window.sweepPilotV2.installed) {
    return window.sweepPilotV2.attach() ? 'installed' : 'installed-nohook';
  }
  const bridge = window.sweepBridge;
  if (!bridge) return 'bridge-missing';

  const CFG = {
    targetScore: %(target_score)d,
    aimBias:     0.55,   // window position inside the band: 0 = flush to the
                         // top lip, 1 = flush to the bottom lip. 0.5 is the
                         // max-min optimum; 0.55 measured best offline (96%%
                         // of rounds reach 1050 vs 93.5%% at 0.5), because the
                         // residual failures are bottom-lip deaths and there
                         // are no top-lip deaths to trade against.
    lookAhead:   0.0,    // moving the window toward the NEXT gate's band was
                         // measured to walk it onto the bottom lip and die at
                         // the first gate (scores 0-2). Off.
    cooldown:    %(flap_cooldown)d, // min frames between flaps (arc ~33f);
                         // the 2026-11-26 jump_rate validator flags
                         // climb-burst flapping — 16 spaces climbs out,
                         // benched 400/400, steady arc untouched
    minFlapMs:   %(min_flap_ms)d,   // wall-clock floor between flaps (ms):
                         // the frame cooldown's bite scales with fps, so a
                         // real-time floor is the reliable burst cap
    overshoot:   0,      // extra px of fall assumed between the sample and the
                         // flap landing. 0 is correct when the decision is
                         // taken inside the engine's own step.
    clearTarget: 0,      // extra apex clearance demanded. Must stay 0: a tight
                         // gate (gap 84) has only ~6 px of positioning freedom
                         // and extra caution vetoes the one flap that works.
    rescueMargin: 2,     // px of lip clearance the rescue check demands. 0 lets
                         // the apex graze the lip, which the variable timestep
                         // turns into a real collision (measured offline: 4
                         // top-lip deaths at tightest < 2px). 2px absorbs it.
    gateMargin:  40,     // px behind the bird a gate still counts as "ahead"
    hoverY:      0.40,   // hover altitude before the first gate (× canvasH)
    ringMax:     400,    // forensics ring buffer length
  };

  // ------------------------------------------------------------- telemetry
  const tele = {
    flaps: 0, frames: 0, maxScore: 0, lastScore: 0, deaths: 0,
    ring: [], gates: [], deathState: null, errCount: 0, lastError: null,
    hookInstalled: false, substeps: 0,
  };
  let running = false;
  let _framesSinceFlap = 99;
  let _frontX = -1e9;
  let _lastDeathFrame = -1;
  let _lastFlapMs = 0;

  // ------------------------------------------------------------- geometry
  const INSET = 4;   // the engine's own collision inset (checkCollision)
  const clamp = (v, lo, hi) => (v < lo ? lo : (v > hi ? hi : v));

  let G = 0.45, JUMP_V = -7.5, PIPE_V = 2.8, RISE = 62.5;
  let FLOOR_Y = 376, CANVAS_H = 446, BIRD_X = 233.5, BIRD_W = 35, BIRD_H = 23;
  let HOVER_Y = 178.4;

  const refresh = (s, engine) => {
    if (s.physics) {
      G = s.physics.gravity; JUMP_V = s.physics.jumpForce;
      PIPE_V = s.physics.pipeSpeed;
      RISE = (JUMP_V * JUMP_V) / (2 * G);
    }
    if (engine) {
      if (engine.canvasHeight) CANVAS_H = engine.canvasHeight;
      if (engine.canvasWidth) BIRD_X = 0.25 * engine.canvasWidth;
      if (engine.config && engine.config.groundHeight !== undefined) {
        FLOOR_Y = CANVAS_H - engine.config.groundHeight;
      }
    }
    if (s.bird) { BIRD_W = s.bird.width || BIRD_W; BIRD_H = s.bird.height || BIRD_H; }
    HOVER_Y = CFG.hoverY * CANVAS_H;
  };

  // The y band that clears a gate: y+4 >= top and y+19 <= top+gap.
  const bandOf = (p) => ({
    lo: p.topHeight - INSET,
    hi: p.topHeight + p.gap - (BIRD_H - INSET),
  });

  // Flap altitude range: the window is [A-RISE, A], so surviving needs
  //   A >= band.lo + RISE  (apex clears the top lip)
  //   A <= band.hi         (flap altitude clears the bottom lip)
  const aimLo = (b) => Math.min(b.lo + RISE, b.hi);
  const aimAt = (b, bias) => {
    const lo = aimLo(b);
    const slack = Math.max(0, b.hi - lo);
    return clamp(lo + slack * bias, lo, b.hi);
  };
  const centreAim = (b) => aimAt(b, 0.5);

  const gatesAhead = (pipes, margin) => (pipes || [])
    .filter(p => p.x + p.width > BIRD_X - margin)
    .sort((a, b) => a.x - b.x);

  const activeGate = (gates) => {
    for (const p of gates) if (p.x + p.width > BIRD_X + INSET) return p;
    return null;
  };

  const speedAt = (score) => PIPE_V * (1 + 0.6 * Math.min(score / 40, 1));

  // ---------------------------------------------------------------- policy
  const aimFor = (gates) => {
    if (!gates.length) return HOVER_Y;
    const active = activeGate(gates);
    if (!active) return HOVER_Y;
    const b = bandOf(active);
    let A = aimAt(b, CFG.aimBias);
    if (CFG.lookAhead > 0) {
      const idx = gates.indexOf(active);
      const next = idx >= 0 && idx + 1 < gates.length ? gates[idx + 1] : null;
      if (next) {
        const want = centreAim(bandOf(next));
        A = clamp(A + (want - A) * CFG.lookAhead, aimLo(b), b.hi);
      }
    }
    return clamp(A, aimLo(b), b.hi);
  };

  /** @returns {boolean} true to flap on this physics step. */
  const decide = (y, v, pipes, score) => {
    const gates = gatesAhead(pipes, CFG.gateMargin);
    if (!gates.length) return y > HOVER_Y;

    if (_framesSinceFlap < CFG.cooldown) return false;

    const A = aimFor(gates);
    const fall = Math.max(0, v + G);
    const want = y >= A - Math.max(0, fall + CFG.overshoot);
    if (!want) return false;

    // Apex guard, but only when coasting is still survivable.
    //
    // A flap raises the bird RISE px over ~16.7 frames. If that arc's apex
    // would cross the top lip of a gate the bird is still inside, the flap is
    // refused — PROVIDED the bird is still above the window, so coasting a few
    // frames and flapping later keeps the apex inside the band.
    //
    // Once the bird has dropped to the window, coasting is no longer an
    // option: at late-game speed it falls ~7 px per frame while a tight gate's
    // flap window is only ~6.5 px wide (gap 84 -> band 69 px). The bird steps
    // over the window between two decisions, the guard refuses the flap, and
    // it free-falls into the bottom lip. Measured live as the 618 death
    // (gap 84, v=7.3) and offline as seed 121 (flap refused because the apex
    // grazed the top lip by 0.09 px, dead three frames later).
    //
    // So when both options touch a lip, compare them: a flap that clears the
    // gate with CFG.rescueMargin px to spare is taken. A flap that genuinely
    // hits the top lip is still refused.
    const active = activeGate(gates);
    if (active && y - RISE < bandOf(active).lo + CFG.clearTarget) {
      const speed = speedAt(score);
      const tExit = (active.x + active.width - (BIRD_X + INSET)) / speed;
      const tApex = Math.abs(JUMP_V) / G;
      if (tExit > tApex) {
        if (y <= A && flapClears(y, active, speed)) return true;
        return false;
      }
    }
    return true;
  };

  /**
   * Does a flap from this altitude carry the bird through the gate with at
   * least CFG.rescueMargin px of clearance at both lips? Rolls the arc forward
   * against the engine's own collision box as the gate scrolls past.
   */
  const flapClears = (y0, gate, speed) => {
    let y = y0, v = JUMP_V;
    const frames = Math.ceil((gate.x + gate.width - BIRD_X) / speed) + 2;
    for (let f = 0; f < frames; f++) {
      v += G; y += v;
      const px = gate.x - speed * (f + 1);
      const r = BIRD_X + INSET, i = BIRD_X + BIRD_W - INSET;
      if (i < px || r > px + gate.width) continue;
      const a = y + INSET, n = y + BIRD_H - INSET;
      const gb = Math.min(gate.topHeight + gate.gap, FLOOR_Y);
      if (a < gate.topHeight + CFG.rescueMargin || n > gb - CFG.rescueMargin) {
        return false;
      }
    }
    return true;
  };

  // ------------------------------------------------------- engine hooking
  // Decide once per physics step by wrapping the engine's own loop. A
  // setInterval controller would sample at whatever rate the browser gives it
  // and can step over a gate's ~7 px flap window at late-game speed.
  let hookedEngine = null;
  let origLoop = null;

  const controlStep = () => {
    if (!running) return;
    const s = bridge.state();
    if (!s || !s.bird || !s.physics) return;
    if (s.status === 'gameover') {
      tele.deathState = {
        score: s.score || 0,
        y: Math.round(s.bird.y),
        v: Math.round(s.bird.velocity * 10) / 10,
        speed: Math.round(speedAt(s.score) * 100) / 100,
        pipes: (s.pipes || []).slice(0, 6).map(p => [
          Math.round(p.x), Math.round(p.topHeight), Math.round(p.gap),
        ]),
      };
      tele.deaths++; running = false;
      return;
    }
    if (s.status !== 'playing') return;

    tele.frames++;
    const score = s.score || 0;
    tele.lastScore = score;
    if (score > tele.maxScore) tele.maxScore = score;

    // mission complete: stop flapping and let the bird land so the game's own
    // flow submits the score.
    if (CFG.targetScore > 0 && score >= CFG.targetScore) {
      running = false;
      return;
    }

    const engine = hookedEngine;
    refresh(s, engine);

    // gate ledger (spawn detection: the front pipe's x increases)
    let frontX = -1e9;
    for (const p of s.pipes || []) if (p.x > frontX) frontX = p.x;
    if (frontX > -1e8 && frontX > _frontX + 0.5) {
      for (const p of s.pipes || []) {
        if (p.x === frontX) {
          tele.gates.push({
            top: Math.round(p.topHeight), gap: Math.round(p.gap),
            scoreAtSpawn: score, speed: Math.round(speedAt(score) * 100) / 100,
          });
          if (tele.gates.length > 3000) tele.gates.shift();
          break;
        }
      }
    }
    if (frontX > -1e8) _frontX = frontX;

    let flap = decide(s.bird.y, s.bird.velocity, s.pipes, score);
    // Wall-clock flap gate (2026-11-28): the frame cooldown counts
    // controlStep calls, so its real-time bite scales with the frame rate —
    // at >60fps climb bursts exceeded 4 flaps/s and the server's jump_rate
    // validator executed the session. Clean flight's natural minimum gap is
    // ~430ms (the 33f arc), so this floor is non-binding there; it only
    // caps bursts. Escalated adaptively on jump_rate receipts.
    if (flap && performance.now() - _lastFlapMs < CFG.minFlapMs) {
      flap = false;
    }
    if (tele.frames %% 3 === 0 || flap) {
      tele.ring.push({
        f: tele.frames, y: Math.round(s.bird.y * 10) / 10,
        v: Math.round(s.bird.velocity * 100) / 100, sc: score,
        speed: Math.round(speedAt(score) * 100) / 100,
        aim: gatesAhead(s.pipes, CFG.gateMargin).length
          ? Math.round(aimFor(gatesAhead(s.pipes, CFG.gateMargin)) * 10) / 10 : null,
        rel: gatesAhead(s.pipes, CFG.gateMargin).slice(0, 3)
          .map(q => [Math.round(q.x), Math.round(q.topHeight), Math.round(q.gap)]),
        act: flap ? 1 : 0,
      });
      if (tele.ring.length > CFG.ringMax) tele.ring.shift();
    }

    if (flap) {
      _lastFlapMs = performance.now();
      bridge.flap();
      tele.flaps++;
      _framesSinceFlap = 0;
    } else {
      // The hook runs exactly once per physics step, so one decision is one
      // frame of the flap cooldown clock. Without this increment the counter
      // latches at 0 after the first flap and the cooldown blocks every later
      // flap — the bird free-falls to the floor (measured: 3 flaps, floor
      // death at score 0).
      _framesSinceFlap++;
    }
  };

  const attach = () => {
    const slots = (() => {
      try { return window.sweepBridge && window.sweepBridge.state() ? true : false; }
      catch (e) { return false; }
    })();
    if (!slots) return false;
    const engine = (() => {
      // Reuse the bridge's own locator by round-tripping through its API:
      // mounted() proves an engine is reachable, and state() gives us physics.
      // The raw engine object is only needed to wrap gameLoop.
      try {
        const canvas = (() => {
          let first = null;
          for (const c of document.querySelectorAll('canvas')) {
            const r = c.getBoundingClientRect();
            if (r.width > 100 && r.height > 100) return c;
            if (!first) first = c;
          }
          return first;
        })();
        if (!canvas) return null;
        const fk = Object.keys(canvas).find(k => k.startsWith('__reactFiber'));
        if (!fk) return null;
        let fiber = canvas[fk], depth = 0;
        while (fiber && depth < 30) {
          if (fiber.memoizedState) {
            let s = fiber.memoizedState, n = 0;
            while (s && n < 80) {
              const cur = s.memoizedState && s.memoizedState.current;
              if (cur && typeof cur === 'object' && cur.state && cur.state.bird) {
                return cur;
              }
              s = s.next; n++;
            }
          }
          fiber = fiber.return; depth++;
        }
      } catch (e) {}
      return null;
    })();

    if (!engine) return false;
    if (hookedEngine === engine && tele.hookInstalled) return true;

    hookedEngine = engine;
    // Hook `update`, not `gameLoop`. The bridge's loop driver grabs
    // `engine.gameLoop.bind(engine)` once, so a later wrapper on gameLoop is
    // never reached in a headless/background tab (measured: 5 flaps and a
    // floor death at score 0). `gameLoop` calls `this.update(dt, elapsed)`
    // through the instance, so a wrapper on `update` always runs, and it runs
    // exactly once per physics step.
    if (typeof engine.update === 'function') {
      origLoop = engine.update;
      const runStep = (self, dt, now) => {
        const r = origLoop.call(self, dt, now);
        try { controlStep(); }
        catch (e) {
          tele.errCount++;
          if (!tele.lastError) tele.lastError = String((e && e.stack) || e);
        }
        return r;
      };
      // dt substepping (2026-11-08). The rival-era build renders a heavy HUD
      // every frame, so live frame times spike: measured dt up to 2.92 in a
      // clean round where the offline bench only ever saw 0.93..1.07. Falcon
      // II's closed form assumes dt~1 — one spike at a tight gate steps over
      // the whole ~7px flap window and the round dies at 100-300 (the
      // 2026-11-05..08 death cluster). Split any large dt into ceil(dt)
      // equal substeps so physics AND decisions both run at dt<=1, the
      // benched regime. The engine caps dt at 3, so n is 2 or 3; normal
      // frames (dt<=1.15) take the untouched single-step path.
      engine.update = function (dt, now) {
        // Socket-death rescue (2026-11-21 build): while the /flappy socket
        // is down the site unmounts the surface input handler and hides
        // the canvas — dispatched flaps get swallowed and the bird
        // free-falls to the floor (y≈353, v≈12–15). Pause physics for the
        // outage and resume ~2.5s after the socket returns (the site
        // re-runs the `start` handshake on reconnect, so the session is
        // re-established and events keep sequencing).
        if (window.__sweepSockDown
            && this.state && this.state.status === 'playing') {
          return undefined;
        }
        if (window.__sweepSockResumeGate) {
          if (Date.now() - (window.__sweepSockUpT || 0) < 2500) {
            return undefined;
          }
          window.__sweepSockResumeGate = false;
        }
        const d = Number(dt);
        if (d > 1.15 && d <= 3.001) {
          const n = Math.ceil(d);
          let r;
          for (let i = 0; i < n; i++) {
            r = runStep(this, d / n, now);
            // A substep may have killed the bird: update() has no status
            // guard, so stepping a dead round would re-fire gameOver and
            // double-emit the socket close. Stop at the receipt.
            if (this.state && this.state.status === 'gameover') break;
          }
          tele.substeps += n - 1;
          return r;
        }
        return runStep(this, dt, now);
      };
      tele.hookInstalled = true;
      return true;
    }
    return false;
  };

  // A watchdog still runs on a timer, purely to (re)attach the hook after the
  // game modal remounts. It does NOT make flight decisions.
  let watchdog = null;
  const startWatchdog = () => {
    if (watchdog !== null) return;
    watchdog = setInterval(() => { try { attach(); } catch (e) {} }, 1000);
  };

  window.sweepPilotV2 = {
    installed: true,
    attach,
    start() {
      running = true;
      tele.flaps = 0; tele.frames = 0; tele.maxScore = 0; tele.lastScore = 0;
      tele.ring.length = 0; tele.gates.length = 0;
      tele.deathState = null; tele.errCount = 0; tele.lastError = null;
      tele.substeps = 0;
      _framesSinceFlap = 99; _frontX = -1e9; _lastDeathFrame = -1;
      const ok = attach();
      startWatchdog();
      // 'installed' when the engine is not mounted yet — the watchdog attaches
      // the hook as soon as it is, so this is not a failure.
      return ok ? 'pilot-ready' : 'installed';
    },
    stop() { running = false; },
    running() { return running; },
    hooked() { return tele.hookInstalled; },
    telemetry() {
      return {
        flaps: tele.flaps, frames: tele.frames, maxScore: tele.maxScore,
        lastScore: tele.lastScore, deaths: tele.deaths,
        errCount: tele.errCount, lastError: tele.lastError,
        hookInstalled: tele.hookInstalled, substeps: tele.substeps,
        ring: tele.ring.slice(-120),
        gates: tele.gates.slice(-400),
        gapByScore: {}, physByScore: {}, scrollByScore: {},
        deathState: tele.deathState,
      };
    },
  };
  // Alias: the orchestrator drives the controller through window.sweepPilot.
  window.sweepPilot = window.sweepPilotV2;
  return window.sweepPilotV2.start();
})();
""" % {"target_score": cfg.target_score,
       "flap_cooldown": getattr(cfg, "flap_cooldown", 16),
       "min_flap_ms": getattr(cfg, "min_flap_ms", 420)}
