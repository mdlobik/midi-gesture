"""Map phone capture timestamps onto the Mac clock.

Wi-Fi delivery jitter would distort the controller's speed estimates (stillness
during dwell, exit-stroke detection) if frames were stamped on arrival. The
phone stamps each frame at capture; we estimate the clock offset as the
*minimum* recent (arrival - capture), i.e. the least-delayed packet, which is
robust to queuing spikes.
"""

from __future__ import annotations

from collections import deque


class ClockMap:
    def __init__(self, window_s: float = 5.0):
        self.window_s = window_s
        self._samples: deque[tuple[float, float]] = deque()  # (arrival, offset)
        self._last_phone: float | None = None
        self._last_out: float | None = None

    def reset(self) -> None:
        self._samples.clear()
        self._last_phone = self._last_out = None

    def map(self, phone_s: float, arrival_s: float) -> float:
        # phone clock went backwards (page reload) or leapt: start over
        if self._last_phone is not None and not (0 <= phone_s - self._last_phone < 5.0):
            self.reset()
        self._last_phone = phone_s
        self._samples.append((arrival_s, arrival_s - phone_s))
        while self._samples and arrival_s - self._samples[0][0] > self.window_s:
            self._samples.popleft()
        offset = min(o for _, o in self._samples)
        t = min(phone_s + offset, arrival_s)
        if self._last_out is not None and t <= self._last_out:
            t = self._last_out + 1e-4  # strictly increasing for the controller
        self._last_out = t
        return t

    @property
    def latency_s(self) -> float:
        """Current one-way delay above the best observed (queuing), seconds."""
        if not self._samples:
            return 0.0
        return self._samples[-1][1] - min(o for _, o in self._samples)
