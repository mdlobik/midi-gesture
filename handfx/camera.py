"""Camera capture via OpenCV (AVFoundation on macOS)."""

from __future__ import annotations

import sys

import numpy as np


class Camera:
    def __init__(self, index: int, width: int, height: int):
        import cv2

        self._cv2 = cv2
        api = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
        self.cap = cv2.VideoCapture(index, api)
        if not self.cap.isOpened():
            raise RuntimeError(
                f"camera {index} could not be opened (on macOS: allow camera access for "
                "the app that launched HandFX in System Settings > Privacy & Security > Camera)"
            )
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)

    def read_rgb_mirrored(self) -> np.ndarray | None:
        ok, frame = self.cap.read()
        if not ok or frame is None:
            return None
        frame = self._cv2.flip(frame, 1)
        return self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)

    def close(self) -> None:
        self.cap.release()
