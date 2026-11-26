"""Settings model with tolerant JSON load/save.

All positions are normalized to the *mirrored* camera frame: x in [0, 1]
from screen-left to screen-right, y in [0, 1] from top to bottom.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PARAMS = ("reverb_mix", "reverb_decay", "delay_mix", "delay_feedback")
PARAM_LABELS = {
    "reverb_mix": "Reverb mix",
    "reverb_decay": "Reverb decay",
    "delay_mix": "Delay mix",
    "delay_feedback": "Delay feedback",
}
MODES = ("space", "reverb", "delay")
MODE_LABELS = {"space": "Space", "reverb": "Reverb", "delay": "Delay"}

# Which parameters each axis drives in each mode.
MODE_AXES = {
    "space": {"x": ("reverb_mix", "delay_mix"), "y": ("reverb_decay", "delay_feedback")},
    "reverb": {"x": ("reverb_mix",), "y": ("reverb_decay",)},
    "delay": {"x": ("delay_mix",), "y": ("delay_feedback",)},
}

ACTIONS = (
    "arm",
    "disarm",
    "toggle_arm",
    "mode_space",
    "mode_reverb",
    "mode_delay",
    "mode_next",
    "reset_baseline",
)
ACTION_LABELS = {
    "arm": "Arm",
    "disarm": "Disarm",
    "toggle_arm": "Toggle arm",
    "mode_space": "Mode: Space",
    "mode_reverb": "Mode: Reverb",
    "mode_delay": "Mode: Delay",
    "mode_next": "Next mode",
    "reset_baseline": "Reset to baseline",
}


@dataclass
class Area:
    x0: float = 0.42
    y0: float = 0.10
    x1: float = 0.96
    y1: float = 0.55

    def normalized(self) -> "Area":
        x0, x1 = sorted((self.x0, self.x1))
        y0, y1 = sorted((self.y0, self.y1))
        return Area(x0, y0, x1, y1)

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


@dataclass
class ControlConfig:
    hand: str = "Right"  # which physical hand controls: "Right" or "Left"
    area: Area = field(default_factory=Area)
    # Engagement
    dwell_s: float = 0.35  # open, still hand inside the area for this long engages
    still_speed: float = 0.6  # max palm speed (frame-heights/s) that counts as "still"
    dwell_glitch_s: float = 0.10  # tolerate brief classifier glitches during dwell
    open_min_digits: int = 4  # extended digits (of 5) needed to count as open
    min_hand_size: float = 0.06  # ignore hands smaller than this (audience, far away)
    # Release
    exit_margin: float = 0.06  # hand must drop this far *below* the area to release
    side_margin: float = 0.12  # tolerance left/right/top of area while engaged
    exit_confirm_s: float = 0.06
    exit_hold_s: float = 0.25  # hold back motion of a fast downward stroke this long
    exit_stroke_speed: float = 0.8  # frame-heights/s downward that may be an exit stroke
    clutch_enabled: bool = True  # closing the hand releases (to reposition)
    fist_max_digits: int = 1
    clutch_s: float = 0.25
    # Tracking robustness
    loss_grace_s: float = 0.25  # bridge short dropouts while engaged (values hold)
    resync_gap_s: float = 0.08  # after a gap this long, never apply the motion across it
    max_speed: float = 4.0  # faster apparent motion is treated as a different hand
    continuity_radius: float = 0.08  # accept a mislabeled hand this close to the track
    # Response
    deadzone: float = 0.012  # backlash dead zone (frame units) - kills jitter
    sensitivity: float = 1.0
    x_travel: float = 0.35  # horizontal travel (frame widths) for full 0..1 range
    y_travel: float = 0.30  # vertical travel (frame heights) for full 0..1 range
    max_value_rate: float = 4.0  # full ranges per second; caps any single-frame change
    smoothing_min_cutoff: float = 2.5  # One Euro filter, Hz (lower = smoother)
    smoothing_beta: float = 6.0  # One Euro speed coefficient (higher = less lag)


@dataclass
class ParamConfig:
    channel: int = 1  # 1..16
    cc: int = 20
    lo: int = 0  # CC sent at the bottom of the gesture range
    hi: int = 127  # CC sent at the top of the gesture range
    curve: float = 1.0  # exponent; >1 gives finer control at the low end
    baseline: float = 0.3  # normalized position used by "reset to baseline"


def default_params() -> dict[str, ParamConfig]:
    return {
        "reverb_mix": ParamConfig(cc=20, lo=0, hi=127, curve=1.0, baseline=0.25),
        "reverb_decay": ParamConfig(cc=21, lo=0, hi=127, curve=1.4, baseline=0.40),
        "delay_mix": ParamConfig(cc=22, lo=0, hi=115, curve=1.0, baseline=0.20),
        "delay_feedback": ParamConfig(cc=23, lo=0, hi=105, curve=1.2, baseline=0.30),
    }


@dataclass
class Binding:
    action: str = "toggle_arm"
    kind: str = "cc"  # "cc" | "note_on" | "program_change"
    channel: int = 0  # 0 = any channel, else 1..16
    number: int = 0  # CC number / note number / program number
    value: int = -1  # CC only: -1 = any value, else exact value

    def matches(self, kind: str, channel: int, number: int, value: int) -> bool:
        if kind != self.kind:
            return False
        if self.channel and channel != self.channel:
            return False
        if number != self.number:
            return False
        if kind == "cc" and self.value >= 0 and value != self.value:
            return False
        if kind == "note_on" and value == 0:
            return False  # note-on with velocity 0 is a note-off
        return True


STATUS_EVENTS = (
    "armed", "disarmed", "live", "released", "mode_space", "mode_reverb", "mode_delay",
)  # fmt: skip
STATUS_EVENT_LABELS = {
    "armed": "Armed",
    "disarmed": "Disarmed",
    "live": "LIVE (engaged)",
    "released": "Released",
    "mode_space": "Mode: Space",
    "mode_reverb": "Mode: Reverb",
    "mode_delay": "Mode: Delay",
}


@dataclass
class OutMessage:
    """A message HandFX sends to your controller when its state changes,
    e.g. to light an MC8 switch LED. Nothing is assumed: all start disabled."""

    event: str = "armed"
    enabled: bool = False
    kind: str = "cc"  # "cc" | "note_on" | "program_change"
    channel: int = 16
    number: int = 0
    value: int = 127


def default_status_messages() -> list[OutMessage]:
    return [OutMessage(event=e) for e in STATUS_EVENTS]


@dataclass
class MidiConfig:
    # A virtual source and destination with the same name look like one
    # hardware device to hosts, so host "feedback/sync to the same device"
    # options reach our input without extra routing.
    out_name: str = "HandFX"
    in_name: str = "HandFX"  # virtual input: host feedback and/or commands
    control_input: str = ""  # hardware input port (e.g. MC8 Pro), "" = none
    max_rate_hz: float = 50.0  # per-CC rate limit
    feedback_enabled: bool = True  # incoming CCs on output assignments update values
    send_on_arm: bool = False  # push all four values when arming
    bindings: list[Binding] = field(default_factory=list)
    status_output: str = ""  # hardware output for state feedback (e.g. MC8 Pro), "" = none
    status_messages: list[OutMessage] = field(default_factory=default_status_messages)


@dataclass
class PhoneConfig:
    enabled: bool = True  # serve the phone app + link on the local network
    port: int = 8765  # HTTPS app + secure WebSocket; port + 1 serves the CA over HTTP
    token: str = ""  # pairing key carried in the QR code; generated on first run


@dataclass
class CameraConfig:
    source: str = "webcam"  # "webcam" (Mac camera) | "phone" (landmarks over Wi-Fi)
    index: int = 0
    width: int = 1280
    height: int = 720
    num_hands: int = 2
    swap_handedness: bool = False
    min_detection_conf: float = 0.6
    min_tracking_conf: float = 0.5


@dataclass
class AppConfig:
    camera: CameraConfig = field(default_factory=CameraConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    params: dict[str, ParamConfig] = field(default_factory=default_params)
    midi: MidiConfig = field(default_factory=MidiConfig)
    phone: PhoneConfig = field(default_factory=PhoneConfig)
    mode: str = "space"
    values: dict[str, float] = field(default_factory=dict)  # last held positions

    def copy(self) -> "AppConfig":
        return copy.deepcopy(self)

    def baseline(self) -> dict[str, float]:
        return {p: self.params[p].baseline for p in PARAMS}


# ---------------------------------------------------------------- serialization


def to_dict(cfg: AppConfig) -> dict[str, Any]:
    return dataclasses.asdict(cfg)


def _coerce(default: Any, value: Any) -> Any:
    """Coerce a JSON value to the type of `default`; fall back to default."""
    try:
        if isinstance(default, bool):
            return bool(value)
        if isinstance(default, int):
            return int(value)
        if isinstance(default, float):
            return float(value)
        if isinstance(default, str):
            return str(value)
    except (TypeError, ValueError):
        return default
    return value


def _fill(obj: Any, data: Any) -> Any:
    if not isinstance(data, dict):
        return obj
    for f in dataclasses.fields(obj):
        if f.name not in data:
            continue
        cur = getattr(obj, f.name)
        val = data[f.name]
        if dataclasses.is_dataclass(cur):
            setattr(obj, f.name, _fill(cur, val))
        elif f.name == "params" and isinstance(val, dict):
            for p in PARAMS:
                if p in val:
                    cur[p] = _fill(cur[p], val[p])
        elif f.name == "bindings" and isinstance(val, list):
            out = []
            for b in val:
                nb = _fill(Binding(), b)
                if nb.action in ACTIONS and nb.kind in ("cc", "note_on", "program_change"):
                    out.append(nb)
            setattr(obj, f.name, out)
        elif f.name == "status_messages" and isinstance(val, list):
            by_event = {m.event: m for m in default_status_messages()}
            for m in val:
                nm = _fill(OutMessage(), m)
                if nm.event in by_event and nm.kind in ("cc", "note_on", "program_change"):
                    nm.channel = min(16, max(1, nm.channel))
                    nm.number = min(127, max(0, nm.number))
                    nm.value = min(127, max(0, nm.value))
                    by_event[nm.event] = nm
            setattr(obj, f.name, [by_event[e] for e in STATUS_EVENTS])
        elif f.name == "values" and isinstance(val, dict):
            setattr(obj, f.name, {p: min(1.0, max(0.0, float(val[p]))) for p in PARAMS if p in val})
        else:
            setattr(obj, f.name, _coerce(cur, val))
    return obj


def from_dict(data: dict[str, Any]) -> AppConfig:
    cfg = _fill(AppConfig(), data)
    validate(cfg)
    return cfg


def validate(cfg: AppConfig) -> AppConfig:
    """Clamp values into sane ranges in place."""
    c = cfg.control
    c.hand = c.hand if c.hand in ("Left", "Right") else "Right"
    c.area = c.area.normalized()
    for name in ("x0", "y0", "x1", "y1"):
        setattr(c.area, name, min(1.0, max(0.0, getattr(c.area, name))))
    c.open_min_digits = min(5, max(1, c.open_min_digits))
    c.fist_max_digits = min(c.open_min_digits - 1, max(0, c.fist_max_digits))
    c.sensitivity = max(0.05, c.sensitivity)
    c.x_travel = max(0.02, c.x_travel)
    c.y_travel = max(0.02, c.y_travel)
    c.deadzone = max(0.0, c.deadzone)
    for p in PARAMS:
        pc = cfg.params[p]
        pc.channel = min(16, max(1, pc.channel))
        pc.cc = min(127, max(0, pc.cc))
        pc.lo = min(127, max(0, pc.lo))
        pc.hi = min(127, max(0, pc.hi))
        pc.curve = min(5.0, max(0.2, pc.curve))
        pc.baseline = min(1.0, max(0.0, pc.baseline))
    cfg.midi.max_rate_hz = min(500.0, max(1.0, cfg.midi.max_rate_hz))
    cfg.camera.num_hands = min(4, max(1, cfg.camera.num_hands))
    if cfg.camera.source not in ("webcam", "phone"):
        cfg.camera.source = "webcam"
    cfg.phone.port = min(65000, max(1024, cfg.phone.port))
    if cfg.mode not in MODES:
        cfg.mode = "space"
    return cfg


def settings_path() -> Path:
    env = os.environ.get("HANDFX_SETTINGS")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "HandFX" / "settings.json"
    return Path.home() / ".config" / "handfx" / "settings.json"


def load(path: Path | str | None = None) -> AppConfig:
    path = Path(path) if path else settings_path()
    try:
        with open(path, encoding="utf-8") as fh:
            return from_dict(json.load(fh))
    except FileNotFoundError:
        return AppConfig()
    except (OSError, ValueError) as exc:
        print(f"[handfx] could not read settings ({exc}); using defaults", file=sys.stderr)
        return AppConfig()


def save(cfg: AppConfig, path: Path | str | None = None) -> None:
    path = Path(path) if path else settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # atomic write so a crash mid-gig never corrupts the file
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(to_dict(cfg), fh, indent=2)
    os.replace(tmp, path)
