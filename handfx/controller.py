"""Gesture control state machine. Pure Python, no camera/MIDI dependencies.

States
------
DISARMED  gestures can never change values.
IDLE      armed; waiting for the selected hand to be open + still in the area.
DWELL     the open hand is holding still in the area; engages after dwell_s.
ENGAGED   hand motion adjusts values relatively. ("holding" = brief dropout.)

Design rules (each one is covered by tests/test_controller.py):
* Values only ever change by *incremental* motion while ENGAGED, so engaging,
  re-engaging, reacquiring the hand or switching modes can never jump a value.
* A backlash dead zone around the (filtered) hand position eats jitter.
* Releasing: drop the hand below the area by `exit_margin` (hysteresis band
  between the area's bottom edge and the exit line freezes values), leave the
  area sideways/top by `side_margin`, close the hand (clutch), disarm, or lose
  tracking for longer than `loss_grace_s`. Values always hold on release.
* Motion during a fast downward stroke is held back (up to `exit_hold_s`). If
  the stroke ends in an exit it is discarded, so dropping the hand back to
  the strings never drags decay/feedback down; otherwise it is applied.
* Every change is rate-limited (`max_value_rate`), so even a misdetection
  that slips through cannot produce a step.
* After a release by exit/clutch/arming, the hand must first stop being
  "ready" (leave the area or close) before a new dwell can start (latch).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

from handfx.config import MODE_AXES, MODES, PARAMS, ControlConfig
from handfx.filters import OneEuro2D
from handfx.mapping import clamp01


class State(str, Enum):
    DISARMED = "disarmed"
    IDLE = "idle"
    DWELL = "dwell"
    ENGAGED = "engaged"


@dataclass
class HandObs:
    """One detected hand, already reduced to the features the controller needs."""

    label: str  # "Left" | "Right" (the person's actual hand)
    pos: tuple[float, float]  # palm center, normalized mirrored-frame coords
    size: float  # frame heights
    digits: int  # extended digits 0..5
    score: float = 1.0
    idx: int = 0  # index in the tracker result (for drawing)


@dataclass
class Status:
    state: State
    mode: str
    values: dict[str, float]
    dwell: float = 0.0  # 0..1 progress
    holding: bool = False  # engaged but hand momentarily not visible
    latched: bool = False  # must leave/close before a new dwell can start
    selected: int | None = None  # tracker index of the controlling hand
    pos: tuple[float, float] | None = None  # filtered palm position
    anchor: tuple[float, float] | None = None
    is_open: bool = False
    in_area: bool = False
    in_band: bool = False  # in the hysteresis band below the area (frozen)
    events: list[str] = field(default_factory=list)

    @property
    def live(self) -> bool:
        return self.state == State.ENGAGED


def _deadzone_follow(ref: float, pos: float, dz: float) -> float:
    if pos - ref > dz:
        return pos - dz
    if ref - pos > dz:
        return pos + dz
    return ref


class Controller:
    def __init__(
        self,
        cfg: ControlConfig,
        values: dict[str, float] | None = None,
        mode: str = "space",
        aspect: float = 16 / 9,
    ):
        self.cfg = cfg
        self.aspect = aspect
        self.mode = mode if mode in MODES else "space"
        self.values = {p: clamp01((values or {}).get(p, 0.0)) for p in PARAMS}
        self.state = State.DISARMED
        self.latch = True
        self._filter = OneEuro2D(cfg.smoothing_min_cutoff, cfg.smoothing_beta)
        self._events: list[str] = []
        # track of the selected hand
        self._raw: tuple[float, float] | None = None
        self._pos: tuple[float, float] | None = None
        self._t: float | None = None
        self._speed = 0.0
        self._vy = 0.0
        self._resync = True
        self._frame_dt = 1 / 30  # typical interval between sightings (adapts to slow tracking)
        # dwell
        self._dwell_start = 0.0
        self._last_ready = 0.0
        # engaged
        self._anchor: tuple[float, float] | None = None
        self._ref: tuple[float, float] | None = None
        self._exit_since: float | None = None
        self._fist_since: float | None = None
        self._acc = [0.0, 0.0]  # pending value change per axis (x, y)
        self._stroke_since: float | None = None
        self._holding = False
        self._last_drain: float | None = None

    # ------------------------------------------------------------ commands

    def configure(self, cfg: ControlConfig) -> None:
        self.cfg = cfg
        self._filter.configure(cfg.smoothing_min_cutoff, cfg.smoothing_beta)

    def arm(self) -> None:
        if self.state == State.DISARMED:
            self.state = State.IDLE
            self.latch = True  # an already-open hand must re-present itself
            self._event("armed")

    def disarm(self) -> None:
        if self.state == State.ENGAGED:
            self._release("disarmed", latch=True)
        if self.state != State.DISARMED:
            self.state = State.DISARMED
            self._event("disarmed")

    @property
    def armed(self) -> bool:
        return self.state != State.DISARMED

    def set_mode(self, mode: str) -> None:
        if mode not in MODES or mode == self.mode:
            return
        self.mode = mode
        if self.state == State.ENGAGED and self._pos is not None:
            # Values are incremental, so nothing jumps; re-anchor so the
            # on-screen neutral point matches the new mode's starting point.
            self._anchor = self._pos
        self._event(f"mode {mode}")

    def next_mode(self) -> None:
        self.set_mode(MODES[(MODES.index(self.mode) + 1) % len(MODES)])

    def reset_values(self, baseline: dict[str, float]) -> None:
        """Explicit, deliberate jump to the baseline (the only intended jump)."""
        for p in PARAMS:
            self.values[p] = clamp01(baseline.get(p, self.values[p]))
        if self.state == State.ENGAGED and self._pos is not None:
            self._anchor = self._pos
        self._acc = [0.0, 0.0]
        self._event("reset to baseline")

    def set_external(self, param: str, u: float) -> bool:
        """A value changed outside this app (host feedback). Ignored while
        engaged: the hand owns the value then, and echoes would fight it."""
        if self.state == State.ENGAGED:
            return False
        self.values[param] = clamp01(u)
        return True

    # ------------------------------------------------------------ main update

    def update(self, t: float, hands: list[HandObs]) -> Status:
        cfg = self.cfg
        area = cfg.area
        h = self._select(t, hands)

        if h is not None:
            gap = (t - self._t) if self._t is not None else math.inf
            # a "gap" is relative to the tracking rate: at 7 fps every frame is
            # 140 ms apart, which must not count as losing the hand
            if gap > max(cfg.resync_gap_s, 2.5 * self._frame_dt):
                self._filter.reset()
                self._resync = True
            if gap < 0.5:
                self._frame_dt = 0.9 * self._frame_dt + 0.1 * gap
            prev = self._pos
            pos = self._filter(t, h.pos)
            if prev is not None and not self._resync and gap > 0:
                vx = (pos[0] - prev[0]) / gap
                self._vy = (pos[1] - prev[1]) / gap
                self._speed = math.hypot(vx * self.aspect, self._vy)
            else:
                self._speed, self._vy = 0.0, 0.0
            self._raw, self._pos, self._t = h.pos, pos, t
        elif self._t is not None and t - self._t > cfg.loss_grace_s:
            self._raw = self._pos = self._t = None
            self._speed = 0.0

        pos = self._pos if h is not None else None
        is_open = h is not None and h.digits >= cfg.open_min_digits
        in_area = pos is not None and area.contains(*pos)
        still = self._speed <= cfg.still_speed and not self._resync
        ready = is_open and in_area and still
        in_band = pos is not None and pos[1] > area.y1

        if self.state in (State.IDLE, State.DWELL):
            self._update_waiting(t, h, pos, is_open, in_area, ready)
        elif self.state == State.ENGAGED:
            self._update_engaged(t, h, pos)

        if h is not None:
            self._resync = False

        return Status(
            state=self.state,
            mode=self.mode,
            values=dict(self.values),
            dwell=self._dwell_progress(t),
            holding=self.state == State.ENGAGED and self._holding,
            latched=self.latch and self.state in (State.IDLE, State.DWELL),
            selected=h.idx if h is not None else None,
            pos=pos,
            anchor=self._anchor if self.state == State.ENGAGED else None,
            is_open=is_open,
            in_area=in_area,
            in_band=bool(in_band) and self.state == State.ENGAGED,
            events=self._take_events(),
        )

    # ------------------------------------------------------------ internals

    def _track_dist(self, x: HandObs) -> float:
        ref = self._raw if self._raw is not None else x.pos
        return math.hypot((x.pos[0] - ref[0]) * self.aspect, x.pos[1] - ref[1])

    def _select(self, t: float, hands: list[HandObs]) -> HandObs | None:
        cfg = self.cfg
        big = [x for x in hands if x.size >= cfg.min_hand_size]
        want = [x for x in big if x.label == cfg.hand]
        track_valid = (
            self._raw is not None and self._t is not None and t - self._t <= cfg.loss_grace_s
        )

        if track_valid and self.state in (State.ENGAGED, State.DWELL):
            # Continue the existing track; never hop to a different hand.
            dt = max(t - self._t, 1 / 120)
            limit = max(cfg.continuity_radius, cfg.max_speed * dt)
            for pool, lim in ((want, limit), (big, cfg.continuity_radius)):
                if pool:
                    best = min(pool, key=self._track_dist)
                    if self._track_dist(best) <= lim:
                        return best
            return None

        # Not engaged: prefer the selected hand inside the area.
        if not want:
            return None
        area = cfg.area
        cx, cy = (area.x0 + area.x1) / 2, (area.y0 + area.y1) / 2
        inside = [x for x in want if area.contains(*x.pos)]
        best = min(inside or want, key=lambda x: math.hypot(x.pos[0] - cx, x.pos[1] - cy))
        if track_valid and self._track_dist(best) > max(
            cfg.continuity_radius, cfg.max_speed * max(t - self._t, 1 / 120)
        ):
            self._t = None  # different hand than before: start a fresh track
        return best

    def _update_waiting(self, t, h, pos, is_open, in_area, ready) -> None:
        if self.latch:
            if h is None or not in_area or not is_open:
                self.latch = False
            self.state = State.IDLE
            return
        if ready:
            if self.state == State.IDLE:
                self.state = State.DWELL
                self._dwell_start = t
            self._last_ready = t
            if t - self._dwell_start >= self.cfg.dwell_s:
                self._engage(pos)
        elif self.state == State.DWELL and t - self._last_ready > self.cfg.dwell_glitch_s:
            self.state = State.IDLE

    def _dwell_progress(self, t: float) -> float:
        if self.state == State.DWELL and self.cfg.dwell_s > 0:
            return min(1.0, (t - self._dwell_start) / self.cfg.dwell_s)
        return 1.0 if self.state == State.ENGAGED else 0.0

    def _engage(self, pos: tuple[float, float]) -> None:
        self.state = State.ENGAGED
        self._anchor = pos
        self._ref = pos
        self._exit_since = self._fist_since = self._stroke_since = None
        self._acc = [0.0, 0.0]
        self._last_drain = None
        self._holding = False
        self._event("engaged")

    def _update_engaged(self, t, h, pos) -> None:
        cfg = self.cfg
        area = cfg.area
        self._drain_dt = (t - self._last_drain) if self._last_drain is not None else 1 / 30
        self._last_drain = t
        if h is None:
            if self._t is None:
                self._release("tracking lost - values held", latch=False)
            else:
                self._holding = True
            return
        self._holding = False

        # Backlash dead zone: the reference follows the hand only once the hand
        # is more than `deadzone` away from it.
        prev_ref = self._ref if self._ref is not None else pos
        if self._resync:
            ref = pos  # never apply motion that happened while unseen
            prev_ref = pos
        else:
            dz = cfg.deadzone
            ref = (
                _deadzone_follow(prev_ref[0], pos[0], dz / self.aspect),
                _deadzone_follow(prev_ref[1], pos[1], dz),
            )
        self._ref = ref

        # Exit checks (with confirmation time)
        below = pos[1] > area.y1 + cfg.exit_margin
        outside = (
            pos[0] < area.x0 - cfg.side_margin
            or pos[0] > area.x1 + cfg.side_margin
            or pos[1] < area.y0 - cfg.side_margin
        )
        if below or outside:
            if self._exit_since is None:
                self._exit_since = t
            if t - self._exit_since >= cfg.exit_confirm_s:
                if below:
                    self._release("lowered out of area - values held", latch=True)
                else:
                    self._release("left area - values held", latch=True)
                return
        else:
            self._exit_since = None

        closing = cfg.clutch_enabled and h.digits <= cfg.fist_max_digits
        if closing:
            if self._fist_since is None:
                self._fist_since = t
            if t - self._fist_since >= cfg.clutch_s:
                self._release("hand closed - values held", latch=True)
                return
        else:
            self._fist_since = None

        frozen = pos[1] > area.y1 or below or outside or closing
        if not frozen:
            k = cfg.sensitivity
            self._acc[0] += (ref[0] - prev_ref[0]) / cfg.x_travel * k
            self._acc[1] += -(ref[1] - prev_ref[1]) / cfg.y_travel * k  # up = more
            self._acc = [max(-1.0, min(1.0, a)) for a in self._acc]

        # Possible exit stroke: fast downward motion. Hold its effect back.
        fast_down = self._vy > cfg.exit_stroke_speed and cfg.exit_hold_s > 0
        if fast_down:
            if self._stroke_since is None:
                self._stroke_since = t
            if t - self._stroke_since <= cfg.exit_hold_s:
                return
        else:
            self._stroke_since = None
        self._drain()

    def _drain(self) -> None:
        step = self.cfg.max_value_rate * min(max(self._drain_dt, 1 / 240), 0.05)
        axes = MODE_AXES[self.mode]
        for i, name in enumerate(("x", "y")):
            a = self._acc[i]
            if a == 0.0:
                continue
            d = max(-step, min(step, a))
            self._acc[i] = a - d
            params = axes[name]
            for p in params:
                self.values[p] = clamp01(self.values[p] + d)
            # at a range end: drop leftover so reversing responds immediately
            if all((self.values[p] >= 1.0) if a > 0 else (self.values[p] <= 0.0) for p in params):
                self._acc[i] = 0.0

    def _release(self, reason: str, latch: bool) -> None:
        self.state = State.IDLE
        self.latch = latch
        self._anchor = None
        self._exit_since = self._fist_since = self._stroke_since = None
        self._holding = False
        if any(abs(a) > 1e-6 for a in self._acc):
            self._event("discarded exit-stroke motion")
        self._acc = [0.0, 0.0]
        self._event(f"released: {reason}")

    def _event(self, msg: str) -> None:
        self._events.append(msg)

    def _take_events(self) -> list[str]:
        ev, self._events = self._events, []
        return ev
