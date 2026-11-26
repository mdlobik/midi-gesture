"""Synthetic landmark frames as the phone would send them."""

from __future__ import annotations

import math

from tests.test_handshape_config import _hand


def hand_payload(x_mirrored: float, y: float, shape: str = "open", label: str = "Right", scale: float = 0.12):
    """A hand whose palm centre lands at (x_mirrored, y) in the selfie view.
    Image landmarks are UNMIRRORED (as the phone sends them)."""
    curl = {"open": [False] * 4, "pick": [True] * 4, "fist": [True] * 4}[shape]
    world = _hand(curl, thumb_out=(shape == "open"))
    palm = [world[i] for i in (0, 5, 9, 13, 17)]
    cx = sum(p[0] for p in palm) / 5
    cy = sum(p[1] for p in palm) / 5
    k = scale / 0.08  # world palm length 0.08 m -> `scale` of frame height
    x_raw = 1.0 - x_mirrored
    lm = [[x_raw - (p[0] - cx) * k * 0.75, y + (p[1] - cy) * k, p[2] * k] for p in world]
    return {"label": label, "score": 0.97, "lm": lm, "wlm": [list(p) for p in world]}


def frame_msg(ts_ms: float, hands, w=640, h=480):
    return {"type": "frame", "ts": ts_ms, "w": w, "h": h, "hands": hands}


def approx(a, b, tol=1e-6):
    return math.isclose(a, b, abs_tol=tol)
