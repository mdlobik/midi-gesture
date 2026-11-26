"""Engine driven by phone landmark frames (no camera, fake MIDI)."""

from __future__ import annotations

from handfx.config import AppConfig, Area
from handfx.controller import State
from handfx.engine import Engine
from handfx.phone.protocol import parse_command, parse_frame
from tests.phone_helpers import frame_msg, hand_payload
from tests.test_engine import FakeMidi


class FakeLink:
    def __init__(self):
        self.sent = []

    def broadcast(self, msg):
        self.sent.append(msg)

    def info(self):
        return {"connected": True, "client": "test", "fps": 30.0}


class PhoneRig:
    def __init__(self):
        cfg = AppConfig()
        cfg.camera.source = "phone"
        cfg.control.area = Area(0.3, 0.1, 0.95, 0.55)
        cfg.values = {"reverb_mix": 0.5, "reverb_decay": 0.5, "delay_mix": 0.5, "delay_feedback": 0.5}
        self.mac = 1000.0
        self.phone_ms = 50_000.0
        self.eng = Engine(cfg, midi_factory=FakeMidi, clock=lambda: self.mac)
        self.eng.open_midi()
        self.link = FakeLink()
        self.eng.phone = self.link
        self.cid = 1

    def send(self, hands, latency=0.02):
        self.phone_ms += 1000 / 30
        self.mac += 1 / 30
        f = parse_frame(frame_msg(self.phone_ms, hands))
        self.eng.phone_frame(f, self.mac + latency, self.cid)
        return self.eng.step()

    def run(self, seconds, fn):
        n = int(round(seconds * 30))
        snap = None
        for i in range(n):
            snap = self.send(fn(i / max(1, n - 1)))
        return snap

    def silence(self, seconds):
        snap = None
        for _ in range(int(seconds * 10)):
            self.mac += 0.1
            snap = self.eng.step()
        return snap


def test_phone_frames_engage_and_send_midi():
    r = PhoneRig()
    r.eng.post("arm")
    r.run(0.2, lambda f: [hand_payload(0.6, 0.8, "pick")])
    snap = r.run(0.6, lambda f: [hand_payload(0.6, 0.3, "open")])
    assert snap.status.state == State.ENGAGED
    assert snap.source == "phone" and snap.frame is None and len(snap.draw) == 1
    r.run(0.5, lambda f: [hand_payload(0.6 + 0.15 * f, 0.3, "open")])
    assert {cc for _, cc, _ in r.eng.midi.sent} == {20, 22}
    st = r.link.sent[-1]
    assert st["type"] == "status" and st["state"] == "engaged" and st["selected"] == 0


def test_wifi_jitter_does_not_break_stillness():
    r = PhoneRig()
    r.eng.post("arm")
    r.run(0.2, lambda f: [hand_payload(0.6, 0.8, "pick")])
    import random

    rng = random.Random(4)
    snap = None
    for _ in range(25):  # still open hand, 0-120 ms random delivery delay
        snap = r.send([hand_payload(0.6, 0.3, "open")], latency=rng.uniform(0.0, 0.12))
    assert snap.status.state == State.ENGAGED


def test_phone_disconnect_holds_values_and_releases():
    r = PhoneRig()
    r.eng.post("arm")
    r.run(0.2, lambda f: [hand_payload(0.6, 0.8, "pick")])
    r.run(0.6, lambda f: [hand_payload(0.6, 0.3, "open")])
    r.run(0.3, lambda f: [hand_payload(0.6 + 0.1 * f, 0.3, "open")])
    held = dict(r.eng.ctl.values)
    snap = r.silence(1.0)  # Wi-Fi drops / phone locked
    assert snap.status.state == State.IDLE
    assert r.eng.ctl.values == held
    # reconnects as a new client, hand somewhere else: no jump, needs a fresh dwell
    r.cid = 2
    snap = r.run(0.1, lambda f: [hand_payload(0.4, 0.2, "open")])
    assert snap.status.state != State.ENGAGED and r.eng.ctl.values == held


def test_zone_drawn_on_phone_updates_config():
    r = PhoneRig()
    cmd, area = parse_command({"cmd": "set_area", "arg": {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5}})
    r.eng.post(cmd, area)
    snap = r.send([])
    assert snap.area_update == Area(0.1, 0.1, 0.5, 0.5)
    assert r.eng.cfg.control.area == Area(0.1, 0.1, 0.5, 0.5)
    assert r.link.sent[-1]["area"] == {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5}
