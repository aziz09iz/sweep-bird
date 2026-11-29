'use strict';
/**
 * SweepPilot v2 planner.
 *
 * ---------------------------------------------------------------------------
 * What the measurements say
 * ---------------------------------------------------------------------------
 * The engine is fully known (see engine.js, transcribed from the live build):
 *
 *   difficulty d = min(score/40, 1)
 *   speed        = 2.8 * (1 + 0.6d)      -> 2.8 .. 4.48 px/frame
 *   gap          = 132 - 28d  (±20 rand) -> 104..132 nominal, 84..152 observed
 *   spawn        = 1650 - 550d ms        -> ~99..66 frames between gates
 *   collision    = AABB with the bird box inset 4px on every side (27x15)
 *
 * Two consequences decide the whole design:
 *
 *   1. A flap SETS velocity to jumpForce, so every flap is the same arc:
 *      RISE = v^2/2g = 62.5 px, apex after 16.7 frames, full cycle ~33 frames.
 *      The bird's altitude therefore oscillates inside a fixed 62.5 px window
 *      whose position is set by the altitude at which it chooses to flap.
 *
 *   2. The safe altitude band for a gate is [top - 4, bottom - 19], i.e.
 *      gap - 15 px tall (89..117 px for the observed gaps). Fitting the 62.5 px
 *      oscillation window inside that band is the entire game. With the window
 *      centred, both the apex-to-top-lip and flap-to-bottom-lip clearances are
 *      equal to (bandHeight - RISE)/2 — the max-min optimum.
 *
 * ---------------------------------------------------------------------------
 * Why v1 (v24 "Falcon" MPC) plateaued at ~600-750
 * ---------------------------------------------------------------------------
 * It asked a binary question every frame — "coast or flap NOW?" — and scored
 * each option with a rollout whose own base policy was a heuristic. Two
 * failures followed, both measured on the offline bench:
 *
 *   - the cost surface was nearly FLAT across candidate flap delays (1.502e3
 *     vs 1.505e3 over the whole 0..80 frame range). With no gradient, the
 *     search minimised flap count and the bird sank until geometry forced a
 *     flap — it flew a 62.5 px window pinned to the gate's top lip, leaving
 *     ~9 px of clearance instead of the ~18 px a centred window gets.
 *   - v25's rise-through schedule and v27's policy-gate re-pointing both
 *     attacked that symptom from the timing side and regressed.
 *
 * v2 therefore does not search flap times at all. It computes, in closed form,
 * the altitude window that fits the gate, and flaps when the bird drops to the
 * bottom of that window. The search machinery is kept only as an offline
 * evaluation tool (`simulate`) for A/B-ing policy parameters.
 *
 * ---------------------------------------------------------------------------
 * Inter-gate transitions
 * ---------------------------------------------------------------------------
 * gate tops jump by a mean |35| px and up to 118 px between consecutive gates,
 * while a gate pass takes ~20 frames and gates are ~66 frames apart. Rising is
 * the constrained direction (a flap buys 62.5 px; falling is free), so when the
 * next gate's window is higher than the current one the controller aims for the
 * higher window as early as the current gate's band allows — clamped to the
 * current band so it never rises into the lip it is passing. `lookAhead`
 * controls that clamp.
 */

const {
  CANVAS_W, CANVAS_H, BIRD_X, BIRD_W, BIRD_H, INSET, FLOOR_Y, CONFIG,
} = require('./engine');

const RISE = (CONFIG.jumpForce * CONFIG.jumpForce) / (2 * CONFIG.gravity);  // 62.5
const HOVER_Y = 0.40 * CANVAS_H;      // 178.4 — the engine's own start altitude

const DEFAULTS = {
  // --- policy -----------------------------------------------------------
  aimBias: 0.50,       // window position inside the band: 0 = flush to the
                       // top lip, 1 = flush to the bottom lip, 0.5 = centred
                       // (the max-min optimum, see header)
  lookAhead: 0.0,      // 0 = ignore the next gate, 1 = move the window as far
                       // toward the next gate's as the current band safely
                       // allows. Measured: 0.8 walks the window onto the bottom
                       // lip and dies at the first gate; keep 0 unless a
                       // transition-specific rule replaces it.
  cooldown: 16,        // minimum frames between flaps (a full arc is ~33, so
                       // this only bites during climbs — the 2026-11-26
                       // jump_rate validator flags climb-burst flapping;
                       // benched 400/400 to the 1400 cap, ~3% fewer flaps)
  overshoot: 8,        // px the bird can drop past the trigger before the flap
                       // takes effect (one frame of fall at late-game speed)
  clearTarget: 0,      // extra px of apex clearance demanded before flapping.
                       // Must stay 0: a tight gate (gap 87 -> feasible range
                       // only 10px wide) has no room for extra caution, and
                       // demanding it makes the guard veto the one flap that
                       // would have saved the pass (measured: 38-44 walls).
  rescueMargin: 2,     // px of lip clearance flapClears() demands before it
                       // will rescue a flap the apex guard refused. 0 lets the
                       // apex graze the lip, which the variable timestep then
                       // turns into a real collision (measured: 4 top-lip
                       // deaths at tightest < 2px). 2px absorbs the jitter.
  // --- evaluation-only knobs (used by sim/bench.js, not by decide()) -----
  horizonPad: 70,
  horizonMin: 140,
  horizonMax: 320,
  margin: 12,
  trackW: 0.02,
  clearW: 1.0,
  death: 1e7,
  flapCost: 0.35,
  floorMargin: 8,
  gateMargin: 40,
};

function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

/** The y band that clears a gate: y+4 >= top and y+19 <= top+gap. */
function bandOf(p) {
  return { lo: p.topHeight - INSET, hi: p.topHeight + p.gap - (BIRD_H - INSET) };
}

/**
 * The flap altitude that centres the 62.5 px oscillation window in the band.
 * The window is [A - RISE, A]; centring it leaves (bandHeight - RISE)/2 px of
 * clearance at both the apex (top lip) and the flap (bottom lip).
 */
function centreAim(p) {
  const b = bandOf(p);
  const slack = Math.max(0, (b.hi - b.lo) - RISE);
  return clamp(b.lo + RISE + slack / 2, b.lo, b.hi);
}

/** The same, at an arbitrary position inside the feasible range. */
function aimAt(p, bias) {
  const b = bandOf(p);
  const slack = Math.max(0, (b.hi - b.lo) - RISE);
  const lo = Math.min(b.lo + RISE, b.hi);
  return clamp(lo + slack * bias, lo, b.hi);
}

/** Gates still relevant to the bird (not yet fully behind it), nearest first. */
function gatesAhead(pipes, margin) {
  const out = [];
  for (const p of pipes) {
    if (p.x + p.width > BIRD_X - margin) out.push(p);
  }
  out.sort((a, b) => a.x - b.x);
  return out;
}

/** True while the bird's collision box horizontally overlaps this gate. */
function inColumn(p) {
  return p.x < BIRD_X + BIRD_W - INSET && p.x + p.width > BIRD_X + INSET;
}

/** The gate currently constraining the bird: nearest one still ahead of it. */
function activeGate(gates) {
  for (const p of gates) {
    if (p.x + p.width > BIRD_X + INSET) return p;
  }
  return null;
}

function createPlanner(userOpts) {
  const O = Object.assign({}, DEFAULTS, userOpts || {});

  // ---------------------------------------------------------------- policy
  /**
   * The altitude at which the next flap should happen — equivalently, the
   * bottom of the altitude window the bird will oscillate in.
   *
   * Feasible range: the window is [A - RISE, A] and the collision box adds
   * 4px above and 19px below the bird's y, so surviving a gate needs
   *   A >= band.lo + RISE   (apex clears the top lip)
   *   A <= band.hi          (flap altitude clears the bottom lip)
   * Centring A in that range equalises the two clearances — the max-min
   * optimum.
   */
  function aimFor(gates) {
    if (!gates.length) return HOVER_Y;

    // The gate whose column we are inside (or about to enter) constrains us
    // now; the following gate tells us where we need to be next.
    const active = activeGate(gates);
    if (!active) return HOVER_Y;

    const b = bandOf(active);
    const lo = Math.min(b.lo + RISE, b.hi);
    let A = aimAt(active, O.aimBias);

    if (O.lookAhead > 0) {
      const idx = gates.indexOf(active);
      const next = idx >= 0 && idx + 1 < gates.length ? gates[idx + 1] : null;
      if (next) {
        const want = centreAim(next);
        A = clamp(A + (want - A) * O.lookAhead, lo, b.hi);
      }
    }
    return clamp(A, lo, b.hi);
  }

  // ----------------------------------------------------------------- decide
  /**
   * @returns {number} 1 to flap now, 0 to coast.
   */
  function decide(y, v, fsf, pipes, score) {
    const gates = gatesAhead(pipes, O.gateMargin);
    if (!gates.length) {
      return (y > HOVER_Y && fsf >= O.cooldown) ? 1 : 0;
    }

    const A = aimFor(gates);
    if (fsf < O.cooldown) return 0;

    const fall = v + CONFIG.gravity;
    const want = y >= A - Math.max(0, fall);
    if (!want) return 0;

    // Apex guard, but only when coasting is still survivable.
    //
    // A flap raises the bird RISE px over ~16.7 frames. If that arc's apex
    // would cross the top lip of a gate the bird is still inside, the flap is
    // refused — PROVIDED the bird is still above the window, so coasting a few
    // frames and flapping later keeps the apex inside the band.
    //
    // Once the bird has dropped to the window, coasting is no longer an
    // option: at late-game speed it falls ~7 px per frame while a tight gate's
    // flap window is only ~6.5 px wide, so the next frame is already past the
    // bottom lip. Measured live as the 618 death and offline as seed 121
    // (gap 84.5: flap refused because the apex grazed the top lip by 0.09 px,
    // then the bird fell through the bottom lip three frames later).
    //
    // In that case the choice is between two bad options, so compare them: a
    // flap that clears the gate is taken even if its apex clips the lip by a
    // fraction of a pixel (the engine's own collision is an integer-pixel
    // test, and a 0.09 px graze is the difference between a death and a
    // survival). A flap that genuinely hits the top lip is still refused.
    const active = activeGate(gates);
    if (active && y - RISE < bandOf(active).lo + O.clearTarget) {
      const d = Math.min(score / 40, 1);
      const speed = CONFIG.pipeSpeed * (1 + 0.6 * d);
      const tExit = (active.x + active.width - (BIRD_X + INSET)) / speed;
      const tApex = Math.abs(CONFIG.jumpForce) / CONFIG.gravity;
      if (tExit > tApex) {
        if (y <= A && flapClears(y, active, speed, O.rescueMargin)) return 1;
        return 0;
      }
    }

    return 1;
  }

  /**
   * Does a flap from this altitude carry the bird through the gate with at
   * least `margin` px of clearance at both lips? Rolls the arc forward frame
   * by frame against the engine's own collision box.
   */
  function flapClears(y0, gate, speed, margin) {
    let y = y0;
    let v = CONFIG.jumpForce;
    const frames = Math.ceil((gate.x + gate.width - BIRD_X) / speed) + 2;
    for (let f = 0; f < frames; f++) {
      v += CONFIG.gravity;
      y += v;
      const px = gate.x - speed * (f + 1);
      const r = BIRD_X + INSET, i = BIRD_X + BIRD_W - INSET;
      if (i < px || r > px + gate.width) continue;
      const a = y + INSET, n = y + BIRD_H - INSET;
      const gb = Math.min(gate.topHeight + gate.gap, FLOOR_Y);
      if (a < gate.topHeight + margin || n > gb - margin) return false;
    }
    return true;
  }
  // --------------------------------------------------- offline evaluation
  /** Frames until the nearest gate has fully passed, plus padding. */
  function horizonFor(pipes, score) {
    const gates = gatesAhead(pipes, 0);
    if (!gates.length) return O.horizonMin;
    const d = Math.min(score / 40, 1);
    const speed = CONFIG.pipeSpeed * (1 + 0.6 * d);
    const g = gates[0];
    const arrival = (g.x + g.width - BIRD_X) / speed;
    const pass = (g.width + BIRD_W - 2 * INSET) / speed;
    return clamp(Math.ceil(arrival + pass + O.horizonPad),
                 O.horizonMin, O.horizonMax);
  }

  /**
   * Roll the exact engine model forward under this policy (plus an optional
   * forced flap schedule) and report the cost and the tightest lip clearance.
   * Used by the offline bench to A/B policy parameters.
   */
  function simulate(y0, v0, fsf0, pipes0, score0, forced, horizon) {
    let y = y0, v = v0, fsf = fsf0, score = score0;
    let cost = 0, minClear = Infinity, died = -1, flaps = 0;
    const forcedMap = forced || {};
    const H = horizon || horizonFor(pipes0, score0);

    const pipes = pipes0.map(p => ({
      x: p.x, topHeight: p.topHeight, gap: p.gap, width: p.width,
    }));

    for (let f = 0; f < H; f++) {
      const want = Object.prototype.hasOwnProperty.call(forcedMap, f)
        ? forcedMap[f]
        : decide(y, v, fsf, pipes, score);
      if (want) {
        if (fsf >= O.cooldown) { v = CONFIG.jumpForce; fsf = 0; cost += O.flapCost; flaps++; }
        else cost += O.flapCost * 8;
      }

      v += CONFIG.gravity;
      y += v;
      if (y < 0) { y = 0; v = 0; }
      if (y + BIRD_H >= FLOOR_Y) {
        cost += O.death * (H - f);
        died = f;
        break;
      }

      const d = Math.min(score / 40, 1);
      const sp = CONFIG.pipeSpeed * (1 + 0.6 * d);
      for (const p of pipes) {
        p.x -= sp;
        if (p.x + p.width < BIRD_X) score++;
      }

      let clear = Infinity, hit = false;
      for (const p of pipes) {
        const r = BIRD_X + INSET, i = BIRD_X + BIRD_W - INSET;
        if (i < p.x || r > p.x + p.width) continue;
        const cTop = (y + INSET) - p.topHeight;
        const cBot = Math.min(p.topHeight + p.gap, FLOOR_Y) - (y + BIRD_H - INSET);
        if (cTop < 0 || cBot < 0) {
          cost += O.death * (H - f);
          died = f;
          clear = Math.min(cTop, cBot);
          hit = true;
          break;
        }
        clear = Math.min(clear, cTop, cBot);
      }
      if (hit) { minClear = Math.min(minClear, clear); break; }

      if (clear !== Infinity) {
        minClear = Math.min(minClear, clear);
        const short = O.margin - clear;
        if (short > 0) cost += O.clearW * short * short;
      }

      const gc = (FLOOR_Y - O.floorMargin) - (y + BIRD_H);
      if (gc < 0) cost += O.clearW * gc * gc;
      fsf++;
    }

    return { cost, minClear, died, flaps };
  }

  return { decide, aimFor, opts: O, simulate, horizonFor, bandOf, aimAt, centreAim };
}

module.exports = {
  createPlanner, DEFAULTS, bandOf, aimAt, centreAim, gatesAhead, inColumn,
  activeGate, clamp, RISE, HOVER_Y,
};
