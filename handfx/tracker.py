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

    def process(
        self, rgb_mirrored: np.ndarray, t_ms: int, swap_handedness: bool = False
    ) -> tuple[list[HandObs], list[tuple[str, Landmarks]]]:
        """`rgb_mirrored` must already be flipped horizontally (selfie view):
        MediaPipe's handedness labels assume mirrored input, so the labels then
        name the person's real hand."""
        ts = max(int(t_ms), self._last_ts + 1)  # VIDEO mode needs increasing timestamps
        self._last_ts = ts
        h, w = rgb_mirrored.shape[:2]
        img = self._mp.Image(
            image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb_mirrored)
        )
        res = self._lm.detect_for_video(img, ts)
        obs: list[HandObs] = []
        draw: list[tuple[str, Landmarks]] = []
        for i, lms in enumerate(res.hand_landmarks):
            cat = res.handedness[i][0] if i < len(res.handedness) and res.handedness[i] else None
            label = cat.category_name if cat else "?"
            if swap_handedness and label in ("Left", "Right"):
                label = "Left" if label == "Right" else "Right"
            pts = [(p.x, p.y, p.z) for p in lms]
            world = (
                [(p.x, p.y, p.z) for p in res.hand_world_landmarks[i]]
                if i < len(res.hand_world_landmarks)
                else pts
            )
            obs.append(
                HandObs(
                    label=label,
                    pos=palm_center(pts),
                    size=hand_size(pts, w / h),
                    digits=count_extended(world),
                    score=cat.score if cat else 0.0,
                    idx=i,
                )
            )
            draw.append((label, pts))
        return obs, draw
