"""The phone's standalone mode runs a JavaScript port of the controller.
Run Python and JavaScript on identical randomized hand streams (noise,
dropouts, mislabels, extra hands, arming, mode switches) and require the
same states, selected hands, values, events, hand features and CC values."""

from __future__ import annotations

import dataclasses
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from handfx.config import PARAMS, Area, ControlConfig, default_params
from handfx.controller import Controller, HandObs
from handfx.mapping import u_to_cc
from handfx.tracker import observe
from tests.phone_helpers import hand_payload

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
ROOT = Path(__file__).resolve().parent.parent


def stream(seed):
    rng = random.Random(seed)
    steps, t, x, y = [], 0.0, 0.6, 0.7
    for i in range(1200):
        t += 1 / 30 + rng.uniform(-0.004, 0.004)
        cmd = None
        r = rng.random()
        if i == 5 or r < 0.004:
            cmd = "arm"
        elif r < 0.007:
            cmd = "disarm"
        elif r < 0.015:
            cmd = rng.choice(["space", "reverb", "delay"])
        # wander, sometimes deliberately hold still in the zone
        if rng.random() < 0.02:
            x, y = rng.uniform(0.4, 0.9), rng.uniform(0.15, 0.5)
        if rng.random() < 0.7:
            x += rng.gauss(0, 0.004)
            y += rng.gauss(0, 0.004)
        else:
            x += rng.gauss(0, 0.02)
            y += rng.gauss(0, 0.02)
        x, y = min(1, max(0, x)), min(1, max(0, y))
        hands = []
        if rng.random() > 0.08:
            hands.append({"label": "Right" if rng.random() > 0.04 else "Left", "pos": [x, y],
                          "size": 0.14, "digits": 5 if rng.random() < 0.8 else rng.randint(0, 5),
                          "score": 0.9, "idx": 0})
        if rng.random() < 0.3:
            hands.append({"label": rng.choice(["Left", "Right"]), "pos": [rng.random(), rng.random()],
                          "size": rng.choice([0.03, 0.12]), "digits": rng.randint(0, 5), "score": 0.9,
                          "idx": len(hands)})
        steps.append({"t": t, "hands": hands, "cmd": cmd})
    return steps


def run_python(control, values, steps, aspect):
    ctl = Controller(control, values, "space", aspect)
    out = []
    for s in steps:
        if s["cmd"] == "arm":
            ctl.arm()
        elif s["cmd"] == "disarm":
            ctl.disarm()
        elif s["cmd"]:
            ctl.set_mode(s["cmd"])
        hands = [HandObs(h["label"], tuple(h["pos"]), h["size"], h["digits"], h["score"], h["idx"]) for h in s["hands"]]
        st = ctl.update(s["t"], hands)
        out.append([st.state.value, st.selected, [st.values[p] for p in PARAMS], st.events])
    return out


@pytest.mark.parametrize("seed", range(8))
def test_js_controller_matches_python(seed):
    control = ControlConfig(area=Area(0.4, 0.1, 0.92, 0.55))
    values = {p: 0.5 for p in PARAMS}
    steps = stream(seed)
    aspect = 3 / 4 if seed % 2 else 16 / 9
    lms = []
    for lab, sh in (("Right", "open"), ("Left", "pick"), ("Right", "fist")):
        hp = hand_payload(0.55, 0.4, sh, label=lab)
        raw = [[hp["label"], hp["score"], [[1 - p[0], p[1], p[2]] for p in hp["lm"]], hp["wlm"]]]
        lms.append({"raw": raw, "aspect": aspect, "swap": sh == "fist"})
    us = [i / 50 for i in range(51)]
    job = {"control": {**dataclasses.asdict(control)}, "values": values, "steps": steps,
           "aspect": aspect, "landmarks": lms, "us": us}
    r = subprocess.run(["node", str(ROOT / "tests/js/parity.mjs")], input=json.dumps(job),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    js = json.loads(r.stdout)

    py = run_python(control, values, steps, aspect)
    engaged = sum(1 for o in py if o[0] == "engaged")
    assert engaged > 50, "stream should exercise the engaged state"
    for i, (a, b) in enumerate(zip(py, js["out"])):
        assert a[0] == b[0] and a[1] == b[1] and a[3] == b[3], (i, a, b)
        assert all(abs(u - v) < 1e-9 for u, v in zip(a[2], b[2])), (i, a[2], b[2])

    for l, o in zip(lms, js["obs"]):
        raw = [(h[0], h[1], [tuple(p) for p in h[2]], [tuple(p) for p in h[3]]) for h in l["raw"]]
        pobs, _ = observe(raw, l["aspect"], mirror=False, swap_handedness=l["swap"])
        assert pobs[0].label == o[0]["label"] and pobs[0].digits == o[0]["digits"]
        assert abs(pobs[0].pos[0] - o[0]["pos"][0]) < 1e-12 and abs(pobs[0].size - o[0]["size"]) < 1e-12
    params = default_params()
    for u, row in zip(us, js["ccs"]):
        assert [u_to_cc(u, params[p]) for p in PARAMS] == row
