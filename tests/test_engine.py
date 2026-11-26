"""Engine integration: controller + MIDI out/in wiring, with fake camera,
tracker and MIDI ports (real CoreMIDI is verified on the Mac)."""

from __future__ import annotations

import numpy as np

from handfx.config import AppConfig, Area
from handfx.controller import HandObs, State
from handfx.engine import Engine
from handfx.midi_in import InMsg

FRAME = np.zeros((9, 16, 3), np.uint8)


class FakeMidi:
    def __init__(self, on_message):
        self.on_message = on_message
        self.sent = []
        self.out_error = self.in_error = None
        self.ctl_name = ""

    def open(self, out_name, in_name):
        pass

    def set_control_input(self, name):
        self.ctl_name = name

    def poll(self, wanted):
        pass

    def list_inputs(self):
        return ["Morningstar MC8 Pro"]

    def send_cc(self, ch0, cc, v):
        self.sent.append((ch0, cc, v))

    def close(self):
        pass


class FakeTracker:
    def __init__(self):
        self.hands: list[HandObs] = []

    def process(self, frame, t_ms, swap):
        return list(self.hands), []

    def close(self):
        pass


class Rig:
    def __init__(self, **ctl):
        cfg = AppConfig()
        cfg.control.area = Area(0.4, 0.1, 0.9, 0.55)
        for k, v in ctl.items():
            setattr(cfg.control, k, v)
        cfg.values = {"reverb_mix": 0.5, "reverb_decay": 0.5, "delay_mix": 0.5, "delay_feedback": 0.5}
        self.t = 0.0
        self.tracker = FakeTracker()
        self.eng = Engine(
            cfg,
            tracker_factory=lambda c: self.tracker,
            midi_factory=FakeMidi,
            clock=lambda: self.t,
        )
        self.eng.ctl.aspect = 1.0
        self.eng.open_midi()
        self.midi: FakeMidi = self.eng.midi

    def run(self, seconds, hands=None, fn=None):
        n = int(round(seconds * 30))
        for i in range(n):
            self.t += 1 / 30
            if fn is not None:
                self.tracker.hands = fn(i / max(1, n - 1))
            elif hands is not None:
                self.tracker.hands = hands
            snap = self.eng.step(FRAME)
        return snap

    def engage(self, x=0.6, y=0.3):
        self.run(0.1, [HandObs("Right", (0.6, 0.8), 0.15, 1)])
        snap = self.run(0.6, [HandObs("Right", (x, y), 0.15, 5)])
        assert snap.status.state == State.ENGAGED
        return snap


def test_nothing_sent_on_startup_arming_or_engaging():
    r = Rig()
    r.run(0.5, [])
    r.eng.post("arm")
    r.engage()
    assert r.midi.sent == []


def test_motion_sends_only_changed_ccs_rate_limited():
    r = Rig()
    r.eng.post("arm")
    r.engage()
    r.run(0.5, fn=lambda f: [HandObs("Right", (0.6 + 0.15 * f, 0.3), 0.15, 5)])
    r.run(0.3, [HandObs("Right", (0.75, 0.3), 0.15, 5)])
    ccs = {cc for _, cc, _ in r.midi.sent}
    assert ccs == {20, 22}  # space mode, X only: reverb mix + delay mix
    vals20 = [v for _, cc, v in r.midi.sent if cc == 20]
    assert vals20 == sorted(vals20) and len(vals20) == len(set(vals20))
    assert vals20[-1] > 64
    n = len(r.midi.sent)
    r.run(1.0, [HandObs("Right", (0.75, 0.3), 0.15, 5)])
    assert len(r.midi.sent) == n  # still hand: no redundant messages


def test_mc8_learn_then_toggle_arm_and_mode():
    r = Rig()
    r.eng.post("learn_in", "toggle_arm")
    r.midi.on_message(InMsg("cc", 1, 30, 127), "MC8")
    snap = r.run(1 / 30)
    assert snap.learned is not None and snap.learned.number == 30
    assert snap.status.state == State.DISARMED  # learning doesn't trigger
    r.midi.on_message(InMsg("cc", 1, 30, 127), "MC8")
    r.midi.on_message(InMsg("cc", 1, 30, 0), "MC8")  # release: ignored
    assert r.run(0.05).status.state == State.IDLE
    r.eng.post("learn_in", "mode_delay")
    r.midi.on_message(InMsg("program_change", 1, 3, 0), "MC8")
    r.run(0.3)
    r.midi.on_message(InMsg("program_change", 1, 3, 0), "MC8")
    assert r.run(0.05).status.mode == "delay"


def test_host_feedback_updates_values_without_echo():
    r = Rig()
    r.midi.on_message(InMsg("cc", 1, 21, 10), "HandFX")
    snap = r.run(0.05)
    assert snap.ccs["reverb_decay"] == 10
    assert r.midi.sent == []
    # while engaged, feedback (echoes) is ignored
    r.eng.post("arm")
    r.engage()
    r.midi.on_message(InMsg("cc", 1, 21, 100), "HandFX")
    assert r.run(0.05).ccs["reverb_decay"] == 10


def test_learn_button_solos_one_cc():
    r = Rig()
    r.eng.post("arm")
    r.engage()
    r.eng.post("learn_out", "reverb_decay")
    r.run(0.05)
    assert {cc for _, cc, _ in r.midi.sent} == {21}
    r.midi.sent.clear()
    r.run(0.5, fn=lambda f: [HandObs("Right", (0.6 + 0.15 * f, 0.3 - 0.1 * f), 0.15, 5)])
    assert {cc for _, cc, _ in r.midi.sent} <= {21}  # others muted during learn
    r.run(2.0, [HandObs("Right", (0.75, 0.2), 0.15, 5)])
    assert {20, 22, 23} <= {cc for _, cc, _ in r.midi.sent}  # then flushed


def test_reset_baseline_sends_even_when_disarmed():
    r = Rig()
    r.eng.post("reset_baseline")
    r.run(0.1)
    assert {cc for _, cc, _ in r.midi.sent} == {20, 21, 22, 23}


def test_changing_assignment_sends_nothing_until_motion():
    r = Rig()
    cfg = r.eng.cfg.copy()
    cfg.params["reverb_mix"].cc = 40
    cfg.params["reverb_mix"].hi = 64
    r.eng.post("config", cfg)
    r.run(0.2)
    assert r.midi.sent == []
    r.eng.post("arm")
    r.engage()
    r.run(0.4, fn=lambda f: [HandObs("Right", (0.6 + 0.1 * f, 0.3), 0.15, 5)])
    assert 40 in {cc for _, cc, _ in r.midi.sent}
    assert 20 not in {cc for _, cc, _ in r.midi.sent}


def test_camera_absent_holds_values():
    r = Rig()
    r.eng.post("arm")
    r.engage()
    before = r.eng.ctl.values.copy()
    for _ in range(30):  # camera delivers nothing for a second
        r.t += 1 / 30
        r.tracker.hands = []
        snap = r.eng.step(None)
    assert snap.status.state == State.IDLE
    assert r.eng.ctl.values == before
