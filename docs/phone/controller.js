// JavaScript port of handfx/controller.py, handshape.py, filters.py and
// mapping.py, used by the phone app's standalone mode (no Mac). Kept
// line-for-line equivalent; tests/test_js_parity.py runs both on the same
// hand streams and requires identical results.

export const PARAMS = ["reverb_mix", "reverb_decay", "delay_mix", "delay_feedback"];
export const MODES = ["space", "reverb", "delay"];
export const MODE_AXES = {
  space: { x: ["reverb_mix", "delay_mix"], y: ["reverb_decay", "delay_feedback"] },
  reverb: { x: ["reverb_mix"], y: ["reverb_decay"] },
  delay: { x: ["delay_mix"], y: ["delay_feedback"] },
};

export function defaultControl() {
  return {
    hand: "Right",
    area: { x0: 0.42, y0: 0.10, x1: 0.96, y1: 0.55 },
    dwell_s: 0.35, still_speed: 0.6, dwell_glitch_s: 0.10, open_min_digits: 4, min_hand_size: 0.06,
    exit_margin: 0.06, side_margin: 0.12, exit_confirm_s: 0.06, exit_hold_s: 0.25, exit_stroke_speed: 0.8,
    clutch_enabled: true, fist_max_digits: 1, clutch_s: 0.25,
    loss_grace_s: 0.25, resync_gap_s: 0.08, max_speed: 4.0, continuity_radius: 0.08,
    deadzone: 0.012, sensitivity: 1.0, x_travel: 0.35, y_travel: 0.30, max_value_rate: 4.0,
    smoothing_min_cutoff: 2.5, smoothing_beta: 6.0,
  };
}

export function defaultParams() {
  return {
    reverb_mix: { channel: 1, cc: 20, lo: 0, hi: 127, curve: 1.0, baseline: 0.25 },
    reverb_decay: { channel: 1, cc: 21, lo: 0, hi: 127, curve: 1.4, baseline: 0.40 },
    delay_mix: { channel: 1, cc: 22, lo: 0, hi: 115, curve: 1.0, baseline: 0.20 },
    delay_feedback: { channel: 1, cc: 23, lo: 0, hi: 105, curve: 1.2, baseline: 0.30 },
  };
}

const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
// Python's round() is banker's rounding; match it so CC values are identical.
function pyRound(x) {
  const f = Math.floor(x), d = x - f;
  if (Math.abs(d - 0.5) < 1e-12) return f % 2 === 0 ? f : f + 1;
  return Math.round(x);
}
export function uToCc(u, p) {
  return pyRound(p.lo + (p.hi - p.lo) * Math.pow(clamp01(u), p.curve));
}

// ---------------------------------------------------------------- handshape
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const len = (v) => Math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
const dist = (a, b) => len(sub(a, b));
function cos(a, b) {
  const la = len(a), lb = len(b);
  if (la < 1e-9 || lb < 1e-9) return 0;
  return (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (la * lb);
}
const FINGERS = [[5, 6, 8], [9, 10, 12], [13, 14, 16], [17, 18, 20]];
function fingerExtended(lm, mcp, pip, tip) {
  const straight = cos(sub(lm[pip], lm[mcp]), sub(lm[tip], lm[pip])) > 0.55;
  const reaching = dist(lm[tip], lm[0]) > 1.1 * dist(lm[pip], lm[0]);
  return straight && reaching;
}
function thumbExtended(lm) {
  const pw = dist(lm[5], lm[17]);
  if (pw < 1e-9) return false;
  return dist(lm[4], lm[5]) > 0.55 * pw && dist(lm[4], lm[17]) > dist(lm[3], lm[17]);
}
export function countExtended(lm) {
  let n = 0;
  for (const f of FINGERS) if (fingerExtended(lm, ...f)) n++;
  return n + (thumbExtended(lm) ? 1 : 0);
}
const PALM = [0, 5, 9, 13, 17];
export const palmCenter = (lm) => [
  PALM.reduce((s, i) => s + lm[i][0], 0) / 5,
  PALM.reduce((s, i) => s + lm[i][1], 0) / 5,
];
export const handSize = (lm, aspect) => Math.hypot((lm[9][0] - lm[0][0]) * aspect, lm[9][1] - lm[0][1]);

/** raw = [[label, score, lm(mirrored), world], ...] -> HandObs list */
export function observe(raw, aspect, swap = false) {
  return raw.map(([label, score, pts, world], idx) => {
    if (swap && (label === "Left" || label === "Right")) label = label === "Right" ? "Left" : "Right";
    return { label, score, pos: palmCenter(pts), size: handSize(pts, aspect), digits: countExtended(world), idx };
  });
}

// ---------------------------------------------------------------- One Euro
class OneEuro {
  constructor(minCutoff, beta, dCutoff = 1.0) { this.minCutoff = minCutoff; this.beta = beta; this.dCutoff = dCutoff; this.reset(); }
  reset() { this.x = null; this.dx = 0; this.t = null; }
  static alpha(cutoff, dt) { const tau = 1 / (2 * Math.PI * Math.max(cutoff, 1e-6)); return 1 / (1 + tau / dt); }
  filter(t, x) {
    if (this.x === null || this.t === null || t <= this.t) { this.x = x; this.t = t; this.dx = 0; return x; }
    const dt = t - this.t; this.t = t;
    const dx = (x - this.x) / dt;
    const ad = OneEuro.alpha(this.dCutoff, dt);
    this.dx = ad * dx + (1 - ad) * this.dx;
    const a = OneEuro.alpha(this.minCutoff + this.beta * Math.abs(this.dx), dt);
    this.x = a * x + (1 - a) * this.x;
    return this.x;
  }
}

// ---------------------------------------------------------------- controller
const contains = (a, x, y) => a.x0 <= x && x <= a.x1 && a.y0 <= y && y <= a.y1;
const follow = (ref, pos, dz) => (pos - ref > dz ? pos - dz : ref - pos > dz ? pos + dz : ref);

export class Controller {
  constructor(cfg = defaultControl(), values = null, mode = "space", aspect = 16 / 9) {
    this.cfg = cfg; this.aspect = aspect;
    this.mode = MODES.includes(mode) ? mode : "space";
    this.values = Object.fromEntries(PARAMS.map((p) => [p, clamp01((values || {})[p] ?? 0)]));
    this.state = "disarmed"; this.latch = true;
    this.fx = new OneEuro(cfg.smoothing_min_cutoff, cfg.smoothing_beta);
    this.fy = new OneEuro(cfg.smoothing_min_cutoff, cfg.smoothing_beta);
    this.events = [];
    this.raw = null; this.pos = null; this.t = null; this.speed = 0; this.vy = 0; this.resync = true;
    this.frameDt = 1 / 30;
    this.dwellStart = 0; this.lastReady = 0;
    this.anchor = null; this.ref = null; this.exitSince = null; this.fistSince = null;
    this.acc = [0, 0]; this.strokeSince = null; this.holding = false; this.lastDrain = null; this.drainDt = 1 / 30;
  }
  configure(cfg) {
    this.cfg = cfg;
    for (const f of [this.fx, this.fy]) { f.minCutoff = cfg.smoothing_min_cutoff; f.beta = cfg.smoothing_beta; }
  }
  get armed() { return this.state !== "disarmed"; }
  arm() { if (this.state === "disarmed") { this.state = "idle"; this.latch = true; this.events.push("armed"); } }
  disarm() {
    if (this.state === "engaged") this.release("disarmed", true);
    if (this.state !== "disarmed") { this.state = "disarmed"; this.events.push("disarmed"); }
  }
  setMode(m) {
    if (!MODES.includes(m) || m === this.mode) return;
    this.mode = m;
    if (this.state === "engaged" && this.pos) this.anchor = this.pos;
    this.events.push(`mode ${m}`);
  }
  nextMode() { this.setMode(MODES[(MODES.indexOf(this.mode) + 1) % MODES.length]); }
  resetValues(baseline) {
    for (const p of PARAMS) this.values[p] = clamp01(baseline[p] ?? this.values[p]);
    if (this.state === "engaged" && this.pos) this.anchor = this.pos;
    this.acc = [0, 0];
    this.events.push("reset to baseline");
  }

  trackDist(h) {
    const ref = this.raw ?? h.pos;
    return Math.hypot((h.pos[0] - ref[0]) * this.aspect, h.pos[1] - ref[1]);
  }
  select(t, hands) {
    const c = this.cfg;
    const big = hands.filter((h) => h.size >= c.min_hand_size);
    const want = big.filter((h) => h.label === c.hand);
    const trackValid = this.raw !== null && this.t !== null && t - this.t <= c.loss_grace_s;
    const argmin = (arr, key) => arr.reduce((b, h) => (b === null || key(h) < key(b) ? h : b), null);
    if (trackValid && (this.state === "engaged" || this.state === "dwell")) {
      const dt = Math.max(t - this.t, 1 / 120);
      const limit = Math.max(c.continuity_radius, c.max_speed * dt);
      for (const [pool, lim] of [[want, limit], [big, c.continuity_radius]]) {
        if (pool.length) {
          const best = argmin(pool, (h) => this.trackDist(h));
          if (this.trackDist(best) <= lim) return best;
        }
      }
      return null;
    }
    if (!want.length) return null;
    const a = c.area, cx = (a.x0 + a.x1) / 2, cy = (a.y0 + a.y1) / 2;
    const inside = want.filter((h) => contains(a, h.pos[0], h.pos[1]));
    const best = argmin(inside.length ? inside : want, (h) => Math.hypot(h.pos[0] - cx, h.pos[1] - cy));
    if (trackValid && this.trackDist(best) > Math.max(c.continuity_radius, c.max_speed * Math.max(t - this.t, 1 / 120))) {
      this.t = null;
    }
    return best;
  }

  update(t, hands) {
    const c = this.cfg, area = c.area;
    const h = this.select(t, hands);
    if (h) {
      const gap = this.t !== null ? t - this.t : Infinity;
      if (gap > Math.max(c.resync_gap_s, 2.5 * this.frameDt)) { this.fx.reset(); this.fy.reset(); this.resync = true; }
      if (gap < 0.5) this.frameDt = 0.9 * this.frameDt + 0.1 * gap;
      const prev = this.pos;
      const pos = [this.fx.filter(t, h.pos[0]), this.fy.filter(t, h.pos[1])];
      if (prev && !this.resync && gap > 0) {
        const vx = (pos[0] - prev[0]) / gap;
        this.vy = (pos[1] - prev[1]) / gap;
        this.speed = Math.hypot(vx * this.aspect, this.vy);
      } else { this.speed = 0; this.vy = 0; }
      this.raw = h.pos; this.pos = pos; this.t = t;
    } else if (this.t !== null && t - this.t > c.loss_grace_s) {
      this.raw = this.pos = this.t = null; this.speed = 0;
    }
    const pos = h ? this.pos : null;
    const isOpen = !!h && h.digits >= c.open_min_digits;
    const inArea = !!pos && contains(area, pos[0], pos[1]);
    const still = this.speed <= c.still_speed && !this.resync;
    const ready = isOpen && inArea && still;
    const inBand = !!pos && pos[1] > area.y1;

    if (this.state === "idle" || this.state === "dwell") this.updateWaiting(t, h, pos, isOpen, inArea, ready);
    else if (this.state === "engaged") this.updateEngaged(t, h, pos);
    if (h) this.resync = false;

    const ev = this.events; this.events = [];
    return {
      state: this.state, mode: this.mode, values: { ...this.values },
      dwell: this.state === "dwell" && c.dwell_s > 0 ? Math.min(1, (t - this.dwellStart) / c.dwell_s) : this.state === "engaged" ? 1 : 0,
      holding: this.state === "engaged" && this.holding,
      latched: this.latch && (this.state === "idle" || this.state === "dwell"),
      selected: h ? h.idx : null, pos, anchor: this.state === "engaged" ? this.anchor : null,
      is_open: isOpen, in_area: inArea, in_band: inBand && this.state === "engaged", events: ev,
    };
  }

  updateWaiting(t, h, pos, isOpen, inArea, ready) {
    if (this.latch) {
      if (!h || !inArea || !isOpen) this.latch = false;
      this.state = "idle";
      return;
    }
    if (ready) {
      if (this.state === "idle") { this.state = "dwell"; this.dwellStart = t; }
      this.lastReady = t;
      if (t - this.dwellStart >= this.cfg.dwell_s) this.engage(pos);
    } else if (this.state === "dwell" && t - this.lastReady > this.cfg.dwell_glitch_s) this.state = "idle";
  }

  engage(pos) {
    this.state = "engaged"; this.anchor = pos; this.ref = pos;
    this.exitSince = this.fistSince = this.strokeSince = null;
    this.acc = [0, 0]; this.lastDrain = null; this.holding = false;
    this.events.push("engaged");
  }

  updateEngaged(t, h, pos) {
    const c = this.cfg, area = c.area;
    this.drainDt = this.lastDrain !== null ? t - this.lastDrain : 1 / 30;
    this.lastDrain = t;
    if (!h) {
      if (this.t === null) this.release("tracking lost - values held", false);
      else this.holding = true;
      return;
    }
    this.holding = false;
    let prevRef = this.ref ?? pos, ref;
    if (this.resync) { ref = pos; prevRef = pos; }
    else ref = [follow(prevRef[0], pos[0], c.deadzone / this.aspect), follow(prevRef[1], pos[1], c.deadzone)];
    this.ref = ref;

    const below = pos[1] > area.y1 + c.exit_margin;
    const outside = pos[0] < area.x0 - c.side_margin || pos[0] > area.x1 + c.side_margin || pos[1] < area.y0 - c.side_margin;
    if (below || outside) {
      if (this.exitSince === null) this.exitSince = t;
      if (t - this.exitSince >= c.exit_confirm_s) {
        this.release(below ? "lowered out of area - values held" : "left area - values held", true);
        return;
      }
    } else this.exitSince = null;

    const closing = c.clutch_enabled && h.digits <= c.fist_max_digits;
    if (closing) {
      if (this.fistSince === null) this.fistSince = t;
      if (t - this.fistSince >= c.clutch_s) { this.release("hand closed - values held", true); return; }
    } else this.fistSince = null;

    const frozen = pos[1] > area.y1 || below || outside || closing;
    if (!frozen) {
      const k = c.sensitivity;
      this.acc[0] += ((ref[0] - prevRef[0]) / c.x_travel) * k;
      this.acc[1] += (-(ref[1] - prevRef[1]) / c.y_travel) * k;
      this.acc = this.acc.map((a) => Math.max(-1, Math.min(1, a)));
    }
    const fastDown = this.vy > c.exit_stroke_speed && c.exit_hold_s > 0;
    if (fastDown) {
      if (this.strokeSince === null) this.strokeSince = t;
      if (t - this.strokeSince <= c.exit_hold_s) return;
    } else this.strokeSince = null;
    this.drain();
  }

  drain() {
    const step = this.cfg.max_value_rate * Math.min(Math.max(this.drainDt, 1 / 240), 0.05);
    const axes = MODE_AXES[this.mode];
    ["x", "y"].forEach((name, i) => {
      const a = this.acc[i];
      if (a === 0) return;
      const d = Math.max(-step, Math.min(step, a));
      this.acc[i] = a - d;
      const ps = axes[name];
      for (const p of ps) this.values[p] = clamp01(this.values[p] + d);
      if (ps.every((p) => (a > 0 ? this.values[p] >= 1 : this.values[p] <= 0))) this.acc[i] = 0;
    });
  }

  release(reason, latch) {
    this.state = "idle"; this.latch = latch; this.anchor = null;
    this.exitSince = this.fistSince = this.strokeSince = null; this.holding = false;
    if (this.acc.some((a) => Math.abs(a) > 1e-6)) this.events.push("discarded exit-stroke motion");
    this.acc = [0, 0];
    this.events.push(`released: ${reason}`);
  }
}
