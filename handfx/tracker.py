"""MediaPipe Hand Landmarker wrapper. Frames stay in-process; nothing is uploaded."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from handfx.controller import HandObs
from handfx.handshape import count_extended, hand_size, palm_center

Landmarks = list[tuple[float, float, float]]


class HandTracker:
    def __init__(
        self,
        model_path: Path,
        num_hands: int = 2,
        min_detection_conf: float = 0.6,
        min_tracking_conf: float = 0.5,
    ):
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        opts = vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=num_hands,
            min_hand_detection_confidence=min_detection_conf,
            min_hand_presence_confidence=min_tracking_conf,
            min_tracking_confidence=min_tracking_conf,
        )
        self._lm = vision.HandLandmarker.create_from_options(opts)
        self._last_ts = -1

    def close(self) -> None:
        self._lm.close()

    def detect(self, rgb_mirrored: np.ndarray, t_ms: int) -> tuple[list[RawHand], float]:
        """`rgb_mirrored` is the selfie-view frame shown on screen. MediaPipe's
        handedness labels are only correct on the *unmirrored* camera image
        ("passing a horizontally mirrored image will invert these outputs"),
        so detection runs on the unmirrored frame and x is mirrored afterwards.
        Returns raw hands in mirrored-view coordinates plus the frame aspect."""
        ts = max(int(t_ms), self._last_ts + 1)  # VIDEO mode needs increasing timestamps
        self._last_ts = ts
        raw = np.ascontiguousarray(rgb_mirrored[:, ::-1])
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=raw)
        res = self._lm.detect_for_video(img, ts)
        h, w = raw.shape[:2]
        hands = []
        for i, lms in enumerate(res.hand_landmarks):
            cat = res.handedness[i][0] if i < len(res.handedness) and res.handedness[i] else None
            world = res.hand_world_landmarks[i] if i < len(res.hand_world_landmarks) else lms
            hands.append(
                (
                    cat.category_name if cat else "?",
                    cat.score if cat else 0.0,
                    [(p.x, p.y, p.z) for p in lms],
                    [(p.x, p.y, p.z) for p in world],
                )
            )
        return mirror_hands(hands), w / h

    def process(
        self, rgb_mirrored: np.ndarray, t_ms: int, swap_handedness: bool = False
    ) -> tuple[list[HandObs], list[tuple[str, Landmarks]]]:
        raw, aspect = self.detect(rgb_mirrored, t_ms)
        return observe(raw, aspect, mirror=False, swap_handedness=swap_handedness)


RawHand = tuple[str, float, Landmarks, Landmarks]  # label, score, image lm, world lm


def mirror_hands(hands: list[RawHand]) -> list[RawHand]:
    """Unmirrored camera coordinates -> mirrored selfie-view coordinates."""
    return [(lbl, sc, [(1.0 - x, y, z) for x, y, z in pts], world) for lbl, sc, pts, world in hands]


def observe(
    hands: list[tuple[str, float, Landmarks, Landmarks]],
    aspect: float,
    mirror: bool,
    swap_handedness: bool = False,
) -> tuple[list[HandObs], list[tuple[str, Landmarks]]]:
    """Turn raw detections (label, score, image landmarks, world landmarks) into
    controller observations + drawable landmarks in mirrored-view coordinates.
    Shared by the Mac webcam path and the phone path."""
    obs: list[HandObs] = []
    draw: list[tuple[str, Landmarks]] = []
    for i, (label, score, pts, world) in enumerate(hands):
        if swap_handedness and label in ("Left", "Right"):
            label = "Left" if label == "Right" else "Right"
        if mirror:
            pts = [(1.0 - x, y, z) for x, y, z in pts]
        obs.append(
            HandObs(
                label=label,
                pos=palm_center(pts),
                size=hand_size(pts, aspect),
                digits=count_extended(world),
                score=score,
                idx=i,
            )
        )
        draw.append((label, pts))
    return obs, draw
