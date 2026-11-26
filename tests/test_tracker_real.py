"""Runs the real MediaPipe hand landmarker on Google's public sample photos.
Skipped when mediapipe, OpenCV or network access is unavailable."""

from __future__ import annotations

import urllib.request
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
pytest.importorskip("mediapipe")

from handfx.model import ensure_model  # noqa: E402
from handfx.tracker import HandTracker  # noqa: E402

BASE = "https://storage.googleapis.com/mediapipe-tasks/"
SAMPLES = {
    "hand_landmarker/woman_hands.jpg": "open",
    "gesture_recognizer/thumbs_up.jpg": "closed",
    "gesture_recognizer/thumbs_down.jpg": "closed",
    "gesture_recognizer/victory.jpg": "closed",
    "gesture_recognizer/pointing_up.jpg": "closed",
}
CACHE = Path(__file__).parent / ".cache"


def _fetch(rel: str) -> Path:
    CACHE.mkdir(exist_ok=True)
    p = CACHE / Path(rel).name
    if not p.exists():
        try:
            urllib.request.urlretrieve(BASE + rel, p)
        except Exception as exc:
            pytest.skip(f"sample image unavailable: {exc}")
    return p


@pytest.fixture(scope="module")
def model():
    try:
        return ensure_model()
    except Exception as exc:
        pytest.skip(f"model unavailable: {exc}")


@pytest.mark.parametrize("rel,expect", SAMPLES.items())
def test_open_hand_classification_on_real_photos(model, rel, expect):
    img = cv2.imread(str(_fetch(rel)))
    rgb = cv2.cvtColor(cv2.flip(img, 1), cv2.COLOR_BGR2RGB)
    tr = HandTracker(model, num_hands=2)
    try:
        obs, draw = tr.process(rgb, 1)
    finally:
        tr.close()
    assert obs, "no hand detected"
    assert len(draw) == len(obs) and all(len(pts) == 21 for _, pts in draw)
    for o in obs:
        assert o.label in ("Left", "Right")
        assert 0 <= o.pos[0] <= 1 and 0 <= o.pos[1] <= 1
        assert o.size > 0.05
    digits = [o.digits for o in obs]
    if expect == "open":
        assert all(d >= 4 for d in digits), digits
    else:
        assert all(d <= 3 for d in digits), digits


def test_blank_frame_and_monotonic_timestamps(model):
    import numpy as np

    tr = HandTracker(model, num_hands=2)
    try:
        frame = np.zeros((360, 640, 3), np.uint8)
        assert tr.process(frame, 100) == ([], [])
        assert tr.process(frame, 100) == ([], [])  # same/older ts must not crash
        assert tr.process(frame, 50) == ([], [])
    finally:
        tr.close()


def test_handedness_labels_name_the_persons_real_hands(model):
    """woman_hands.jpg: her RIGHT arm is raised across her forehead (hand near
    the top), her LEFT hand reaches toward the camera (lower). In the mirrored
    selfie view the raised right hand must be labelled Right."""
    img = cv2.imread(str(_fetch("hand_landmarker/woman_hands.jpg")))
    rgb = cv2.cvtColor(cv2.flip(img, 1), cv2.COLOR_BGR2RGB)
    tr = HandTracker(model, num_hands=2)
    try:
        obs, _ = tr.process(rgb, 1)
    finally:
        tr.close()
    by_label = {o.label: o for o in obs}
    assert set(by_label) == {"Left", "Right"}
    assert by_label["Right"].pos[1] < by_label["Left"].pos[1]  # raised hand is higher
