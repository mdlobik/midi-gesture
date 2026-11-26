"""Hand-shape features from MediaPipe's 21 landmarks.

Pure functions over (x, y, z) tuples so they are unit-testable without a camera.
Landmark indices: 0 wrist; thumb 1-4; index 5-8; middle 9-12; ring 13-16; pinky 17-20.
"""

from __future__ import annotations

import math
from typing import Sequence

Point = Sequence[float]

WRIST = 0
FINGERS = ((5, 6, 8), (9, 10, 12), (13, 14, 16), (17, 18, 20))  # (mcp, pip, tip)
PALM = (0, 5, 9, 13, 17)


def _sub(a: Point, b: Point) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _len(v: Point) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _dist(a: Point, b: Point) -> float:
    return _len(_sub(a, b))


def _cos(a: Point, b: Point) -> float:
    la, lb = _len(a), _len(b)
    if la < 1e-9 or lb < 1e-9:
        return 0.0
    return (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (la * lb)


def finger_extended(lm: Sequence[Point], mcp: int, pip: int, tip: int) -> bool:
    """A finger is extended if it is roughly straight and its tip is farther
    from the wrist than its middle joint. Rotation and scale invariant."""
    straight = _cos(_sub(lm[pip], lm[mcp]), _sub(lm[tip], lm[pip])) > 0.55
    reaching = _dist(lm[tip], lm[WRIST]) > 1.1 * _dist(lm[pip], lm[WRIST])
    return straight and reaching


def thumb_extended(lm: Sequence[Point]) -> bool:
    palm_width = _dist(lm[5], lm[17])
    if palm_width < 1e-9:
        return False
    away_from_index = _dist(lm[4], lm[5]) > 0.55 * palm_width
    away_from_palm = _dist(lm[4], lm[17]) > _dist(lm[3], lm[17])
    return away_from_index and away_from_palm


def count_extended(lm: Sequence[Point]) -> int:
    """Number of extended digits, 0..5. Prefer MediaPipe *world* landmarks."""
    n = sum(1 for f in FINGERS if finger_extended(lm, *f))
    return n + (1 if thumb_extended(lm) else 0)


def palm_center(lm: Sequence[Point]) -> tuple[float, float]:
    """Palm center in normalized image coords. Stable while fingers move."""
    return (
        sum(lm[i][0] for i in PALM) / len(PALM),
        sum(lm[i][1] for i in PALM) / len(PALM),
    )


def hand_size(lm: Sequence[Point], aspect: float) -> float:
    """Wrist to middle-finger knuckle, in frame heights (aspect = width/height)."""
    dx = (lm[9][0] - lm[0][0]) * aspect
    dy = lm[9][1] - lm[0][1]
    return math.hypot(dx, dy)
