"""MidiIO port logic against a fake mido module (CoreMIDI itself is only
available on the Mac)."""

from __future__ import annotations

import sys
import types

import pytest


class FakePort:
    def __init__(self, name, callback=None, virtual=False, **kw):
        self.name, self.callback, self.virtual, self.kw = name, callback, virtual, kw
        self.sent, self.closed = [], False

    def send(self, msg):
        self.sent.append(msg)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_mido(monkeypatch):
    m = types.SimpleNamespace()
    m.inputs = ["HandFX", "Morningstar MC8 Pro", "IAC Driver Bus 1"]
    m.opened = []

    def open_output(name, virtual=False, **kw):
        p = FakePort(name, virtual=virtual, **kw)
        m.opened.append(p)
        return p

    def open_input(name, virtual=False, callback=None, **kw):
        if not virtual and name not in m.inputs:
            raise OSError("no such port")
        p = FakePort(name, callback, virtual, **kw)
        m.opened.append(p)
        return p

    m.open_output, m.open_input = open_output, open_input
    m.get_input_names = lambda: list(m.inputs)
    m.Message = lambda type, **kw: types.SimpleNamespace(type=type, **kw)
    monkeypatch.setitem(sys.modules, "mido", m)
    return m


def test_ports_filtering_reconnect_and_parsing(fake_mido):
    from handfx.midi_io import MidiIO

    got = []
    io = MidiIO(lambda msg, src: got.append((msg, src)))
    io.open("HandFX", "HandFX")
    assert io.out.virtual and io.out.kw["client_name"] == "HandFX"
    assert "HandFX" not in io.list_inputs()  # never loop our own output back

    io.set_control_input("Morningstar MC8 Pro")
    assert io.ctl_name == "Morningstar MC8 Pro"
    io.ctl.callback(types.SimpleNamespace(type="control_change", channel=15, control=30, value=127))
    io.ctl.callback(types.SimpleNamespace(type="clock"))  # ignored
    assert len(got) == 1 and got[0][0].channel == 16 and got[0][0].number == 30

    fake_mido.inputs.remove("Morningstar MC8 Pro")  # unplugged mid-show
    io.poll("Morningstar MC8 Pro")
    assert io.ctl is None
    fake_mido.inputs.append("Morningstar MC8 Pro Port 1")  # back, new suffix
    io.poll("Morningstar MC8 Pro")
    assert io.ctl_name == "Morningstar MC8 Pro Port 1"

    io.send_cc(0, 20, 99)
    msg = io.out.sent[-1]
    assert (msg.type, msg.channel, msg.control, msg.value) == ("control_change", 0, 20, 99)
    io.close()


def test_output_failure_is_reported_not_hidden(fake_mido):
    from handfx.midi_io import MidiIO

    def boom(*a, **k):
        raise OSError("CoreMIDI refused")

    fake_mido.open_output = boom
    io = MidiIO(lambda *a: None)
    io.open("HandFX", "HandFX")
    assert io.out is None and "CoreMIDI refused" in io.out_error
    with pytest.raises(RuntimeError):
        io.send_cc(0, 20, 1)
