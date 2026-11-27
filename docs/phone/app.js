// HandFX phone app: camera + on-device hand tracking, landmarks to the Mac over
// a secure WebSocket, HUD from the Mac's status. Video never leaves the phone.
//
// Standalone mode (window.HANDFX.standalone, used by the GitHub Pages build):
// no Mac. The same gesture logic runs on the phone (controller.js, a tested
// port of the Python state machine) so you can try and tune the gestures;
// no MIDI is sent.
import { Controller, observe, uToCc, defaultControl, defaultParams, PARAMS as P_IDS } from "./controller.js";

const CONF = window.HANDFX || {};
const STANDALONE = !!CONF.standalone;
const ASSETS = CONF.assets || "/mp";
const MODEL = CONF.model || "/mp/hand_landmarker.task";

const $ = (id) => document.getElementById(id);
const PARAMS = [
  ["reverb_mix", "Rev mix"], ["reverb_decay", "Rev decay"],
  ["delay_mix", "Dly mix"], ["delay_feedback", "Dly fdbk"],
];
const AXES = {
  space: { x: ["reverb_mix", "delay_mix"], y: ["reverb_decay", "delay_feedback"] },
  reverb: { x: ["reverb_mix"], y: ["reverb_decay"] },
  delay: { x: ["delay_mix"], y: ["delay_feedback"] },
};
const LONG = { reverb_mix: "REVERB MIX", reverb_decay: "REVERB DECAY", delay_mix: "DELAY MIX", delay_feedback: "DELAY FEEDBACK" };
const BONES = [[0,1],[1,2],[2,3],[3,4],[0,5],[5,6],[6,7],[7,8],[5,9],[9,10],[10,11],[11,12],[9,13],[13,14],[14,15],[15,16],[13,17],[17,18],[18,19],[19,20],[0,17]];
const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const COL = { offline: "#8a6a80", disarmed: css("--mauve"), idle: css("--mint"), dwell: css("--amber"), engaged: css("--live") };

// ---------------------------------------------------------------- pairing
let token = new URLSearchParams(location.hash.slice(1)).get("k");
try {
  if (token) localStorage.setItem("handfx.token", token);
  else token = localStorage.getItem("handfx.token");
} catch { /* storage blocked: keep the token for this session only */ }
if (location.hash) history.replaceState(null, "", location.pathname);

// ---------------------------------------------------------------- state
const S = {
  ws: null, wsOk: false, status: null, statusAt: 0, rtt: null, retry: 400,
  facing: (() => { try { return localStorage.getItem("handfx.facing") || "user"; } catch { return "user"; } })(),
  stream: null, landmarker: null, result: null, running: false,
  fps: 0, lastDet: 0, wake: null, drawZone: false, drag: null, lastState: null,
};

// ---------------------------------------------------------------- log
const lines = [];
function log(msg) {
  lines.unshift(msg); lines.length = Math.min(lines.length, 2);
  $("log").textContent = lines.join("  ·  ");
}

// ---------------------------------------------------------------- standalone (no Mac)
const store = {
  get(k, d) { try { const v = localStorage.getItem("handfx." + k); return v ? JSON.parse(v) : d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem("handfx." + k, JSON.stringify(v)); } catch { /* private mode */ } },
};
let local = null;
const localParams = defaultParams();
if (STANDALONE) {
  const control = { ...defaultControl(), area: store.get("area", defaultControl().area), hand: store.get("hand", "Right") };
  const base = Object.fromEntries(P_IDS.map((p) => [p, localParams[p].baseline]));
  local = new Controller(control, store.get("values", base), store.get("mode", "space"), 3 / 4);
  let saveAt = 0;
  local.save = () => {
    const now = performance.now();
    if (now - saveAt < 1000) return;
    saveAt = now;
    store.set("values", local.values); store.set("mode", local.mode);
  };
}
function localCommand(c, arg) {
  if (c === "toggle_arm") local.armed ? local.disarm() : local.arm();
  else if (c === "mode") local.setMode(arg);
  else if (c === "reset_baseline") local.resetValues(Object.fromEntries(P_IDS.map((p) => [p, localParams[p].baseline])));
  else if (c === "set_area") { local.cfg.area = arg; store.set("area", arg); }
}
function localStep(res, v, ts) {
  const aspect = v.videoWidth && v.videoHeight ? v.videoWidth / v.videoHeight : 3 / 4;
  local.aspect = aspect;
  const raw = res.landmarks.map((lm, i) => [
    res.handedness?.[i]?.[0]?.categoryName ?? "?",
    res.handedness?.[i]?.[0]?.score ?? 0,
    lm.map((p) => [1 - p.x, p.y, p.z]),
    (res.worldLandmarks?.[i] ?? lm).map((p) => [p.x, p.y, p.z]),
  ]);
  const st = local.update(ts / 1000, observe(raw, aspect, false));
  local.save();
  const c = local.cfg;
  onStatus({
    type: "status", state: st.state, mode: st.mode, values: st.values,
    ccs: Object.fromEntries(P_IDS.map((p) => [p, uToCc(st.values[p], localParams[p])])),
    dwell: st.dwell, holding: st.holding, latched: st.latched, in_band: st.in_band, selected: st.selected,
    pos: st.pos, anchor: st.anchor, area: c.area, exit_margin: c.exit_margin, side_margin: c.side_margin, hand: c.hand,
    params: Object.fromEntries(P_IDS.map((p) => [p, { cc: localParams[p].cc, ch: localParams[p].channel }])),
    midi_ok: true, events: st.events, calib: null,
  });
}

// ---------------------------------------------------------------- websocket
function connect() {
  if (STANDALONE) {
    S.wsOk = true;
    log("Standalone: gestures run on this phone · no MIDI without HandFX on your Mac");
    return;
  }
  if (!token) {
    setBanner("offline", "Not paired · scan the QR code on your Mac");
    return;
  }
  const ws = new WebSocket(`wss://${location.host}/ws`);
  S.ws = ws;
  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "hello", token, role: "camera", client: deviceName() }));
  };
  ws.onmessage = (ev) => {
    let m; try { m = JSON.parse(ev.data); } catch { return; }
    if (m.type === "welcome") { S.wsOk = true; S.retry = 400; log("Connected to Mac"); }
    else if (m.type === "status") onStatus(m);
    else if (m.type === "pong") S.rtt = performance.now() - m.t;
    else if (m.type === "error" && m.error === "pairing") {
      token = null; try { localStorage.removeItem("handfx.token"); } catch {}
      setBanner("offline", "Pairing code out of date · rescan the QR code on your Mac");
    }
  };
  ws.onclose = () => {
    S.wsOk = false; S.ws = null;
    if (!token) return;
    setTimeout(connect, S.retry);
    S.retry = Math.min(S.retry * 1.6, 2500);
  };
  ws.onerror = () => ws.close();
}
function deviceName() {
  const m = navigator.userAgent.match(/Android [\d.]+; ([^;)]+)/);
  return (m ? m[1] : "phone").trim().slice(0, 40);
}
function send(obj) {
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(obj));
}
function cmd(c, arg) {
  if (STANDALONE) localCommand(c, arg);
  else send({ type: "cmd", cmd: c, arg });
}
if (!STANDALONE) setInterval(() => send({ type: "ping", t: performance.now() }), 1000);

// ---------------------------------------------------------------- status from the Mac
function onStatus(m) {
  const prev = S.status ? S.status.state : null;
  S.status = m; S.statusAt = performance.now();
  if (m.state !== prev) {
    if (m.state === "engaged") navigator.vibrate?.(35);
    else if (prev === "engaged") navigator.vibrate?.([15, 50, 15]);
  }
  (m.events || []).forEach((e) => log(e));
}

// ---------------------------------------------------------------- camera + tracker
async function startCamera() {
  stopCamera();
  S.stream = await navigator.mediaDevices.getUserMedia({
    audio: false,
    video: { facingMode: S.facing, width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30, max: 30 } },
  });
  const v = $("video");
  v.srcObject = S.stream;
  await v.play();
  sizeStage();
}
function stopCamera() {
  S.stream?.getTracks().forEach((t) => t.stop());
  S.stream = null;
}
async function createLandmarker() {
  const { FilesetResolver, HandLandmarker } = await import(ASSETS + "/vision_bundle.mjs");
  const files = await FilesetResolver.forVisionTasks(ASSETS + "/wasm");
  const make = (delegate) => HandLandmarker.createFromOptions(files, {
    baseOptions: { modelAssetPath: MODEL, delegate },
    runningMode: "VIDEO", numHands: 2,
    minHandDetectionConfidence: 0.6, minHandPresenceConfidence: 0.5, minTrackingConfidence: 0.5,
  });
  try { return await make("GPU"); }
  catch (e) { log("GPU unavailable, using CPU"); return await make("CPU"); }
}

const r4 = (v) => Math.round(v * 10000) / 10000;
let lastTs = 0;
function track() {
  const v = $("video");
  if (!S.running) return;
  const next = () => (v.requestVideoFrameCallback ? v.requestVideoFrameCallback(track) : requestAnimationFrame(track));
  if (v.readyState >= 2 && S.landmarker) {
    let ts = performance.now();
    if (ts <= lastTs) ts = lastTs + 1;
    lastTs = ts;
    const res = S.landmarker.detectForVideo(v, ts);
    S.result = res;
    const dt = ts - S.lastDet; S.lastDet = ts;
    if (dt > 0 && dt < 1000) S.fps = S.fps ? S.fps * 0.9 + (1000 / dt) * 0.1 : 1000 / dt;
    if (STANDALONE) localStep(res, v, ts);
    // drop frames rather than queue them if Wi-Fi is slow (keeps latency low)
    else if (S.ws && S.ws.readyState === 1 && S.ws.bufferedAmount < 24000) {
      const hands = res.landmarks.map((lm, i) => ({
        label: res.handedness?.[i]?.[0]?.categoryName ?? "?",
        score: r4(res.handedness?.[i]?.[0]?.score ?? 0),
        lm: lm.map((p) => [r4(p.x), r4(p.y), r4(p.z)]),
        wlm: (res.worldLandmarks?.[i] ?? lm).map((p) => [r4(p.x), r4(p.y), r4(p.z)]),
      }));
      S.ws.send(JSON.stringify({ type: "frame", ts, w: v.videoWidth, h: v.videoHeight, hands }));
    }
  }
  draw();
  next();
}

// ---------------------------------------------------------------- HUD drawing
const cv = $("cv"), ctx = cv.getContext("2d");
let W = 0, H = 0;
function sizeStage() {
  const v = $("video");
  if (v.videoWidth) $("stage").style.aspectRatio = `${v.videoWidth} / ${v.videoHeight}`;
  const r = cv.getBoundingClientRect();
  const dpr = Math.min(devicePixelRatio || 1, 2);
  W = r.width; H = r.height;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
new ResizeObserver(sizeStage).observe($("stage"));
const X = (x) => x * W, Y = (y) => y * H;
const mono = (px, wt = 700) => `${wt} ${px}px Menlo, "Roboto Mono", monospace`;
function hexA(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}
function brackets(x0, y0, x1, y1, L) {
  L = Math.min(L, (x1 - x0) / 2, (y1 - y0) / 2);
  ctx.beginPath();
  [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]].forEach(([x, y, dx, dy]) => {
    ctx.moveTo(x + dx * L, y); ctx.lineTo(x, y); ctx.lineTo(x, y + dy * L);
  });
  ctx.stroke();
}
function diamond(x, y, r, fill) {
  ctx.beginPath(); ctx.moveTo(x, y - r); ctx.lineTo(x + r, y); ctx.lineTo(x, y + r); ctx.lineTo(x - r, y); ctx.closePath();
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  ctx.stroke();
}
function glow(ax, ay, bx, by, col, w) {
  ctx.save(); ctx.strokeStyle = col; ctx.lineCap = "round"; ctx.shadowColor = col; ctx.shadowBlur = 10; ctx.lineWidth = w;
  ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke(); ctx.restore();
}
function statusFresh() { return S.status && performance.now() - S.statusAt < 1000; }
function stateName() { return statusFresh() ? S.status.state : "offline"; }

function draw() {
  if (!W) return;
  const v = $("video"), st = S.status, state = stateName(), col = COL[state], live = state === "engaged";
  ctx.fillStyle = css("--panel"); ctx.fillRect(0, 0, W, H);
  if (v.readyState >= 2) {  // mirrored selfie view
    ctx.save(); ctx.translate(W, 0); ctx.scale(-1, 1); ctx.drawImage(v, 0, 0, W, H); ctx.restore();
    ctx.fillStyle = "rgba(70,0,50,0.28)"; ctx.fillRect(0, 0, W, H);
  }
  if (st) {
    const a = st.area, ey = Math.min(1, a.y1 + st.exit_margin);
    ctx.fillStyle = hexA(col, 0.14); ctx.fillRect(X(a.x0), Y(a.y1), X(a.x1) - X(a.x0), Y(ey) - Y(a.y1));
    ctx.setLineDash([4, 4]); ctx.strokeStyle = hexA(col, 0.75); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(X(a.x0), Y(ey)); ctx.lineTo(X(a.x1), Y(ey)); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = hexA(col, 0.9); ctx.font = mono(9); ctx.fillText("RELEASE ▼", X(a.x0) + 3, Y(ey) + 12);
    if (live) { ctx.fillStyle = "rgba(255,45,61,0.16)"; ctx.fillRect(X(a.x0), Y(a.y0), X(a.x1) - X(a.x0), Y(a.y1) - Y(a.y0)); }
    ctx.strokeStyle = hexA(col, 0.3); ctx.strokeRect(X(a.x0), Y(a.y0), X(a.x1) - X(a.x0), Y(a.y1) - Y(a.y0));
    ctx.strokeStyle = col; ctx.lineWidth = live ? 3 : 2; brackets(X(a.x0), Y(a.y0), X(a.x1), Y(a.y1), 18);
    ctx.fillStyle = col; ctx.font = mono(9); ctx.fillText(`${st.hand.toUpperCase()} HAND ZONE`, X(a.x0) + 24, Y(a.y1) - 6);
  }
  // hands: drawn from this phone's own result (no network delay)
  const res = S.result;
  if (res) {
    res.landmarks.forEach((lm, i) => {
      const pts = lm.map((p) => [X(1 - p.x), Y(p.y)]);
      const selected = st && statusFresh() && st.selected === i;
      drawHand(pts, selected, live, res.handedness?.[i]?.[0]?.categoryName ?? "?");
    });
  }
  if (st && statusFresh() && st.pos) {
    const px = X(st.pos[0]), py = Y(st.pos[1]);
    if (st.anchor) {
      const ax = X(st.anchor[0]), ay = Y(st.anchor[1]);
      glow(ax, ay, px, py, css("--gold"), 2);
      ctx.strokeStyle = css("--gold"); ctx.lineWidth = 2; diamond(ax, ay, 7);
    }
    ctx.strokeStyle = col; ctx.lineWidth = 2; diamond(px, py, 8, hexA(col, 0.35));
    if (state === "dwell") {
      ctx.lineWidth = 4; ctx.strokeStyle = css("--line");
      ctx.beginPath(); ctx.arc(px, py, 24, 0, 7); ctx.stroke();
      ctx.strokeStyle = col; ctx.beginPath(); ctx.arc(px, py, 24, -Math.PI / 2, -Math.PI / 2 + st.dwell * Math.PI * 2); ctx.stroke();
    }
  }
  if (st) axisBars(st, live);
  if (st && statusFresh() && st.calib && (st.calib.phase === "play" || st.calib.phase === "raise")) {
    ctx.fillStyle = "rgba(20,7,15,0.85)"; ctx.fillRect(0, H - 40, W, 40);
    ctx.fillStyle = css("--line"); ctx.fillRect(12, H - 12, W - 24, 5);
    ctx.fillStyle = css("--gold"); ctx.fillRect(12, H - 12, (W - 24) * st.calib.progress, 5);
    ctx.font = mono(10, 800);
    ctx.fillText(st.calib.phase === "play" ? "1/2 PLAY NORMALLY" : "2/2 RAISE OPEN HAND, HOLD STILL", 12, H - 20);
  }
  if (S.drag) {
    ctx.setLineDash([5, 4]); ctx.strokeStyle = css("--pink"); ctx.lineWidth = 2;
    ctx.strokeRect(X(S.drag.x0), Y(S.drag.y0), X(S.drag.x1) - X(S.drag.x0), Y(S.drag.y1) - Y(S.drag.y0)); ctx.setLineDash([]);
  }
  ctx.strokeStyle = "rgba(255,79,160,0.75)"; ctx.lineWidth = 2; brackets(4, 4, W - 4, H - 4, 18);
  let txt = { offline: "NO MAC", disarmed: "DISARMED", idle: "ARMED", dwell: "ENGAGING", engaged: "● LIVE" }[state];
  if (S.drawZone) txt = "DRAG TO DRAW ZONE";
  else if (live && st.holding) txt += " · HAND LOST";
  else if (live && st.in_band) txt += " · FROZEN";
  else if (state === "idle" && st.latched) txt += " · LOWER/CLOSE FIRST";
  ctx.font = mono(11, 800);
  const tw = ctx.measureText(txt).width + 18;
  ctx.fillStyle = live ? "rgba(255,45,61,0.92)" : "rgba(20,7,15,0.85)"; ctx.strokeStyle = col; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.roundRect ? ctx.roundRect(10, 10, tw, 23, 3) : ctx.rect(10, 10, tw, 23); ctx.fill(); ctx.stroke();
  ctx.fillStyle = live ? "#fff" : col; ctx.textBaseline = "middle"; ctx.fillText(txt, 19, 22); ctx.textBaseline = "alphabetic";
}
function drawHand(pts, selected, live, label) {
  ctx.save(); ctx.lineCap = "round";
  if (selected) {
    const g = live ? css("--live") : css("--pink");
    ctx.strokeStyle = g; ctx.lineWidth = 6; ctx.globalAlpha = 0.35; ctx.shadowColor = g; ctx.shadowBlur = 12;
    BONES.forEach(([a, b]) => { ctx.beginPath(); ctx.moveTo(...pts[a]); ctx.lineTo(...pts[b]); ctx.stroke(); });
    ctx.globalAlpha = 1; ctx.shadowBlur = 0; ctx.strokeStyle = live ? "#fff" : css("--pink-soft"); ctx.lineWidth = 1.6;
    BONES.forEach(([a, b]) => { ctx.beginPath(); ctx.moveTo(...pts[a]); ctx.lineTo(...pts[b]); ctx.stroke(); });
    ctx.fillStyle = css("--bg"); ctx.strokeStyle = g; ctx.lineWidth = 1.4;
    pts.forEach(([x, y]) => { ctx.beginPath(); ctx.arc(x, y, 2.6, 0, 7); ctx.fill(); ctx.stroke(); });
  } else {
    ctx.strokeStyle = "rgba(170,130,190,0.55)"; ctx.lineWidth = 1;
    BONES.forEach(([a, b]) => { ctx.beginPath(); ctx.moveTo(...pts[a]); ctx.lineTo(...pts[b]); ctx.stroke(); });
  }
  ctx.fillStyle = selected ? css("--text") : css("--dim"); ctx.font = mono(8.5);
  ctx.fillText(label.toUpperCase(), pts[0][0] + 6, pts[0][1] + 14);
  ctx.restore();
}
function axisBars(st, live) {
  const ax = AXES[st.mode], on = live ? css("--live") : css("--pink");
  const xv = st.values[ax.x[0]], yv = st.values[ax.y[0]];
  const bx0 = W * 0.08, bx1 = W * 0.6, by = H - 14;
  ctx.lineCap = "round"; ctx.lineWidth = 4; ctx.strokeStyle = css("--line");
  ctx.beginPath(); ctx.moveTo(bx0, by); ctx.lineTo(bx1, by); ctx.stroke();
  glow(bx0, by, bx0 + (bx1 - bx0) * xv, by, on, 2.5);
  ctx.strokeStyle = on; ctx.lineWidth = 2; diamond(bx0 + (bx1 - bx0) * xv, by, 5, css("--bg"));
  ctx.fillStyle = css("--dim"); ctx.font = mono(8.5); ctx.fillText("X " + ax.x.map((p) => LONG[p]).join(" + "), bx0, by - 9);
  const yx = W - 12, ya = H * 0.86, yb = H * 0.14;
  ctx.lineWidth = 4; ctx.strokeStyle = css("--line"); ctx.beginPath(); ctx.moveTo(yx, ya); ctx.lineTo(yx, yb); ctx.stroke();
  glow(yx, ya, yx, ya + (yb - ya) * yv, on, 2.5);
  ctx.strokeStyle = on; ctx.lineWidth = 2; diamond(yx, ya + (yb - ya) * yv, 5, css("--bg"));
  ctx.save(); ctx.translate(yx - 9, (ya + yb) / 2); ctx.rotate(-Math.PI / 2); ctx.textAlign = "center";
  ctx.fillStyle = css("--dim"); ctx.fillText("Y " + ax.y.map((p) => LONG[p]).join(" + "), 0, 0); ctx.restore();
}

// ---------------------------------------------------------------- controls + gauges
const R = 44, CIRC = 2 * Math.PI * R, SWEEP = CIRC * 0.75;
PARAMS.forEach(([id, name]) => {
  const d = document.createElement("div");
  d.className = "gauge"; d.id = "g-" + id;
  d.innerHTML = `<div class="name">${name}</div><div class="chip" hidden></div>
    <svg viewBox="0 0 120 108" role="img" aria-label="${LONG[id]}">
      <g transform="rotate(135 60 58)">
        <circle class="arc-bg" cx="60" cy="58" r="${R}" stroke-dasharray="${SWEEP} ${CIRC}"/>
        <circle class="arc" cx="60" cy="58" r="${R}" stroke-dasharray="0 ${CIRC}"/>
      </g><text class="val" x="60" y="68" text-anchor="middle">–</text></svg>
    <div class="cc">CC–</div>`;
  $("gauges").appendChild(d);
});
function renderChrome() {
  const st = S.status, fresh = statusFresh(), state = stateName();
  const c = $("conn");
  c.dataset.ok = String(fresh && S.wsOk);
  c.textContent = STANDALONE ? "Standalone · no MIDI"
    : fresh && S.wsOk ? `Mac ${S.rtt != null ? Math.round(S.rtt) + " ms" : "linked"}` : "Not connected";
  if (STANDALONE) c.dataset.ok = "true";
  const cal = fresh && st ? st.calib : null;
  if (!fresh && STANDALONE) setBanner("disarmed", S.running ? "Point the camera at yourself" : "Tap Start camera");
  else if (!fresh) setBanner("offline", token ? "Mac not responding · values held on the Mac" : "Not paired · scan the QR code on your Mac");
  else if (cal) setBanner("calib", cal.message);
  else if (state !== S.lastState || state === "engaged" || S.lastState === "calib") {
    const text = {
      disarmed: "Disarmed · gestures cannot change audio",
      idle: "Armed · hold an open hand still in the zone",
      dwell: "Engaging… keep the open hand still",
      engaged: st.holding ? "● LIVE · hand lost, values holding" : "● LIVE · your hand is controlling audio",
    }[state];
    setBanner(state, text + (st.midi_ok ? "" : " · MIDI ERROR ON MAC"));
  }
  S.lastState = !fresh ? "offline" : cal ? "calib" : state;
  const busy = !!cal && (cal.phase === "play" || cal.phase === "raise");
  $("calib").textContent = STANDALONE ? `Hand: ${local.cfg.hand}` : busy ? "Cancel" : "Calibrate";
  $("calib").disabled = !fresh;
  const showPanel = !!cal && (cal.phase === "done" || cal.phase === "failed");
  $("calib-panel").hidden = !showPanel;
  if (showPanel) {
    $("calib-text").textContent = cal.phase === "done" ? cal.summary : cal.message;
    $("calib-apply").disabled = cal.phase !== "done";
  }
  const armed = fresh && state !== "disarmed";
  const arm = $("arm");
  arm.dataset.armed = String(armed);
  arm.textContent = armed ? "Armed · tap to disarm" : "Disarmed · tap to arm";
  ["arm", "m-space", "m-reverb", "m-delay", "reset", "zone"].forEach((id) => ($(id).disabled = !fresh));
  if (!st) return;
  ["space", "reverb", "delay"].forEach((m) => $("m-" + m).setAttribute("aria-pressed", String(st.mode === m)));
  const ax = AXES[st.mode];
  PARAMS.forEach(([id]) => {
    const el = $("g-" + id), cc = st.ccs[id], p = st.params[id];
    const axis = ax.x.includes(id) ? "X" : ax.y.includes(id) ? "Y" : "";
    el.classList.toggle("on", !!axis); el.classList.toggle("live", !!axis && state === "engaged");
    const chip = el.querySelector(".chip"); chip.hidden = !axis; chip.textContent = axis;
    el.querySelector(".arc").setAttribute("stroke-dasharray", `${(SWEEP * cc) / 127} ${CIRC}`);
    el.querySelector(".val").textContent = cc;
    el.querySelector(".cc").textContent = `CC${p.cc} CH${p.ch}`;
  });
  $("meta").textContent = STANDALONE
    ? `${S.fps ? Math.round(S.fps) : "—"} fps tracking · standalone, nothing leaves this phone`
    : `${S.fps ? Math.round(S.fps) : "—"} fps tracking · ${S.rtt != null ? Math.round(S.rtt) : "—"} ms round trip`;
}
function setBanner(state, text) {
  const b = $("banner");
  b.dataset.s = state;
  if (b.textContent !== text) b.textContent = text;
}
setInterval(renderChrome, 100);

$("arm").onclick = () => cmd("toggle_arm");
["space", "reverb", "delay"].forEach((m) => ($("m-" + m).onclick = () => cmd("mode", m)));
$("reset").onclick = () => cmd("reset_baseline");
$("calib").onclick = () => {
  if (STANDALONE) {  // no calibration without the Mac; this button picks the controlling hand
    local.cfg.hand = local.cfg.hand === "Right" ? "Left" : "Right";
    store.set("hand", local.cfg.hand);
    log(`Controlling hand: ${local.cfg.hand}`);
    return;
  }
  const c = S.status && S.status.calib;
  cmd(c && (c.phase === "play" || c.phase === "raise") ? "calibrate_cancel" : "calibrate_start");
};
$("calib-apply").onclick = () => cmd("calibrate_apply");
$("calib-discard").onclick = () => cmd("calibrate_cancel");
$("zone").onclick = () => {
  S.drawZone = !S.drawZone;
  $("zone").setAttribute("aria-pressed", String(S.drawZone));
};
$("flip").onclick = async () => {
  S.facing = S.facing === "user" ? "environment" : "user";
  try { localStorage.setItem("handfx.facing", S.facing); } catch {}
  if (S.running) await startCamera().catch((e) => log("Camera: " + e.message));
};
$("full").onclick = () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen?.().catch(() => {});
};

// draw the activation zone by dragging on the preview (mirrored-view coords)
const stage = $("stage");
function norm(e) {
  const r = stage.getBoundingClientRect();
  return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
}
stage.addEventListener("pointerdown", (e) => {
  if (!S.drawZone) return;
  const p = norm(e); S.drag = { sx: p.x, sy: p.y, x0: p.x, y0: p.y, x1: p.x, y1: p.y };
  stage.setPointerCapture(e.pointerId);
});
stage.addEventListener("pointermove", (e) => {
  if (!S.drag) return;
  const p = norm(e), d = S.drag;
  Object.assign(d, { x0: Math.min(d.sx, p.x), x1: Math.max(d.sx, p.x), y0: Math.min(d.sy, p.y), y1: Math.max(d.sy, p.y) });
});
stage.addEventListener("pointerup", () => {
  const d = S.drag; S.drag = null;
  if (!d) return;
  if (d.x1 - d.x0 > 0.06 && d.y1 - d.y0 > 0.06) {
    cmd("set_area", { x0: d.x0, y0: d.y0, x1: d.x1, y1: d.y1 });
    S.drawZone = false; $("zone").setAttribute("aria-pressed", "false");
    log("Zone updated");
  }
});

// keep the screen on while performing
async function wakeLock() {
  try { S.wake = await navigator.wakeLock?.request("screen"); } catch { /* not granted */ }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && S.running) wakeLock();
});

// ---------------------------------------------------------------- start
$("start-btn").onclick = async () => {
  const msg = $("start-msg");
  if (!window.isSecureContext || !navigator.mediaDevices) {
    msg.textContent = STANDALONE ? "Camera needs a secure (https) page." : "Camera needs HTTPS. Open the setup page shown on your Mac and install the HandFX certificate.";
    return;
  }
  $("start-btn").disabled = true;
  try {
    msg.textContent = "Starting camera…";
    await startCamera();
    msg.textContent = "Loading hand tracker…";
    S.landmarker = S.landmarker || (await createLandmarker());
    $("start").hidden = true;
    S.running = true;
    wakeLock();
    track();
  } catch (e) {
    $("start-btn").disabled = false;
    msg.textContent = e && e.name === "NotAllowedError"
      ? "Camera permission was denied. Allow it for this site in Chrome's site settings, then try again."
      : "Could not start: " + (e && e.message ? e.message : e);
  }
};

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("sw.js").catch(() => { /* untrusted cert: works without offline cache */ });
}
connect();
