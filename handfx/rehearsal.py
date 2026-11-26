"""Rehearsal recorder and replay analysis.

Record a run-through as hand landmarks only (no video, ~1 MB/min gzipped),
then replay it through the gesture state machine with any settings to see
exactly where control would engage, where it nearly did, and where it released.

    python -m handfx.rehearsal list
    python -m handfx.rehearsal replay <file> [--settings PATH] [--as-recorded]

Tip: record yourself just *playing* a song with HandFX disarmed. Replayed as
"armed the whole time", a good setup shows zero engagements.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import gzip
import json
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from handfx import config as config_mod
from handfx.config import PARAMS, ControlConfig
from handfx.controller import Controller, State
from handfx.tracker import RawHand, observe

VERSION = 1
MAX_SECONDS = 2 * 3600


def recordings_dir() -> Path:
    return config_mod.settings_path().parent / "recordings"


def _r(v: float) -> float:
    return round(v, 4)


# ---------------------------------------------------------------- recording


class Recorder:
    def __init__(self, path: Path, cfg: config_mod.AppConfig, t0: float):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.t0 = t0
        self.frames = 0
        self.duration = 0.0
        self._aspect: float | None = None
        self._fh = gzip.open(path, "wt", encoding="utf-8", compresslevel=6)
        self._write(
            {
                "type": "header",
                "v": VERSION,
                "created": dt.datetime.now().isoformat(timespec="seconds"),
                "mode": cfg.mode,
                "swap_handedness": cfg.camera.swap_handedness,
                "control": dataclasses.asdict(cfg.control),
            }
        )
        self._last_flush = t0

    def _write(self, obj: dict) -> None:
        self._fh.write(json.dumps(obj, separators=(",", ":")) + "\n")

    @property
    def full(self) -> bool:
        return self.duration >= MAX_SECONDS

    def frame(self, t: float, raw: list[RawHand] | None, aspect: float) -> None:
        rel = t - self.t0
        rec: dict = {"t": _r(rel)}
        if aspect != self._aspect:
            rec["a"] = _r(aspect)
            self._aspect = aspect
        if raw:
            rec["h"] = [
                [lbl, _r(sc), [[_r(x), _r(y)] for x, y, _ in pts], [[_r(a), _r(b), _r(c)] for a, b, c in world]]
                for lbl, sc, pts, world in raw
            ]
        self._write(rec)
        self.frames += 1
        self.duration = rel
        if t - self._last_flush > 2.0:  # bounded loss if the app is killed
            self._fh.flush()
            self._last_flush = t

    def event(self, t: float, text: str) -> None:
        self._write({"t": _r(t - self.t0), "e": text})

    def close(self) -> None:
        self._fh.close()


def new_recording_path() -> Path:
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    return recordings_dir() / f"rehearsal_{stamp}.jsonl.gz"


def list_recordings() -> list[Path]:
    d = recordings_dir()
    return sorted(d.glob("*.jsonl.gz"), reverse=True) if d.exists() else []


@dataclass
class Recording:
    header: dict
    frames: list[tuple[float, list[RawHand], float]]  # t, raw hands, aspect
    events: list[tuple[float, str]]
    truncated: bool = False

    @property
    def duration(self) -> float:
        return self.frames[-1][0] if self.frames else 0.0


def load(path: Path) -> Recording:
    header: dict = {}
    frames, events = [], []
    aspect = 16 / 9
    truncated = False
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    truncated = True
                    break
                if obj.get("type") == "header":
                    header = obj
                elif "e" in obj:
                    events.append((float(obj["t"]), str(obj["e"])))
                else:
                    aspect = float(obj.get("a", aspect))
                    raw = [
                        (h[0], float(h[1]), [(p[0], p[1], 0.0) for p in h[2]], [tuple(p) for p in h[3]])
                        for h in obj.get("h", [])
                    ]
                    frames.append((float(obj["t"]), raw, aspect))
    except (EOFError, zlib.error, OSError):
        truncated = True  # app was killed mid-recording: keep what we have
    if header.get("v", VERSION) > VERSION:
        raise ValueError("recording was made by a newer HandFX")
    return Recording(header, frames, events, truncated)


# ---------------------------------------------------------------- replay


@dataclass
class Engagement:
    start: float
    end: float
    reason: str
    movement: float  # total value travel across all four params (0..)
    performer_armed: bool  # was the performer armed at this moment in the recording?

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def suspicious(self) -> bool:
        """Short and nearly motionless, or happened while the performer had
        HandFX disarmed during the rehearsal (i.e. while just playing)."""
        return (not self.performer_armed) or (self.duration < 1.5 and self.movement < 0.08)


@dataclass
class ReplayReport:
    duration: float
    frames: int
    armed_mode: str
    engagements: list[Engagement] = field(default_factory=list)
    near_misses: list[tuple[float, float]] = field(default_factory=list)  # (time, dwell progress)
    timeline: list[tuple[float, float, str]] = field(default_factory=list)  # (t0, t1, state)
    tracked_fraction: float = 0.0
    longest_gap_engaged: float = 0.0
    truncated: bool = False

    @property
    def suspicious(self) -> list[Engagement]:
        return [e for e in self.engagements if e.suspicious]

    def summary(self) -> str:
        mm = lambda t: f"{int(t // 60)}:{t % 60:04.1f}"  # noqa: E731
        lines = [
            f"Replayed {mm(self.duration)} ({self.frames} frames), "
            + ("armed the whole time" if self.armed_mode == "always" else "arming as recorded"),
            f"Picking hand tracked in {self.tracked_fraction * 100:.0f}% of frames",
            f"Engagements: {len(self.engagements)}   suspicious: {len(self.suspicious)}   "
            f"near misses: {len(self.near_misses)}",
        ]
        if self.truncated:
            lines.append("Note: the recording ends abruptly (app closed while recording).")
        if self.longest_gap_engaged > 0.1:
            lines.append(f"Longest tracking gap while LIVE: {self.longest_gap_engaged:.2f} s")
        for e in self.engagements:
            flag = "  ⚠ SUSPICIOUS" if e.suspicious else ""
            why = "" if e.performer_armed else " (you were disarmed / just playing)"
            lines.append(
                f"  LIVE {mm(e.start)}–{mm(e.end)}  {e.duration:4.1f}s  moved {e.movement:.2f}  "
                f"→ {e.reason}{why}{flag}"
            )
        for t, prog in self.near_misses:
            lines.append(f"  near miss at {mm(t)}: dwell reached {prog * 100:.0f}%")
        if not self.engagements and self.armed_mode == "always":
            lines.append("No engagements: these settings stayed quiet for this whole recording.")
        elif self.suspicious:
            lines.append(
                "Suggestions: raise the zone's bottom edge, increase dwell, lower the stillness "
                "limit, or require 5 open digits (Tracking tab), then replay again."
            )
        return "\n".join(lines)


def replay(
    rec: Recording,
    control: ControlConfig,
    swap_handedness: bool | None = None,
    armed: str = "always",
) -> ReplayReport:
    """Run a recording through a fresh controller. `armed` is "always" (stress
    test: what would have engaged) or "as_recorded"."""
    swap = rec.header.get("swap_handedness", False) if swap_handedness is None else swap_handedness
    ctl = Controller(control, {p: 0.5 for p in PARAMS}, rec.header.get("mode", "space"))
    if armed == "always":
        ctl.arm()
    rep = ReplayReport(rec.duration, len(rec.frames), armed, truncated=rec.truncated)
    events = sorted(rec.events)
    ei = 0
    performer_armed = False
    cur: dict | None = None
    seg_state, seg_t0 = ctl.state.value, 0.0
    dwell_max, dwell_t = 0.0, 0.0
    tracked = 0
    last_seen: float | None = None
    prev_vals = dict(ctl.values)

    for t, raw, aspect in rec.frames:
        while ei < len(events) and events[ei][0] <= t:
            text = events[ei][1]
            if text == "armed":
                performer_armed = True
                if armed == "as_recorded":
                    ctl.arm()
            elif text == "disarmed":
                performer_armed = False
                if armed == "as_recorded":
                    ctl.disarm()
            elif text.startswith("mode "):
                ctl.set_mode(text[5:])
            ei += 1
        ctl.aspect = aspect
        hands, _ = observe(raw, aspect, mirror=False, swap_handedness=swap)
        st = ctl.update(t, hands)
        if st.selected is not None:
            tracked += 1
            if cur is not None and last_seen is not None:
                rep.longest_gap_engaged = max(rep.longest_gap_engaged, t - last_seen - 1 / 30)
            last_seen = t

        if st.state == State.ENGAGED and cur is None:
            cur = {"start": t, "move": 0.0, "armed": performer_armed or armed == "as_recorded"}
            last_seen = t
        if cur is not None:
            cur["move"] += sum(abs(st.values[p] - prev_vals[p]) for p in PARAMS)
        prev_vals = dict(st.values)
        if cur is not None and st.state != State.ENGAGED:
            reason = next((e[len("released: "):] for e in st.events if e.startswith("released: ")), "released")
            rep.engagements.append(Engagement(cur["start"], t, reason, cur["move"], cur["armed"]))
            cur = None

        if st.state == State.DWELL:
            if st.dwell > dwell_max:
                dwell_max, dwell_t = st.dwell, t
        elif dwell_max:
            if st.state != State.ENGAGED and dwell_max >= 0.5:
                rep.near_misses.append((dwell_t, dwell_max))
            dwell_max = 0.0

        if st.state.value != seg_state:
            rep.timeline.append((seg_t0, t, seg_state))
            seg_state, seg_t0 = st.state.value, t

    end = rec.duration
    if cur is not None:
        rep.engagements.append(Engagement(cur["start"], end, "recording ended", cur["move"], cur["armed"]))
    rep.timeline.append((seg_t0, end, seg_state))
    rep.tracked_fraction = tracked / max(1, len(rec.frames))
    return rep


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m handfx.rehearsal", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    rp = sub.add_parser("replay")
    rp.add_argument("file", type=Path)
    rp.add_argument("--settings", type=Path)
    rp.add_argument("--as-recorded", action="store_true", help="arm/disarm as you did while recording")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        for p in list_recordings():
            print(p)
        return 0
    cfg = config_mod.load(args.settings)
    rec = load(args.file)
    rep = replay(rec, cfg.control, cfg.camera.swap_handedness, "as_recorded" if args.as_recorded else "always")
    print(rep.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
