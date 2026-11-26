import json
import math

from handfx import config as cfgmod
from handfx.handshape import count_extended, hand_size, palm_center


def _hand(curl: list[bool], thumb_out: bool):
    """Synthetic right hand, palm facing camera, fingers pointing up (-y)."""
    pts = [(0.0, 0.0, 0.0)] * 21
    pts[0] = (0.0, 0.0, 0.0)
    xs = (-0.03, -0.01, 0.01, 0.03)
    for f, x in enumerate(xs):
        mcp, pip, dip, tip = 5 + 4 * f, 6 + 4 * f, 7 + 4 * f, 8 + 4 * f
        pts[mcp] = (x, -0.08, 0.0)
        if curl[f]:
            pts[pip] = (x, -0.11, -0.01)
            pts[dip] = (x, -0.10, -0.03)
            pts[tip] = (x, -0.075, -0.025)
        else:
            pts[pip] = (x, -0.11, 0.0)
            pts[dip] = (x, -0.13, 0.0)
            pts[tip] = (x, -0.15, 0.0)
    pts[1] = (-0.03, -0.02, 0.0)
    pts[2] = (-0.05, -0.04, 0.0)
    if thumb_out:
        pts[3] = (-0.07, -0.06, 0.0)
        pts[4] = (-0.09, -0.08, 0.0)
    else:
        pts[3] = (-0.04, -0.06, -0.01)
        pts[4] = (-0.02, -0.07, -0.02)
    return pts


def test_open_hand_counts_five():
    assert count_extended(_hand([False] * 4, True)) == 5


def test_fist_counts_zero():
    assert count_extended(_hand([True] * 4, False)) == 0


def test_pick_grip_is_not_open():
    # thumb and index pinching the pick, the other fingers curled
    assert count_extended(_hand([True, True, True, True], False)) <= 1
    # some players keep the pinky out
    assert count_extended(_hand([True, True, True, False], False)) <= 2


def test_rotation_invariance():
    pts = _hand([False] * 4, True)
    a = math.radians(70)
    rot = [(x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a), z) for x, y, z in pts]
    assert count_extended(rot) == 5


def test_palm_center_and_size():
    pts = [(0.5, 0.5, 0)] * 21
    pts[0] = (0.5, 0.6, 0)
    pts[9] = (0.5, 0.4, 0)
    assert palm_center(pts)[1] == (0.6 + 0.4 + 0.5 * 3) / 5
    assert abs(hand_size(pts, 16 / 9) - 0.2) < 1e-9


def test_config_roundtrip(tmp_path):
    c = cfgmod.AppConfig()
    c.control.area.x0 = 0.3
    c.params["delay_feedback"].hi = 90
    c.midi.bindings.append(cfgmod.Binding("mode_next", "program_change", 1, 4, -1))
    c.values = {"reverb_mix": 0.7}
    path = tmp_path / "s.json"
    cfgmod.save(c, path)
    d = cfgmod.load(path)
    assert d == c


def test_config_tolerates_garbage(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "control": {"dwell_s": "abc", "hand": "Middle", "area": {"x0": 0.9, "x1": 0.1}},
        "params": {"reverb_mix": {"cc": 300}},
        "midi": {"bindings": [{"action": "explode"}, {"action": "arm", "kind": "cc", "number": 5}]},
        "mode": "nope",
        "unknown": 1,
    }))
    c = cfgmod.load(path)
    assert c.control.dwell_s == cfgmod.ControlConfig().dwell_s
    assert c.control.hand == "Right"
    assert c.control.area.x0 == 0.1 and c.control.area.x1 == 0.9
    assert c.params["reverb_mix"].cc == 127
    assert [b.action for b in c.midi.bindings] == ["arm"]
    assert c.mode == "space"
    path.write_text("{not json")
    assert cfgmod.load(path) == cfgmod.AppConfig()
