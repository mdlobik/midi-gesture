"""State feedback to the foot controller (e.g. MC8 Pro LEDs)."""

from __future__ import annotations

import sys
import types

from handfx import config as cfgmod
from handfx.config import STATUS_EVENTS, OutMessage
from handfx.controller import HandObs, State
from tests.test_engine import FakeMidi, Rig


class FeedbackMidi(FakeMidi):
    def __init__(self, on_message):
        super().__init__(on_message)
        self.status = []
        self.status_connects = 1

    def poll_status_output(self, wanted):
        pass

    def send_status(self, kind, ch0, number, value):
        self.status.append((kind, ch0, number, value))
        return True


def rig_with_feedback():
    r = Rig()
    r.eng.midi = FeedbackMidi(r.eng._on_midi)
    r.midi = r.eng.midi
    msgs = {
        "armed": OutMessage("armed", True, "cc", 16, 80, 127),
        "disarmed": OutMessage("disarmed", True, "cc", 16, 80, 0),
        "live": OutMessage("live", True, "cc", 16, 81, 127),
        "released": OutMessage("released", True, "cc", 16, 81, 0),
        "mode_space": OutMessage("mode_space", True, "program_change", 16, 0, 0),
        "mode_delay": OutMessage("mode_delay", True, "program_change", 16, 2, 0),
        "mode_reverb": OutMessage("mode_reverb", False),
    }
    cfg = r.eng.cfg.copy()
    cfg.midi.status_messages = [msgs[e] for e in STATUS_EVENTS]
    r.eng.post("config", cfg)
    return r


def test_state_changes_light_the_controller():
    r = rig_with_feedback()
    r.run(0.1, [])
    # startup / reconnect: current state is pushed once so LEDs match
    assert r.midi.status == [("cc", 15, 80, 0), ("cc", 15, 81, 0), ("program_change", 15, 0, 0)]
    r.midi.status.clear()
    r.run(0.5, [])
    assert r.midi.status == []  # nothing repeats while nothing changes

    r.eng.post("arm")
    r.engage()
    assert r.midi.status == [("cc", 15, 80, 127), ("cc", 15, 81, 127)]
    r.midi.status.clear()
    r.eng.post("mode", "delay")
    r.run(0.1, [HandObs("Right", (0.6, 0.3), 0.15, 5)])
    assert r.midi.status == [("program_change", 15, 2, 0)]
    r.midi.status.clear()
    r.run(0.4, [HandObs("Right", (0.6, 0.85), 0.15, 1)])  # lower out of the zone
    assert r.eng.ctl.state == State.IDLE
    assert r.midi.status == [("cc", 15, 81, 0)]
    r.midi.status.clear()
    r.eng.post("mode", "reverb")  # disabled message: nothing sent
    r.run(0.1, [])
    assert r.midi.status == []


def test_controller_replug_resends_state_and_test_button():
    r = rig_with_feedback()
    r.eng.post("arm")
    r.run(0.1, [])
    r.midi.status.clear()
    r.midi.status_connects += 1  # MC8 unplugged and plugged back in
    r.run(0.1, [])
    assert ("cc", 15, 80, 127) in r.midi.status and ("cc", 15, 81, 0) in r.midi.status
    r.midi.status.clear()
    r.eng.post("status_test", "live")
    r.run(1 / 30, [])
    assert r.midi.status == [("cc", 15, 81, 127)]


def test_status_messages_config_roundtrip_and_cleanup(tmp_path):
    c = cfgmod.AppConfig()
    assert [m.event for m in c.midi.status_messages] == list(STATUS_EVENTS)
    assert not any(m.enabled for m in c.midi.status_messages)  # nothing assumed
    c.midi.status_output = "Morningstar MC8 Pro"
    c.midi.status_messages[2] = OutMessage("live", True, "note_on", 3, 60, 100)
    cfgmod.save(c, tmp_path / "s.json")
    assert cfgmod.load(tmp_path / "s.json") == c
    junk = cfgmod.from_dict({"midi": {"status_messages": [
        {"event": "live", "enabled": True, "channel": 99, "number": 500},
        {"event": "explode", "enabled": True}, {"event": "armed", "kind": "sysex"}]}})
    live = next(m for m in junk.midi.status_messages if m.event == "live")
    assert live.enabled and live.channel == 16 and live.number == 127
    assert [m.event for m in junk.midi.status_messages] == list(STATUS_EVENTS)


def test_midi_io_status_output_hotplug(monkeypatch):
    sent = []

    class Port:
        def __init__(self, name):
            self.name = name

        def send(self, m):
            sent.append(m)

        def close(self):
            pass

    m = types.SimpleNamespace(outputs=["HandFX", "Morningstar MC8 Pro"])
    m.get_output_names = lambda: list(m.outputs)
    m.get_input_names = lambda: []
    m.open_output = lambda name, **kw: Port(name)
    m.Message = lambda type, **kw: types.SimpleNamespace(type=type, **kw)
    monkeypatch.setitem(sys.modules, "mido", m)
    from handfx.midi_io import MidiIO

    io = MidiIO(lambda *a: None)
    io._own_names = ("HandFX",)
    assert io.list_outputs() == ["Morningstar MC8 Pro"]
    io.poll_status_output("Morningstar MC8 Pro")
    assert io.status_name == "Morningstar MC8 Pro" and io.status_connects == 1
    assert io.send_status("program_change", 15, 2, 0)
    assert sent[-1].type == "program_change" and sent[-1].program == 2
    m.outputs.remove("Morningstar MC8 Pro")
    io.poll_status_output("Morningstar MC8 Pro")
    assert io.status_out is None and not io.send_status("cc", 0, 1, 1)
    m.outputs.append("Morningstar MC8 Pro")
    io.poll_status_output("Morningstar MC8 Pro")
    assert io.status_connects == 2
