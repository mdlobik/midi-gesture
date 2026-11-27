"""State-machine tests: accidental activation, tracking loss, re-entry,
mode changes and parameter jumps. Synthetic hand streams at 30 fps."""

from __future__ import annotations

import random

import pytest

from handfx.config import PARAMS, Area, ControlConfig
from handfx.controller import Controller, HandObs, State

FPS = 30.0
DT = 1 / FPS
AREA = Area(0.4, 0.1, 0.9, 0.55)  # bottom edge 0.55, exit line 0.55 + 0.06


def open_hand(x, y, label="Right", size=0.15, idx=0):
    return HandObs(label=label, pos=(x, y), size=size, digits=5, idx=idx)


def pick_hand(x, y, label="Right"):
    """Picking grip: thumb + index pinch the pick, others curled."""
    return HandObs(label=label, pos=(x, y), size=0.15, digits=1)


def fist(x, y, label="Right"):
    return HandObs(label=label, pos=(x, y), size=0.15, digits=0)


class Sim:
    def __init__(self, **cfg):
        c = ControlConfig(area=AREA, **cfg)
        self.ctl = Controller(c, {p: 0.5 for p in PARAMS}, aspect=1.0)
        self.ctl.arm()
        self.t = 0.0
        self.st = None
        self.trace = []

    def step(self, hands):
        self.t += DT
        self.st = self.ctl.update(self.t, hands)
        self.trace.append(dict(self.st.values))
        return self.st

    def hold(self, seconds, hands_fn):
        n = int(round(seconds * FPS))
        for _ in range(n):
            self.step(hands_fn())
        return self.st

    def move(self, p0, p1, seconds, make=open_hand, **kw):
        n = max(1, int(round(seconds * FPS)))
        for i in range(1, n + 1):
            f = i / n
            self.step([make(p0[0] + (p1[0] - p0[0]) * f, p0[1] + (p1[1] - p0[1]) * f, **kw)])
        return self.st

    def engage_at(self, x, y):
        # out of zone first so the arm latch clears, then present and dwell
        self.hold(0.1, lambda: [pick_hand(0.6, 0.8)])
        self.hold(0.6, lambda: [open_hand(x, y)])
        assert self.st.state == State.ENGAGED
        return self.st

    @property
    def v(self):
        return self.st.values


def max_step(trace):
    worst = 0.0
    for a, b in zip(trace, trace[1:]):
        worst = max(worst, max(abs(a[p] - b[p]) for p in PARAMS))
    return worst


# ------------------------------------------------------------- activation


def test_disarmed_never_engages():
    s = Sim()
    s.ctl.disarm()
    s.hold(2.0, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.DISARMED
    s.move((0.6, 0.3), (0.9, 0.1), 0.5)
    assert s.v == {p: 0.5 for p in PARAMS}


def test_dwell_required_before_engaging():
    s = Sim(dwell_s=0.35)
    s.hold(0.1, lambda: [pick_hand(0.6, 0.8)])
    s.hold(0.2, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.DWELL
    assert 0 < s.st.dwell < 1
    s.hold(0.3, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.ENGAGED


def test_open_hand_sweeping_through_area_does_not_engage():
    s = Sim()
    s.hold(0.1, lambda: [pick_hand(0.6, 0.8)])
    # a gesture/arm swing passing through the zone at 2 frame-widths/s
    s.move((0.1, 0.3), (1.0, 0.3), 0.45)
    s.move((1.0, 0.3), (0.1, 0.3), 0.45)
    assert all(v == {p: 0.5 for p in PARAMS} for v in s.trace)
    assert s.st.state != State.ENGAGED


def test_playing_hand_in_area_never_engages():
    s = Sim()
    rng = random.Random(1)
    for _ in range(300):  # 10 s of strumming with the picking grip, inside the zone
        s.step([pick_hand(0.6 + rng.uniform(-0.05, 0.05), 0.45 + rng.uniform(-0.08, 0.08))])
    assert s.st.state == State.IDLE


def test_open_hand_outside_area_does_not_engage():
    s = Sim()
    s.hold(2.0, lambda: [open_hand(0.2, 0.3)])  # left of zone
    assert s.st.state == State.IDLE
    s.hold(2.0, lambda: [open_hand(0.6, 0.8)])  # below zone (playing position)
    assert s.st.state == State.IDLE


def test_wrong_hand_is_ignored():
    s = Sim(hand="Right")
    s.hold(0.1, lambda: [])
    s.hold(2.0, lambda: [open_hand(0.6, 0.3, label="Left")])
    assert s.st.state == State.IDLE
    assert s.st.selected is None


def test_tiny_hand_audience_is_ignored():
    s = Sim(min_hand_size=0.06)
    s.hold(0.1, lambda: [])
    s.hold(2.0, lambda: [open_hand(0.6, 0.3, size=0.03)])
    assert s.st.state == State.IDLE


def test_arming_with_hand_already_open_in_zone_requires_re_presenting():
    s = Sim()
    s.ctl.disarm()
    s.hold(0.5, lambda: [open_hand(0.6, 0.3)])
    s.ctl.arm()
    s.hold(2.0, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.IDLE and s.st.latched
    s.hold(0.1, lambda: [fist(0.6, 0.3)])  # close the hand once
    s.hold(0.6, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.ENGAGED


def test_brief_classifier_glitch_during_dwell_is_tolerated():
    s = Sim(dwell_s=0.35, dwell_glitch_s=0.1)
    s.hold(0.1, lambda: [pick_hand(0.6, 0.8)])
    s.hold(0.2, lambda: [open_hand(0.6, 0.3)])
    s.step([HandObs("Right", (0.6, 0.3), 0.15, digits=3)])  # one frame "not open"
    s.hold(0.25, lambda: [open_hand(0.6, 0.3)])
    assert s.st.state == State.ENGAGED


# ------------------------------------------------------------- control


def test_engaging_never_changes_values():
    s = Sim()
    s.engage_at(0.85, 0.15)  # far corner: still no jump
    assert s.v == {p: 0.5 for p in PARAMS}
    assert max_step(s.trace) == 0.0


def test_space_mode_directions():
    s = Sim(x_travel=0.4, y_travel=0.3)
    s.engage_at(0.6, 0.35)
    s.move((0.6, 0.35), (0.75, 0.35), 0.5)  # right
    assert s.v["reverb_mix"] > 0.75 and s.v["delay_mix"] > 0.75
    assert s.v["reverb_decay"] == pytest.approx(0.5, abs=0.02)
    s.move((0.75, 0.35), (0.75, 0.2), 0.5)  # up
    assert s.v["reverb_decay"] > 0.85 and s.v["delay_feedback"] > 0.85
    s.move((0.75, 0.2), (0.5, 0.2), 0.6)  # left
    assert s.v["reverb_mix"] < 0.5 and s.v["delay_mix"] < 0.5


def test_reverb_and_delay_modes_only_touch_their_params():
    s = Sim()
    s.ctl.set_mode("reverb")
    s.engage_at(0.6, 0.35)
    s.move((0.6, 0.35), (0.7, 0.25), 0.5)
    assert s.v["reverb_mix"] > 0.6 and s.v["reverb_decay"] > 0.6
    assert s.v["delay_mix"] == 0.5 and s.v["delay_feedback"] == 0.5
    s.ctl.set_mode("delay")
    before = dict(s.v)
    s.move((0.7, 0.25), (0.6, 0.35), 0.5)
    assert s.v["reverb_mix"] == before["reverb_mix"]
    assert s.v["delay_mix"] < 0.5 and s.v["delay_feedback"] < 0.5


def test_mode_change_while_engaged_does_not_jump():
    s = Sim()
    s.engage_at(0.6, 0.35)
    s.move((0.6, 0.35), (0.75, 0.25), 0.4)
    s.hold(0.3, lambda: [open_hand(0.75, 0.25)])  # settle (smoothing)
    before = dict(s.v)
    s.ctl.set_mode("delay")
    s.step([open_hand(0.75, 0.25)])
    for p in PARAMS:
        assert s.v[p] == pytest.approx(before[p], abs=1e-3)
    assert s.st.state == State.ENGAGED
    assert s.st.anchor == pytest.approx(s.st.pos, abs=1e-3)


def test_dead_zone_ignores_jitter():
    s = Sim(deadzone=0.012)
    s.engage_at(0.6, 0.35)
    rng = random.Random(3)
    for _ in range(150):
        s.step([open_hand(0.6 + rng.uniform(-0.008, 0.008), 0.35 + rng.uniform(-0.008, 0.008))])
    assert s.v == {p: 0.5 for p in PARAMS}


def test_values_clamp_and_reverse_immediately():
    s = Sim(x_travel=0.2)
    s.engage_at(0.5, 0.35)
    s.move((0.5, 0.35), (0.9, 0.35), 0.6)  # way past the top of the range
    assert s.v["reverb_mix"] == 1.0
    s.hold(0.3, lambda: [open_hand(0.9, 0.35)])
    s.move((0.9, 0.35), (0.85, 0.35), 0.2)  # small move back responds at once
    assert s.v["reverb_mix"] < 0.97  # no dead travel after over-shooting the end


def test_slow_downward_adjustment_stays_engaged():
    s = Sim()
    s.engage_at(0.6, 0.2)
    s.move((0.6, 0.2), (0.6, 0.5), 1.5)  # slow, ends inside the zone
    assert s.st.state == State.ENGAGED
    assert s.v["reverb_decay"] < 0.2


# ------------------------------------------------------------- release


def test_hysteresis_band_holds_and_freezes():
    s = Sim(exit_margin=0.06)
    s.engage_at(0.6, 0.4)
    s.move((0.6, 0.4), (0.6, 0.53), 0.5)
    s.hold(0.3, lambda: [open_hand(0.6, 0.53)])
    v_edge = dict(s.v)
    s.move((0.6, 0.53), (0.6, 0.59), 0.6)  # slowly into the band, above the exit line
    s.hold(0.3, lambda: [open_hand(0.6, 0.59)])
    assert s.st.state == State.ENGAGED and s.st.in_band
    frozen = dict(s.v)
    # only the 0.02 of travel left inside the zone may count (0.02 / 0.3)
    assert v_edge["reverb_decay"] - frozen["reverb_decay"] <= 0.02 / 0.3 + 0.01
    s.hold(0.5, lambda: [open_hand(0.6, 0.595)])
    assert s.v == frozen
    # coming back up continues smoothly from the frozen value
    s.move((0.6, 0.59), (0.6, 0.45), 0.4)
    assert s.st.state == State.ENGAGED
    assert max_step(s.trace) < 0.1


def test_quick_drop_out_releases_holds_and_ignores_exit_stroke():
    s = Sim(exit_margin=0.06, exit_hold_s=0.25)
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.7, 0.2), 0.6)  # deliberate setting
    s.hold(0.3, lambda: [open_hand(0.7, 0.2)])
    target = dict(s.v)
    s.move((0.7, 0.2), (0.7, 0.85), 0.2)  # quick drop back to the guitar
    s.hold(0.3, lambda: [pick_hand(0.7, 0.85)])
    assert s.st.state == State.IDLE
    for p in PARAMS:
        assert s.v[p] == pytest.approx(target[p], abs=0.03), p
    held = dict(s.v)
    s.hold(1.0, lambda: [pick_hand(0.7, 0.85)])  # playing: values held
    assert s.v == held


def test_reentry_requires_fresh_dwell_and_continues_from_held_values():
    s = Sim()
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.7, 0.3), 0.5)
    s.move((0.7, 0.3), (0.7, 0.85), 0.2)
    s.hold(0.2, lambda: [pick_hand(0.7, 0.85)])
    held = dict(s.v)
    s.move((0.7, 0.85), (0.5, 0.4), 0.2, make=open_hand)  # back up, different spot
    assert s.st.state != State.ENGAGED
    s.hold(0.6, lambda: [open_hand(0.5, 0.4)])
    assert s.st.state == State.ENGAGED
    assert s.v == held  # new neutral point, no jump
    s.move((0.5, 0.4), (0.6, 0.4), 0.3)
    assert s.v["reverb_mix"] > held["reverb_mix"]


def test_leaving_sideways_releases():
    s = Sim(side_margin=0.1)
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.2, 0.3), 0.5)
    s.hold(0.2, lambda: [open_hand(0.2, 0.3)])
    assert s.st.state == State.IDLE


def test_clutch_fist_releases_in_place():
    s = Sim(clutch_s=0.2)
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.7, 0.3), 0.3)
    v = dict(s.v)
    s.hold(0.4, lambda: [fist(0.7, 0.3)])
    assert s.st.state == State.IDLE
    assert s.v == v
    s.hold(0.6, lambda: [open_hand(0.6, 0.3)])  # re-open to re-engage
    assert s.st.state == State.ENGAGED


def test_disarm_while_engaged_releases_and_holds():
    s = Sim()
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.7, 0.25), 0.3)
    v = dict(s.v)
    s.ctl.disarm()
    s.move((0.7, 0.25), (0.4, 0.5), 0.3)
    assert s.st.state == State.DISARMED and s.v == v


# ------------------------------------------------------------- tracking loss


def test_short_dropout_bridged_without_jump():
    s = Sim(loss_grace_s=0.25)
    s.engage_at(0.6, 0.3)
    s.hold(0.15, lambda: [])  # 4-5 frames missing
    assert s.st.state == State.ENGAGED and s.st.holding
    v = dict(s.v)
    s.step([open_hand(0.66, 0.26)])  # hand moved while unseen
    assert s.v == v  # motion across the gap is not applied
    s.move((0.66, 0.26), (0.7, 0.26), 0.2)
    assert s.v["reverb_mix"] > v["reverb_mix"]


def test_long_loss_releases_holds_and_requires_dwell():
    s = Sim(loss_grace_s=0.25)
    s.engage_at(0.6, 0.3)
    s.move((0.6, 0.3), (0.7, 0.3), 0.3)
    v = dict(s.v)
    s.hold(0.5, lambda: [])
    assert s.st.state == State.IDLE
    assert s.v == v
    s.step([open_hand(0.5, 0.2)])  # reappears elsewhere, open, in zone
    assert s.st.state != State.ENGAGED
    s.move((0.5, 0.2), (0.55, 0.15), 0.1)
    assert s.v == v
    s.hold(0.6, lambda: [open_hand(0.55, 0.15)])
    assert s.st.state == State.ENGAGED and s.v == v


def test_fretting_hand_cannot_take_over_when_tracked_hand_vanishes():
    s = Sim()
    s.engage_at(0.6, 0.3)
    v = dict(s.v)
    # picking hand disappears; a Right-labelled detection appears far away
    s.hold(0.2, lambda: [open_hand(0.15, 0.5, label="Right")])
    assert s.v == v
    s.hold(0.3, lambda: [open_hand(0.15, 0.5, label="Right")])
    assert s.st.state == State.IDLE  # released, not hijacked
    assert s.v == v


def test_fretting_hand_visible_throughout_is_ignored():
    s = Sim()
    fret = lambda: open_hand(0.2, 0.55, label="Left")  # noqa: E731
    s.hold(0.1, lambda: [pick_hand(0.6, 0.8), fret()])
    s.hold(0.6, lambda: [open_hand(0.6, 0.3), fret()])
    assert s.st.state == State.ENGAGED
    s.move((0.6, 0.3), (0.7, 0.3), 0.3)
    assert s.st.selected == 0


def test_brief_handedness_flip_while_engaged_is_tolerated():
    s = Sim()
    s.engage_at(0.6, 0.3)
    s.step([open_hand(0.601, 0.3, label="Left")])
    s.step([open_hand(0.602, 0.3, label="Left")])
    assert s.st.state == State.ENGAGED and not s.st.holding


# ------------------------------------------------------------- explicit / external


def test_reset_to_baseline_and_external_updates():
    s = Sim()
    base = {"reverb_mix": 0.1, "reverb_decay": 0.2, "delay_mix": 0.3, "delay_feedback": 0.4}
    s.ctl.reset_values(base)
    s.step([])
    assert s.v == base
    assert s.ctl.set_external("reverb_mix", 0.9)
    s.engage_at(0.6, 0.3)
    assert not s.ctl.set_external("reverb_mix", 0.0)  # hand owns it while engaged
    assert s.v["reverb_mix"] == 0.9


# ------------------------------------------------------------- property: no jumps


@pytest.mark.parametrize("seed", range(25))
def test_random_sessions_never_jump(seed):
    """Noisy random sessions with dropouts, mislabels, extra hands, mode
    switches and arm toggles. A value may change per frame by at most what
    the real hand motion allows (max speed * dt / travel)."""
    rng = random.Random(seed)
    s = Sim(x_travel=0.35, y_travel=0.3)
    x, y = 0.6, 0.7
    for _ in range(900):
        r = rng.random()
        if r < 0.01:
            s.ctl.set_mode(rng.choice(["space", "reverb", "delay"]))
        elif r < 0.013:
            s.ctl.disarm() if s.ctl.armed else s.ctl.arm()
        x = min(1, max(0, x + rng.gauss(0, 0.015)))
        y = min(1, max(0, y + rng.gauss(0, 0.015)))
        if rng.random() < 0.02:  # teleport (misdetection / different hand)
            x, y = rng.random(), rng.random()
        hands = []
        if rng.random() > 0.1:  # 10 % dropped frames
            digits = 5 if rng.random() < 0.7 else rng.randint(0, 5)
            label = "Right" if rng.random() > 0.05 else "Left"
            hands.append(HandObs(label, (x, y), 0.15, digits))
        if rng.random() < 0.3:
            hands.append(open_hand(rng.random(), rng.random(), label=rng.choice(["Left", "Right"])))
        s.step(hands)
    # bound: the value rate limit (4 ranges/s) over one frame
    bound = 4.0 * DT + 1e-9
    assert max_step(s.trace) <= bound


def test_fast_deliberate_downward_move_inside_zone_still_applies():
    s = Sim(exit_hold_s=0.25)
    s.engage_at(0.6, 0.15)
    s.move((0.6, 0.15), (0.6, 0.45), 0.2)  # quick flick down, stays in the zone
    s.hold(0.5, lambda: [open_hand(0.6, 0.45)])
    assert s.st.state == State.ENGAGED
    assert s.v["reverb_decay"] < 0.1


def test_value_rate_limit_spreads_fast_motion():
    s = Sim(max_value_rate=2.0, x_travel=0.2)
    s.engage_at(0.5, 0.3)
    s.move((0.5, 0.3), (0.7, 0.3), 0.1)  # very fast flick: full range in 0.1 s
    assert max_step(s.trace) <= 2.0 * DT + 1e-9
    s.hold(0.6, lambda: [open_hand(0.7, 0.3)])
    assert s.v["reverb_mix"] > 0.9  # ...but it still gets there


@pytest.mark.parametrize("fps", [7, 10, 15])
def test_slow_tracking_still_engages_and_bridges(fps):
    """A slow phone or busy Mac may track at 7-15 fps: frames that far apart
    must not count as losing the hand."""
    c = ControlConfig(area=AREA)
    ctl = Controller(c, {p: 0.5 for p in PARAMS}, aspect=1.0)
    ctl.arm()
    t, dt = 0.0, 1 / fps
    for _ in range(int(0.3 * fps)):
        t += dt
        ctl.update(t, [pick_hand(0.6, 0.8)])
    for _ in range(int(1.5 * fps)):
        t += dt
        st = ctl.update(t, [open_hand(0.6, 0.3)])
    assert st.state == State.ENGAGED
    for i in range(int(0.6 * fps)):
        t += dt
        st = ctl.update(t, [open_hand(0.6 + 0.2 * i / (0.6 * fps), 0.3)])
    assert st.values["reverb_mix"] > 0.6
