'use strict';
/**
 * Frame-by-frame trace of one seeded round: what the planner decided, why, and
 * where the engine disagreed.
 *
 *   node sim/trace.js seed=121 maxFrames=8000 aimBias=0.55 dtJitter=0.07
 */

const {
  Engine, makeRng, BIRD_X, CANVAS_H, FLOOR_Y, INSET, BIRD_H, BIRD_W,
} = require('./engine');
const { createPlanner, DEFAULTS, bandOf, gatesAhead, activeGate } = require('./planner');

const NUM_KEYS = ['seed', 'maxFrames', 'dt', 'dtJitter'];
const OPT_KEYS = Object.keys(DEFAULTS);

function parseArgs(argv) {
  const out = { seed: 1, maxFrames: 400, dt: 1.0, dtJitter: 0, opts: {} };
  for (const raw of argv) {
    const eq = raw.indexOf('=');
    if (eq < 0) continue;
    const key = raw.slice(0, eq);
    const num = Number(raw.slice(eq + 1));
    if (!Number.isFinite(num)) continue;
    if (NUM_KEYS.includes(key)) out[key] = num;
    else if (OPT_KEYS.includes(key)) out.opts[key] = num;
  }
  return out;
}

const cfg = parseArgs(process.argv.slice(2));
const eng = new Engine(makeRng(cfg.seed), cfg.dt, cfg.dtJitter);
eng.bird.y = 0.4 * CANVAS_H;
const planner = createPlanner(cfg.opts);

let prevFsf = 99;
let flaps = 0;
let lastFlapFrame = -99;
let lastVeto = null;

console.log('seed=' + cfg.seed + ' dtJitter=' + cfg.dtJitter +
            ' opts=' + JSON.stringify(cfg.opts));
console.log('frame | score | y      | v      | fsf | act  | nearest(x,top,gap) band | aim | tight');

eng.jump();
flaps++;
lastFlapFrame = 0;

for (let f = 0; f < cfg.maxFrames && eng.status === 'playing'; f++) {
  const yBefore = eng.bird.y, vBefore = eng.bird.velocity;
  const flap = planner.decide(yBefore, vBefore, prevFsf, eng.pipes, eng.score);

  // Re-derive the reason when the planner declines at a moment that looks urgent.
  if (!flap) {
    const gs = gatesAhead(eng.pipes, planner.opts.gateMargin);
    const A = gs.length ? planner.aimFor(gs) : null;
    const act = activeGate(gs);
    if (A !== null && yBefore >= A - 30) {
      const b = act ? bandOf(act) : null;
      lastVeto = {
        f, y: yBefore, A, fsf: prevFsf,
        cooldown: prevFsf < planner.opts.cooldown,
        apex: b ? (yBefore - 62.5 < b.lo + planner.opts.clearTarget) : null,
        bandLo: b ? b.lo : null,
      };
    }
  }

  if (flap) { eng.jump(); flaps++; prevFsf = 0; lastFlapFrame = f; }

  const gates = gatesAhead(eng.pipes, planner.opts.gateMargin);
  const gate = gates.length ? gates[0] : null;
  const band = gate ? bandOf(gate) : null;
  const aim = gates.length ? planner.aimFor(gates) : null;

  let tight = Infinity;
  for (const p of eng.pipes) {
    const r = BIRD_X + INSET, i = BIRD_X + BIRD_W - INSET;
    if (i < p.x || r > p.x + p.width) continue;
    tight = Math.min(tight,
      (eng.bird.y + INSET) - p.topHeight,
      Math.min(p.topHeight + p.gap, FLOOR_Y) - (eng.bird.y + BIRD_H - INSET));
  }

  const gateStr = gate
    ? '(' + gate.x.toFixed(0) + ',' + gate.topHeight.toFixed(0) + ',' +
      gate.gap.toFixed(0) + ') [' + band.lo.toFixed(0) + ',' + band.hi.toFixed(0) + ']'
    : '-';

  const show = f < 12 || f % 4 === 0 || flap;
  if (show) {
    console.log(
      String(f).padStart(5) + ' | ' + String(eng.score).padStart(5) + ' | ' +
      yBefore.toFixed(1).padStart(6) + ' | ' + vBefore.toFixed(1).padStart(6) + ' | ' +
      String(prevFsf).padStart(3) + ' | ' + (flap ? 'FLAP ' : '  .  ') + ' | ' +
      gateStr.padEnd(26) + ' | ' + (aim === null ? '-' : aim.toFixed(1)).padStart(5) +
      ' | ' + (tight === Infinity ? '-' : tight.toFixed(1))
    );
  }

  const cause = eng.step();
  prevFsf++;
  if (cause) {
    console.log('--- DEATH f=' + f + ' cause=' + cause + ' score=' + eng.score +
                ' y=' + eng.bird.y.toFixed(1) + ' v=' + eng.bird.velocity.toFixed(2) +
                ' lastFlap=' + lastFlapFrame + ' framesSinceFlap=' + (f - lastFlapFrame));
    for (const p of eng.pipes) {
      const r = BIRD_X + INSET, i = BIRD_X + BIRD_W - INSET;
      if (i < p.x || r > p.x + p.width) continue;
      const b = bandOf(p);
      console.log('    pipe x=' + p.x.toFixed(1) + ' top=' + p.topHeight.toFixed(1) +
                  ' gap=' + p.gap.toFixed(1) + ' bottom=' + (p.topHeight + p.gap).toFixed(1) +
                  ' band=[' + b.lo.toFixed(1) + ',' + b.hi.toFixed(1) + ']' +
                  ' | box y=' + (eng.bird.y + INSET).toFixed(1) + '..' +
                  (eng.bird.y + BIRD_H - INSET).toFixed(1));
    }
    if (lastVeto) {
      console.log('    last declined-when-close: ' + JSON.stringify(lastVeto));
    }
  }
}
console.log('final: score=' + eng.score + ' status=' + eng.status + ' flaps=' + flaps);
