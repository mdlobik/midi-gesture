"""Calibration wizard: synthetic play + raise sessions through the engine."""

from __future__ import annotations

import random

from handfx.calibrate import PLAY_S, Calibrator
from handfx.config import AppConfig, Area
from handfx.controller import HandObs
from tests.phone_helpers import hand_payload
from tests.test_engine_phone import PhoneRig


def playing(rng, pick_label="Right", fret_label="Left", pick_open_rate=0.0):
    pick_digits = 4 if rng.random() < pick_open_rate else 1
    return [
        HandObs(pick_label, (0.62 + rng.uniform(-0.04, 0.04), 0.80 + rng.uniform(-0.06, 0.05)), 0.14, pick_digits),
        HandObs(fret_label, (0.18 + rng.uniform(-0.06, 0.06), 0.55 + rng.uniform(-0.08, 0.08)), 0.12, 2),
    ]


def run(cal, rng, t, play=PLAY_S + 0.1, raise_hands=None, raise_s=2.5, **kw):
    for _ in range(int(play * 30)):
        t += 1 / 30
        cal.feed(t, playing(rng, **kw))
    assert cal.phase == "raise", cal.error
    for i in range(int(raise_s * 30)):
        t += 1 / 30
        cal.feed(t, raise_hands(i) if raise_hands else [
            HandObs(kw.get("pick_label", "Right"), (0.62 + rng.uniform(-0.004, 0.004), 0.35), 0.14, 5),
            playing(rng, **kw)[1],
        ])
    return t


def test_suggests_zone_above_playing_and_clear_of_fretting_hand():
    rng = random.Random(1)
    cal = Calibrator(AppConfig(), 0.0)
    run(cal, rng, 0.0)
    assert cal.phase == "done"
    r = cal.result
    exit_margin = AppConfig().control.exit_margin
    # release line sits above the playing hand's highest reach (~0.74)
    assert r.area.y1 + exit_margin < 0.745
    assert r.area.y0 < 0.35 < r.area.y1 and r.area.x0 < 0.62 < r.area.x1
    assert r.area.x0 > 0.18 + 0.06  # fretting hand (x≈0.12–0.24) kept outside
    assert not r.swap_handedness and r.open_min_digits == 4
    assert 0.03 <= r.min_hand_size <= 0.08


def test_detects_swapped_labels():
    rng = random.Random(2)
    cal = Calibrator(AppConfig(), 0.0)  # performer said: right hand controls
    run(cal, rng, 0.0, pick_label="Left", fret_label="Right")  # camera labels inverted
    assert cal.phase == "done" and cal.result.swap_handedness
    assert "swapped" in cal.result.describe()


def test_requires_five_digits_when_playing_hand_looks_open():
    rng = random.Random(3)
    cal = Calibrator(AppConfig(), 0.0)
    run(cal, rng, 0.0, pick_open_rate=0.08)
    assert cal.result.open_min_digits == 5


def test_fails_clearly_when_no_hands_or_no_raise():
    cal = Calibrator(AppConfig(), 0.0)
    t = 0.0
    for _ in range(int((PLAY_S + 0.2) * 30)):
        t += 1 / 30
        cal.feed(t, [])
    assert cal.phase == "failed" and "hardly visible" in cal.message

    rng = random.Random(4)
    cal = Calibrator(AppConfig(), 0.0)
    t = 0.0
    for _ in range(int((PLAY_S + 0.1) * 30)):
        t += 1 / 30
        cal.feed(t, playing(rng))
    for _ in range(30 * 26):  # never raises
        t += 1 / 30
        cal.feed(t, playing(rng))
    assert cal.phase == "failed" and "open hand" in cal.message


def test_hand_must_be_held_still_to_count():
    rng = random.Random(5)
    cal = Calibrator(AppConfig(), 0.0)
    wave = lambda i: [HandObs("Right", (0.3 + 0.02 * (i % 30), 0.35), 0.14, 5)]  # noqa: E731
    run(cal, rng, 0.0, raise_hands=wave, raise_s=3.0)
    assert cal.phase == "raise"  # sweeping hand never completes the hold


def test_engine_calibration_flow_end_to_end():
    r = PhoneRig()
    r.eng.post("arm")
    r.send([])
    r.eng.post("calibrate_start")
    snap = r.send([])
    assert snap.status.state.value == "disarmed"  # never live while calibrating
    assert snap.calibration["phase"] == "play"
    play = lambda f: [hand_payload(0.62, 0.82, "pick"), hand_payload(0.18, 0.55, "pick", label="Left")]  # noqa: E731
    r.run(PLAY_S + 0.2, play)
    r.run(2.6, lambda f: [hand_payload(0.62, 0.35, "open"), hand_payload(0.18, 0.55, "pick", label="Left")])
    snap = r.send([])
    assert snap.calibration["phase"] == "done", snap.calibration["message"]
    assert "Zone:" in snap.calibration["summary"]
    assert r.link.sent[-1]["calib"]["phase"] == "done"
    r.eng.post("calibrate_apply")
    snap = r.send([])
    assert snap.calibration is None and snap.calibration_applied is not None
    assert r.eng.cfg.control.area == snap.calibration_applied.area
    assert r.eng.cfg.control.area != Area(0.3, 0.1, 0.95, 0.55)


def test_zone_edge_moves_away_from_a_close_fretting_hand():
    rng = random.Random(6)
    cal = Calibrator(AppConfig(), 0.0)
    t = 0.0
    for _ in range(int((PLAY_S + 0.1) * 30)):
        t += 1 / 30
        cal.feed(t, [
            HandObs("Right", (0.66 + rng.uniform(-0.03, 0.03), 0.82), 0.14, 1),
            HandObs("Left", (0.36 + rng.uniform(-0.04, 0.04), 0.45 + rng.uniform(-0.05, 0.05)), 0.12, 2),
        ])
    for _ in range(80):
        t += 1 / 30
        cal.feed(t, [HandObs("Right", (0.66, 0.3), 0.14, 5)])
    r = cal.result
    assert r.area.x0 >= 0.40 + 0.04  # beyond the fretting hand's right-most reach
    assert r.area.x0 < 0.66 < r.area.x1
    assert any("fretting hand" in n for n in r.notes)
