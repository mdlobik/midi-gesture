"""Builds the real Qt window off-screen and drives it with a fake engine
loop (no camera / CoreMIDI needed)."""

from __future__ import annotations

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402

from handfx import config as cfgmod  # noqa: E402
from handfx.controller import HandObs, State  # noqa: E402
from handfx.engine import Engine  # noqa: E402
from handfx.ui import MainWindow  # noqa: E402
from tests.test_engine import FakeMidi, FakeTracker  # noqa: E402


class SteppedEngine(Engine):
    """Engine whose loop is driven by the test instead of a thread."""

    def start(self):
        self.open_midi()

    def stop(self):
        pass


@pytest.fixture(scope="module")
def app():
    from handfx.theme import STYLESHEET

    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setStyleSheet(STYLESHEET)
    return a


def test_window_runs_full_cycle(app, tmp_path):
    tracker = FakeTracker()
    clock = {"t": 0.0}
    cfg = cfgmod.AppConfig()
    holder = {}

    def factory(c, on_snapshot):
        e = SteppedEngine(c, tracker_factory=lambda _c: tracker, midi_factory=FakeMidi,
                          on_snapshot=on_snapshot, clock=lambda: clock["t"])
        holder["e"] = e
        return e

    win = MainWindow(cfg, factory, save_path=tmp_path / "s.json")
    win.resize(1400, 850)
    win.show()
    eng: Engine = holder["e"]
    frame = np.full((360, 640, 3), 40, np.uint8)

    def run(seconds, hands):
        for _ in range(int(seconds * 30)):
            clock["t"] += 1 / 30
            tracker.hands = hands
            eng.step(frame)
            app.processEvents()

    run(0.2, [])
    assert "DISARMED" in win.banner.text()
    win.arm_btn.click()
    run(0.1, [HandObs("Right", (0.6, 0.8), 0.15, 1)])
    assert "ARMED" in win.banner.text()
    run(0.6, [HandObs("Right", (0.6, 0.3), 0.15, 5)])
    assert eng.ctl.state == State.ENGAGED
    assert "LIVE" in win.banner.text()
    for i in range(10):
        run(1 / 30, [HandObs("Right", (0.6 + 0.01 * i, 0.3), 0.15, 5)])
    assert eng.midi.sent  # real UI path produced MIDI
    assert win.arm_btn.property("armed") is True

    # keyboard: mode 3 = delay; typing into a spin box must not switch modes
    from PySide6.QtTest import QTest

    QTest.keyClick(win, Qt.Key_3)
    run(0.05, [HandObs("Right", (0.69, 0.3), 0.15, 5)])
    assert win.mode_btns["delay"].isChecked()

    # render once to exercise paint code
    pix = win.grab()
    assert not pix.isNull()
    pix.save(str(tmp_path / "ui.png"))

    win.close()
    saved = cfgmod.load(tmp_path / "s.json")
    assert saved.mode == "delay"
    assert saved.values  # last held values persisted
