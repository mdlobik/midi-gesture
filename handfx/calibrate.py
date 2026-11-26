"""Guided calibration: learn where you play, then where you raise your hand.

Step 1 (8 s): play normally. We record where your hands go while playing.
Step 2: raise your picking hand, open, above the guitar and hold it still.

From that we suggest:
* the activation zone: its release line sits just above the highest point your
  picking hand reaches while playing, it contains your raised hand with room to
  move down, and it keeps clear of your fretting hand;
* whether the camera labels your hands the wrong way round (swap);
* whether "open" should require all 5 digits (if your playing hand often
  looks 4-digits-open);
* a minimum hand size (ignores people behind you) and a stillness limit that
  fits how steady your raised hand naturally is.

Pure logic, fed with controller observations; unit-tested.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from handfx.config import AppConfig, Area
from handfx.controller import HandObs

PLAY_S = 8.0
RAISE_HOLD_S = 2.0
RAISE_TIMEOUT_S = 25.0
SAFETY = 0.05  # gap between the release line and your highest playing point


def _pct(vals: list[float], q: float) -> float:
    s = sorted(vals)
    if not s:
        return math.nan
    k = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[k]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


@dataclass
class CalibrationResult:
    area: Area
    swap_handedness: bool
    open_min_digits: int
    min_hand_size: float
    still_speed: float
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def describe(self) -> str:
        a = self.area
        lines = [
            f"Zone: x {a.x0:.2f}–{a.x1:.2f}, y {a.y0:.2f}–{a.y1:.2f}",
            f"Swap Left/Right labels: {'yes' if self.swap_handedness else 'no'}",
            f"Open hand = at least {self.open_min_digits} extended digits",
            f"Min hand size {self.min_hand_size:.2f} · stillness limit {self.still_speed:.2f}",
        ]
        lines += [f"• {n}" for n in self.notes]
        lines += [f"⚠ {w}" for w in self.warnings]
        return "\n".join(lines)


class Calibrator:
    def __init__(self, cfg: AppConfig, t0: float):
        self.cfg = cfg
        self.t0 = t0
        self.phase = "play"  # play -> raise -> done | failed
        self.progress = 0.0
        self.error: str | None = None
        self.result: CalibrationResult | None = None
        self._play: list[list[HandObs]] = []
        self._raise: list[tuple[float, HandObs]] = []
        self._raise_t0: float | None = None
        self._cand: HandObs | None = None
        self._cand_since: float | None = None
        self._cand_samples: list[tuple[float, HandObs]] = []

    @property
    def active(self) -> bool:
        return self.phase in ("play", "raise")

    @property
    def message(self) -> str:
        if self.phase == "play":
            left = max(0.0, PLAY_S * (1 - self.progress))
            return f"Calibration 1/2 · play normally (strum, pick, fret) · {left:.0f} s"
        if self.phase == "raise":
            return "Calibration 2/2 · raise your picking hand OPEN above the guitar and hold still"
        if self.phase == "done":
            return "Calibration finished · review and apply the suggestion"
        return f"Calibration failed · {self.error}"

    def status(self) -> dict:
        return {"phase": self.phase, "progress": round(self.progress, 3), "message": self.message}

    # ---------------------------------------------------------------- feeding

    def feed(self, t: float, hands: list[HandObs]) -> None:
        if self.phase == "play":
            self._play.append(list(hands))
            self.progress = min(1.0, (t - self.t0) / PLAY_S)
            if self.progress >= 1.0:
                if sum(1 for f in self._play if f) < 0.2 * len(self._play):
                    self._fail("hands were hardly visible while playing; check the camera angle and light")
                    return
                self.phase = "raise"
                self.progress = 0.0
                self._raise_t0 = t
        elif self.phase == "raise":
            self._feed_raise(t, hands)

    def _play_top_any(self) -> float:
        ys = [h.pos[1] for f in self._play for h in f]
        return _pct(ys, 0.5)

    def _feed_raise(self, t: float, hands: list[HandObs]) -> None:
        assert self._raise_t0 is not None
        if t - self._raise_t0 > RAISE_TIMEOUT_S:
            self._fail("didn't see an open hand held above the guitar")
            return
        limit_y = self._play_top_any() - 0.08
        opens = [h for h in hands if h.digits >= 4 and h.pos[1] < limit_y]
        cand = None
        if self._cand is not None:
            near = [h for h in opens if math.dist(h.pos, self._cand.pos) < 0.06]
            cand = min(near, key=lambda h: math.dist(h.pos, self._cand.pos)) if near else None
        if cand is None:
            self._cand_samples = []
            self._cand_since = t
            cand = min(opens, key=lambda h: h.pos[1]) if opens else None
        self._cand = cand
        if cand is None:
            self.progress = 0.0
            return
        self._cand_samples.append((t, cand))
        self.progress = min(1.0, (t - (self._cand_since or t)) / RAISE_HOLD_S)
        if self.progress >= 1.0:
            self._raise = list(self._cand_samples)
            self._analyse()

    def _fail(self, why: str) -> None:
        self.phase = "failed"
        self.error = why

    # ---------------------------------------------------------------- analysis

    def _analyse(self) -> None:
        c = self.cfg.control
        notes: list[str] = []
        warnings: list[str] = []
        raised = [h for _, h in self._raise]
        labels = [h.label for h in raised]
        raised_label = max(set(labels), key=labels.count)
        rx = _pct([h.pos[0] for h in raised], 0.5)
        ry = _pct([h.pos[1] for h in raised], 0.5)

        swap = self.cfg.camera.swap_handedness
        if raised_label in ("Left", "Right") and raised_label != c.hand:
            swap = not swap
            notes.append(
                f"The camera called your raised hand '{raised_label}'. Labels will be swapped so it "
                f"counts as your {c.hand.lower()} hand. (If you actually raised your other hand, "
                "change 'Controlling hand' instead.)"
            )
        else:
            notes.append(f"Hand labels look right: your raised hand reads as '{raised_label}'.")

        # the picking hand while playing = the hand with the raised hand's label
        pick = [h for f in self._play for h in f if h.label == raised_label]
        fret = [h for f in self._play for h in f if h.label != raised_label and h.label in ("Left", "Right")]
        seen = sum(1 for f in self._play if any(h.label == raised_label for h in f)) / max(1, len(self._play))
        if seen < 0.5:
            warnings.append(
                f"Your picking hand was only visible in {seen * 100:.0f}% of the playing frames. "
                "That's safe, but check the camera covers your picking hand."
            )

        # zone: release line just above where the picking hand reaches while playing
        if pick:
            play_top = _pct([h.pos[1] for h in pick], 0.03)
        else:
            play_top = min(0.95, ry + 0.35)
        y1 = play_top - c.exit_margin - SAFETY
        y1 = min(y1, 0.95 - c.exit_margin)
        if y1 < ry + 0.06:
            warnings.append(
                "Your raised hand is close to where you play. Raise it higher during calibration, "
                "or the release line may end up very close to your playing position."
            )
            y1 = ry + 0.06
        y0 = _clamp(ry - 0.32, 0.02, ry - 0.05)
        notes.append(
            f"Release line at y={y1 + c.exit_margin:.2f}, just above the highest point "
            f"your picking hand reached while playing (y={play_top:.2f})."
        )

        x0, x1 = _clamp(rx - 0.26, 0.02, 0.98), _clamp(rx + 0.26, 0.02, 0.98)
        fret_in_band = [h for h in fret if y0 - 0.05 < h.pos[1] < y1 + c.exit_margin]
        if fret_in_band:
            fx = [h.pos[0] for h in fret_in_band]
            if _pct(fx, 0.5) < rx:
                edge = _pct(fx, 0.97) + 0.05
                if edge > x0:
                    x0 = min(edge, rx - 0.08)
                    notes.append("Zone's left edge moved to keep clear of your fretting hand.")
            else:
                edge = _pct(fx, 0.03) - 0.05
                if edge < x1:
                    x1 = max(edge, rx + 0.08)
                    notes.append("Zone's right edge moved to keep clear of your fretting hand.")
            inside = sum(1 for h in fret_in_band if x0 <= h.pos[0] <= x1 and y0 <= h.pos[1] <= y1)
            if inside > 0.02 * max(1, len(fret)):
                warnings.append(
                    "Your fretting hand sometimes enters the suggested zone. It's ignored as the "
                    "wrong hand, but consider moving the camera so the hands are further apart."
                )

        # open-hand threshold
        open_min = c.open_min_digits
        if pick:
            f4 = sum(1 for h in pick if h.digits >= 4) / len(pick)
            f5 = sum(1 for h in pick if h.digits >= 5) / len(pick)
            raised5 = sum(1 for h in raised if h.digits >= 5) / len(raised)
            if f4 > 0.02 and f5 < 0.005 and raised5 >= 0.8:
                open_min = 5
                notes.append(
                    f"Your playing hand looked 4-digits-open in {f4 * 100:.0f}% of frames, so "
                    "'open' now requires all 5 digits."
                )
            elif f4 > 0.02:
                warnings.append(
                    f"Your playing hand looked open in {f4 * 100:.0f}% of frames. The zone and "
                    "dwell still protect you; record a rehearsal and replay it to be sure."
                )

        sizes = [h.size for h in pick] or [h.size for h in raised]
        min_size = _clamp(_pct(sizes, 0.5) * 0.45, 0.03, 0.15)

        # stillness: how steady the raised hand naturally is
        speeds = []
        for (t0, a), (t1, b) in zip(self._raise, self._raise[1:]):
            if t1 > t0:
                speeds.append(math.hypot((b.pos[0] - a.pos[0]) * 16 / 9, b.pos[1] - a.pos[1]) / (t1 - t0))
        still = _clamp(max(c.still_speed, _pct(speeds, 0.9) * 2.0) if speeds else c.still_speed, 0.3, 1.2)
        if still > c.still_speed + 0.05:
            notes.append(f"Stillness limit relaxed to {still:.2f} to match how steady your raised hand is.")

        area = Area(x0, y0, x1, y1).normalized()
        self.result = CalibrationResult(area, swap, open_min, round(min_size, 3), round(still, 2), notes, warnings)
        self.phase = "done"
        self.progress = 1.0


def apply_result(cfg: AppConfig, r: CalibrationResult) -> AppConfig:
    cfg.control.area = r.area
    cfg.camera.swap_handedness = r.swap_handedness
    cfg.control.open_min_digits = r.open_min_digits
    cfg.control.min_hand_size = r.min_hand_size
    cfg.control.still_speed = r.still_speed
    return cfg
