"""Rehearsal recording + replay analysis, driven through the real engine
(phone path, so the recorded hands are real landmark sets)."""

from __future__ import annotations

import gzip

from handfx import rehearsal
from handfx.config import Area, ControlConfig
from handfx.controller import State
from tests.phone_helpers import hand_payload
from tests.test_engine_phone import PhoneRig

PLAY = lambda f: [hand_payload(0.6, 0.82, "pick"), hand_payload(0.15, 0.6, "pick", label="Left")]  # noqa: E731


def record_session(tmp_path, script):
    r = PhoneRig()
    path = tmp_path / "rec.jsonl.gz"
    r.eng.post("record_start", path)
    r.send([])
    for kind, seconds, fn in script:
        if kind == "cmd":
            r.eng.post(fn)
            r.send([])
        else:
            r.run(seconds, fn)
    r.eng.post("record_stop")
    snap = r.send([])
    assert snap.recording is None
    return path, r


def test_recording_contains_landmarks_only_and_round_trips(tmp_path):
    path, _ = record_session(tmp_path, [("run", 1.0, PLAY)])
    rec = rehearsal.load(path)
    assert rec.header["v"] == 1 and "control" in rec.header
    assert 28 <= len(rec.frames) <= 33 and abs(rec.duration - 1.03) < 0.1
    lbl, score, pts, world = rec.frames[5][1][0]
    assert lbl == "Right" and len(pts) == 21 and len(world) == 21
    # mirrored-view coordinates are stored, so the palm is where the HUD showed it
    assert abs(sum(pts[i][0] for i in (0, 5, 9, 13, 17)) / 5 - 0.6) < 1e-3
    assert path.stat().st_size < 60_000  # ~1 s; no video in there


def test_replay_of_pure_playing_is_quiet_and_flags_a_bad_zone(tmp_path):
    # performer only plays (disarmed); one moment the picking hand opens and
    # rests at the guitar's upper edge for 1 s
    script = [
        ("run", 3.0, PLAY),
        ("run", 1.0, lambda f: [hand_payload(0.6, 0.62, "open")]),
        ("run", 3.0, PLAY),
    ]
    path, _ = record_session(tmp_path, script)
    rec = rehearsal.load(path)

    good = ControlConfig(area=Area(0.35, 0.05, 0.95, 0.5))
    rep = rehearsal.replay(rec, good, armed="always")
    assert rep.engagements == [] and rep.tracked_fraction > 0.9
    assert "stayed quiet" in rep.summary()

    bad = ControlConfig(area=Area(0.35, 0.05, 0.95, 0.7))  # zone reaches down into the playing area
    rep = rehearsal.replay(rec, bad, armed="always")
    assert len(rep.engagements) == 1
    e = rep.engagements[0]
    assert e.suspicious and not e.performer_armed
    assert 3.0 < e.start < 4.0
    assert "SUSPICIOUS" in rep.summary()
    states = [s for _, _, s in rep.timeline]
    assert states[:3] == ["idle", "dwell", "engaged"]


def test_replay_as_recorded_follows_arming_and_mode(tmp_path):
    raise_and_move = lambda f: [hand_payload(0.6 + 0.12 * f, 0.3, "open")]  # noqa: E731
    script = [
        ("run", 0.5, PLAY),
        ("cmd", 0, "arm"),
        ("run", 0.6, lambda f: [hand_payload(0.6, 0.3, "open")]),
        ("run", 0.6, raise_and_move),
        ("run", 0.4, PLAY),
        ("cmd", 0, "disarm"),
        ("run", 0.5, PLAY),
    ]
    path, r = record_session(tmp_path, script)
    rec = rehearsal.load(path)
    assert ("armed" in [e for _, e in rec.events]) and ("disarmed" in [e for _, e in rec.events])
    rep = rehearsal.replay(rec, r.eng.cfg.control, armed="as_recorded")
    assert len(rep.engagements) == 1
    e = rep.engagements[0]
    assert e.performer_armed and not e.suspicious and e.movement > 0.3
    assert e.reason.startswith("lowered out of area")


def test_truncated_recording_still_loads(tmp_path):
    path, _ = record_session(tmp_path, [("run", 1.0, PLAY)])
    data = gzip.decompress(path.read_bytes())
    cut = tmp_path / "cut.jsonl.gz"
    cut.write_bytes(gzip.compress(data)[:-40])  # killed mid-write
    rec = rehearsal.load(cut)
    assert rec.truncated and len(rec.frames) > 10
    assert "ends abruptly" in rehearsal.replay(rec, ControlConfig()).summary()


def test_cli_replay(tmp_path, capsys, monkeypatch):
    path, _ = record_session(tmp_path, [("run", 1.0, PLAY)])
    monkeypatch.setenv("HANDFX_SETTINGS", str(tmp_path / "settings.json"))
    assert rehearsal.main(["replay", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Engagements: 0" in out
    assert State.IDLE.value == "idle"
