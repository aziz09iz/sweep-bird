'use strict';
/**
 * Offline Monte Carlo bench for the v2 planner.
 *
 *   node sim/bench.js [rounds] [maxScore] [dt] [key=value ...]
 *
 * Runs the exact engine with the planner as the controller and reports the
 * score distribution. This is the gate that decides whether a planner change
 * is worth a live round: the acceptance bar is "10 live test rounds, target
 * 1050, every round above 100", and a controller that cannot clear that bar
 * over hundreds of seeded rounds offline will not clear it in 10 live ones.
 */

const { Engine, makeRng, BIRD_X, CANVAS_H, FLOOR_Y, INSET, BIRD_H } = require('./engine');
const { createPlanner, DEFAULTS } = require('./planner');

const NUM_KEYS = ['rounds', 'maxScore', 'dt', 'dtJitter'];
const OPT_KEYS = Object.keys(DEFAULTS);

/**
 * Parse argv into validated values. Anything not recognised is dropped, so no
 * caller-supplied text ever reaches the run or the output.
 */
function parseArgs(argv) {
  const out = { rounds: 100, maxScore: 1200, dt: 1.0, dtJitter: 0, opts: {} };
  for (const raw of argv) {
    const eq = raw.indexOf('=');
    if (eq < 0) continue;
    const key = raw.slice(0, eq);
    const num = Number(raw.slice(eq + 1));
    if (!Number.isFinite(num)) continue;
    if (NUM_KEYS.includes(key)) out[key] = num;
    else if (OPT_KEYS.includes(key)) out.opts[key] = num;
  }
  out.rounds = Math.max(1, Math.min(20000, Math.floor(out.rounds)));
  out.maxScore = Math.max(1, Math.min(100000, Math.floor(out.maxScore)));
  out.dt = Math.max(0.1, Math.min(3, out.dt));
  out.dtJitter = Math.max(0, Math.min(0.5, out.dtJitter));
  return out;
}

/** Run one round; returns a per-round record. */
function runRound(seed, planner, opts) {
  const rng = makeRng(seed);
  const eng = new Engine(rng, opts.dt, opts.dtJitter);
  eng.bird.y = 0.4 * CANVAS_H;
  eng.bird.velocity = 0;

  let prevFsf = 99;
  let flaps = 0;
  let tightest = Infinity;
  let death = null;

  eng.jump();          // the first tap starts the round, exactly like a human
  flaps++;

  while (eng.status === 'playing' && eng.score < opts.maxScore) {
    const flap = planner.decide(eng.bird.y, eng.bird.velocity, prevFsf,
                                eng.pipes, eng.score);
    if (flap) { eng.jump(); flaps++; prevFsf = 0; }

    for (const p of eng.pipes) {
      const r = BIRD_X + INSET, i = BIRD_X + 35 - INSET;
      if (i < p.x || r > p.x + p.width) continue;
      const cTop = (eng.bird.y + INSET) - p.topHeight;
      const cBot = Math.min(p.topHeight + p.gap, FLOOR_Y) - (eng.bird.y + BIRD_H - INSET);
      tightest = Math.min(tightest, cTop, cBot);
    }

    const cause = eng.step();
    prevFsf++;
    if (cause && !death) {
      // Which lip? Recompute against the overlapping pipe at the death frame.
      let lip = cause;
      if (cause === 'pipe') {
        const r = BIRD_X + INSET, i = BIRD_X + 35 - INSET;
        for (const p of eng.pipes) {
          if (i < p.x || r > p.x + p.width) continue;
          const cTop = (eng.bird.y + INSET) - p.topHeight;
          const cBot = Math.min(p.topHeight + p.gap, FLOOR_Y) - (eng.bird.y + BIRD_H - INSET);
          lip = cTop <= cBot ? 'top-lip' : 'bottom-lip';
          break;
        }
      }
      death = {
        score: eng.score, cause: lip,
        y: Math.round(eng.bird.y * 10) / 10,
        v: Math.round(eng.bird.velocity * 100) / 100,
        gap: eng.pipes.length
          ? Math.round(Math.min(...eng.pipes.map(p => p.gap)) * 10) / 10 : null,
      };
    }
  }

  return {
    seed,
    score: eng.score,
    flaps,
    frames: eng.frames,
    tightest: tightest === Infinity ? null : Math.round(tightest * 10) / 10,
    death,
  };
}

function pct(sorted, q) {
  if (!sorted.length) return 0;
  const i = Math.min(sorted.length - 1, Math.max(0, Math.round(q * (sorted.length - 1))));
  return sorted[i];
}

function main() {
  const cfg = parseArgs(process.argv.slice(2));
  const planner = createPlanner(cfg.opts);

  const t0 = Date.now();
  const records = [];
  for (let s = 1; s <= cfg.rounds; s++) {
    records.push(runRound(s, planner, cfg));
  }
  const ms = Date.now() - t0;

  const scores = records.map(r => r.score).sort((a, b) => a - b);
  const below100 = records.filter(r => r.score < 100).length;
  const reached = records.filter(r => r.score >= 1050).length;
  const hitCap = records.filter(r => r.score >= cfg.maxScore).length;
  const mean = scores.reduce((a, b) => a + b, 0) / scores.length;

  const overrides = Object.keys(cfg.opts)
    .map(k => k + ':' + cfg.opts[k]).join(' ') || 'defaults';

  console.log('=== SweepPilot v2 planner bench ===');
  console.log('rounds=' + cfg.rounds + ' maxScore=' + cfg.maxScore +
              ' dt=' + cfg.dt + ' opts[' + overrides + ']');
  console.log('elapsed=' + ms + 'ms (' + (ms / cfg.rounds).toFixed(1) + 'ms/round)');
  console.log('');
  console.log('  min      ' + scores[0]);
  console.log('  p10      ' + pct(scores, 0.10));
  console.log('  p25      ' + pct(scores, 0.25));
  console.log('  median   ' + pct(scores, 0.50));
  console.log('  p75      ' + pct(scores, 0.75));
  console.log('  p90      ' + pct(scores, 0.90));
  console.log('  max      ' + scores[scores.length - 1]);
  console.log('  mean     ' + mean.toFixed(1));
  console.log('');
  console.log('  rounds < 100   : ' + below100 + '/' + cfg.rounds +
              ' (' + (100 * below100 / cfg.rounds).toFixed(1) + '%)');
  console.log('  rounds >= 1050 : ' + reached + '/' + cfg.rounds +
              ' (' + (100 * reached / cfg.rounds).toFixed(1) + '%)');
  console.log('  rounds hit cap : ' + hitCap + '/' + cfg.rounds);

  const worst = records.slice().sort((a, b) => a.score - b.score).slice(0, 8);
  console.log('');
  console.log('  worst rounds:');
  for (const w of worst) {
    const d = w.death ? ('score=' + w.death.score + ' ' + w.death.cause +
                         ' y=' + w.death.y + ' v=' + w.death.v) : 'none';
    console.log('    seed=' + w.seed + ' score=' + w.score +
                ' flaps=' + w.flaps + ' tightest=' + w.tightest + ' death[' + d + ']');
  }
  const best = records.slice().sort((a, b) => b.score - a.score).slice(0, 4);
  console.log('');
  console.log('  best rounds:');
  for (const w of best) {
    console.log('    seed=' + w.seed + ' score=' + w.score +
                ' flaps=' + w.flaps + ' tightest=' + w.tightest);
  }
}

main();
