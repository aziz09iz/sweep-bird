'use strict';
/**
 * Exact Sweepbird engine model, transcribed from the live engine's own source
 * (engine.checkCollision / update / spawnPipe / jump + the difficulty getters).
 *
 * The real source, for reference:
 *
 *   get difficulty()          { return Math.min(this.state.score/40, 1) }
 *   get currentPipeSpeed()    { return this.config.pipeSpeed * (1 + 0.6*this.difficulty) }
 *   get currentPipeGap()      { return this.config.pipeGap - 28*this.difficulty }
 *   get currentSpawnInterval(){ return this.config.pipeSpawnInterval - 550*this.difficulty }
 *
 *   spawnPipe() {
 *     let e = canvasHeight - groundHeight - 0.4*hillHeight;
 *     let t = currentPipeGap + (Math.random()-0.5)*40;
 *     let s = 60 + Math.random()*(e - t - 60 - 60);
 *     pipes.push({x: canvasWidth+10, topHeight: s, gap: t, width: pipeWidth, passed:false});
 *   }
 *
 *   update(dt, elapsed) {
 *     bird.velocity += gravity*dt;  bird.y += bird.velocity*dt;
 *     if (bird.y < 0) { bird.y = 0; bird.velocity = 0 }
 *     if (bird.y + bird.height >= floor) { bird.y = floor - bird.height; gameOver() }
 *     ... groundOffset/hillOffset ...
 *     if (elapsed - lastPipeSpawn > currentSpawnInterval) { spawnPipe(); lastPipeSpawn = elapsed }
 *     for (each pipe) {
 *       pipe.x -= speed*dt;
 *       if (!passed && pipe.x + pipe.width < bird.x) { passed = true; score++ }
 *       if (pipe.x + pipe.width < -10) { remove; continue }
 *       if (checkCollision(bird, pipe, floor)) { gameOver() }
 *     }
 *   }
 *
 *   checkCollision(b, p, floor) {
 *     let r = b.x+4, i = b.x+b.width-4, a = b.y+4, n = b.y+b.height-4;
 *     if (i < p.x || r > p.x+p.width) return false;
 *     let l = p.topHeight + p.gap;
 *     return a < p.topHeight || n > Math.min(l, floor);
 *   }
 *
 * Note the bird's *collision* box is inset 4px on every side: 27x15, not 35x23.
 */

const CONFIG = {
  gravity: 0.45,
  jumpForce: -7.5,
  pipeSpeed: 2.8,
  pipeSpawnInterval: 1650,
  pipeGap: 132,
  pipeWidth: 56,
  groundHeight: 70,
  hillHeight: 90,
};

const CANVAS_W = 934;
const CANVAS_H = 446;
const BIRD_X = 0.25 * CANVAS_W;      // 233.5
const BIRD_W = 35;
const BIRD_H = 23;
const INSET = 4;                      // engine's own collision inset
const FLOOR_Y = CANVAS_H - CONFIG.groundHeight;   // 376

/** Deterministic PRNG (mulberry32) so a seed reproduces a round exactly. */
function makeRng(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

class Engine {
  /**
   * @param {function} rng      uniform [0,1) source (spawn randomness)
   * @param {number}   dt       nominal physics timestep (1.0 == 16.667ms)
   * @param {number}   dtJitter fractional dt spread; the real loop computes
   *                            dt = min((now - lastFrame)/16.667, 3), which
   *                            the recon trace measured at 0.93..1.07 (p05..p95)
   *                            with rare excursions outside that. 0 = fixed dt.
   */
  constructor(rng, dt = 1.0, dtJitter = 0) {
    this.rng = rng;
    this.dt = dt;
    this.dtJitter = dtJitter;
    this.cfg = CONFIG;
    this.reset();
  }

  /** The timestep for one step, honouring jitter when configured. */
  stepDt() {
    if (!this.dtJitter) return this.dt;
    return this.dt * (1 + (this.rng() - 0.5) * 2 * this.dtJitter);
  }

  reset() {
    this.bird = { x: BIRD_X, y: 0.4 * CANVAS_H, width: BIRD_W, height: BIRD_H, velocity: 0 };
    this.pipes = [];
    this.score = 0;
    this.status = 'idle';
    this.elapsed = 0;
    this.lastPipeSpawn = 0;
    this.frames = 0;
    this.deathCause = null;
  }

  get difficulty() { return Math.min(this.score / 40, 1); }
  get currentPipeSpeed() { return this.cfg.pipeSpeed * (1 + 0.6 * this.difficulty); }
  get currentPipeGap() { return this.cfg.pipeGap - 28 * this.difficulty; }
  get currentSpawnInterval() { return this.cfg.pipeSpawnInterval - 550 * this.difficulty; }

  jump() {
    if (this.status === 'gameover') return;
    if (this.status === 'idle') {
      this.status = 'playing';
      this.elapsed = 0;
      this.lastPipeSpawn = 0;
    }
    this.bird.velocity = this.cfg.jumpForce;
  }

  spawnPipe() {
    const e = CANVAS_H - this.cfg.groundHeight - 0.4 * this.cfg.hillHeight;  // 340
    const t = this.currentPipeGap + (this.rng() - 0.5) * 40;
    const s = 60 + this.rng() * (e - t - 60 - 60);
    this.pipes.push({
      x: CANVAS_W + 10, topHeight: s, gap: t,
      width: this.cfg.pipeWidth, passed: false,
    });
  }

  static collides(bird, p, floor) {
    const r = bird.x + INSET;
    const i = bird.x + bird.width - INSET;
    const a = bird.y + INSET;
    const n = bird.y + bird.height - INSET;
    if (i < p.x || r > p.x + p.width) return false;
    const l = p.topHeight + p.gap;
    return a < p.topHeight || n > Math.min(l, floor);
  }

  /** One physics step. Returns null while alive, else the death cause. */
  step() {
    const dt = this.stepDt();
    const b = this.bird;
    const speed = this.currentPipeSpeed;

    b.velocity += this.cfg.gravity * dt;
    b.y += b.velocity * dt;
    if (b.y < 0) { b.y = 0; b.velocity = 0; }
    if (b.y + b.height >= FLOOR_Y) {
      b.y = FLOOR_Y - b.height;
      this.status = 'gameover';
      this.deathCause = 'floor';
      return 'floor';
    }

    this.elapsed += dt * 16.667;
    if (this.elapsed - this.lastPipeSpawn > this.currentSpawnInterval) {
      this.spawnPipe();
      this.lastPipeSpawn = this.elapsed;
    }

    for (let k = this.pipes.length - 1; k >= 0; k--) {
      const p = this.pipes[k];
      p.x -= speed * dt;
      if (!p.passed && p.x + p.width < b.x) { p.passed = true; this.score++; }
      if (p.x + p.width < -10) { this.pipes.splice(k, 1); continue; }
      if (Engine.collides(b, p, FLOOR_Y)) {
        this.status = 'gameover';
        this.deathCause = 'pipe';
        return 'pipe';
      }
    }
    this.frames++;
    return null;
  }

  /** Pipes that still matter, nearest first. */
  relevant(margin = 0) {
    const out = [];
    for (const p of this.pipes) {
      if (p.x + p.width > BIRD_X - margin) out.push(p);
    }
    out.sort((a, b) => a.x - b.x);
    return out;
  }
}

module.exports = {
  CONFIG, CANVAS_W, CANVAS_H, BIRD_X, BIRD_W, BIRD_H, INSET, FLOOR_Y,
  Engine, makeRng,
};
