"""Wire format between the phone app and the Mac (JSON over a secure WebSocket).

Phone -> Mac
  {"type": "hello", "token": str, "client": str}
  {"type": "frame", "ts": phone_ms, "w": int, "h": int,
   "hands": [{"label": "Left"|"Right", "score": float,
              "lm": [[x, y, z] * 21],     # normalized, UNMIRRORED camera image
              "wlm": [[x, y, z] * 21]}]}  # world landmarks (meters)
  {"type": "cmd", "cmd": <command>, "arg": ...}
  {"type": "ping", "t": phone_ms}

Mac -> phone
  {"type": "welcome", ...} / {"type": "status", ...} / {"type": "pong", "t": ...}

Only landmarks travel over the network. Video never leaves the phone.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from handfx.config import MODES, Area

MAX_HANDS = 4
N_LANDMARKS = 21
COMMANDS = {
    "arm", "disarm", "toggle_arm", "mode", "mode_next", "reset_baseline", "set_area",
    "calibrate_start", "calibrate_cancel", "calibrate_apply",
}  # fmt: skip


class ProtocolError(ValueError):
    pass


Pts = list[tuple[float, float, float]]


@dataclass
class Frame:
    ts_ms: float
    aspect: float
    hands: list[tuple[str, float, Pts, Pts]]  # label, score, image lm, world lm


def _num(v: Any, lo: float = -1e6, hi: float = 1e6) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ProtocolError("bad number")
    return min(hi, max(lo, float(v)))


def _pts(v: Any, lo: float, hi: float) -> Pts:
    if not isinstance(v, list) or len(v) != N_LANDMARKS:
        raise ProtocolError("expected 21 landmarks")
    out = []
    for p in v:
        if not isinstance(p, list) or len(p) != 3:
            raise ProtocolError("landmark must be [x, y, z]")
        out.append((_num(p[0], lo, hi), _num(p[1], lo, hi), _num(p[2], lo, hi)))
    return out


def parse_frame(msg: dict) -> Frame:
    ts = _num(msg.get("ts"), 0, 1e13)
    w = _num(msg.get("w", 640), 1, 10000)
    h = _num(msg.get("h", 480), 1, 10000)
    hands_in = msg.get("hands", [])
    if not isinstance(hands_in, list) or len(hands_in) > MAX_HANDS:
        raise ProtocolError("bad hands list")
    hands = []
    for hd in hands_in:
        if not isinstance(hd, dict):
            raise ProtocolError("hand must be an object")
        label = hd.get("label")
        if label not in ("Left", "Right"):
            label = "?"
        score = _num(hd.get("score", 0.0), 0.0, 1.0)
        lm = _pts(hd.get("lm"), -2.0, 3.0)
        wlm = _pts(hd.get("wlm"), -2.0, 2.0) if hd.get("wlm") is not None else lm
        hands.append((label, score, lm, wlm))
    return Frame(ts, w / h, hands)


def parse_command(msg: dict) -> tuple[str, Any]:
    cmd = msg.get("cmd")
    if cmd not in COMMANDS:
        raise ProtocolError(f"unknown command {cmd!r}")
    arg = msg.get("arg")
    if cmd == "mode":
        if arg not in MODES:
            raise ProtocolError("bad mode")
    elif cmd == "set_area":
        if not isinstance(arg, dict):
            raise ProtocolError("area must be an object")
        a = Area(*(_num(arg.get(k), 0.0, 1.0) for k in ("x0", "y0", "x1", "y1"))).normalized()
        if a.x1 - a.x0 < 0.05 or a.y1 - a.y0 < 0.05:
            raise ProtocolError("area too small")
        arg = a
    else:
        arg = None
    return cmd, arg


def status_message(snap, cfg) -> dict:
    """Everything the phone needs to draw the HUD (small: ~1 KB)."""
    st = snap.status
    c = cfg.control
    r = lambda v: round(v, 4)  # noqa: E731
    return {
        "type": "status",
        "state": st.state.value,
        "mode": st.mode,
        "ccs": snap.ccs,
        "values": {k: r(v) for k, v in st.values.items()},
        "dwell": r(st.dwell),
        "holding": st.holding,
        "latched": st.latched,
        "in_band": st.in_band,
        "selected": st.selected,
        "pos": [r(st.pos[0]), r(st.pos[1])] if st.pos else None,
        "anchor": [r(st.anchor[0]), r(st.anchor[1])] if st.anchor else None,
        "area": {"x0": c.area.x0, "y0": c.area.y0, "x1": c.area.x1, "y1": c.area.y1},
        "exit_margin": c.exit_margin,
        "side_margin": c.side_margin,
        "hand": c.hand,
        "params": {
            p: {"cc": pc.cc, "ch": pc.channel} for p, pc in cfg.params.items()
        },
        "midi_ok": not snap.midi_msg,
        "midi_msg": snap.midi_msg,
        "events": snap.log[-4:],
        "calib": (
            {k: snap.calibration[k] for k in ("phase", "progress", "message", "summary")}
            if snap.calibration
            else None
        ),
    }
