"""Rate-limited, de-duplicated CC output."""

from __future__ import annotations

from typing import Callable

# (status_channel_0_15, cc, value) -> None
SendFn = Callable[[int, int, int], None]


class CCSender:
    """Keeps a desired value per (channel, cc). `flush()` sends only values
    that differ from what was last sent, at most `max_rate_hz` per CC, and
    always delivers the final value once motion stops (trailing send)."""

    def __init__(self, send: SendFn, max_rate_hz: float = 50.0, max_total_per_s: float = 500.0):
        self._send = send
        self.max_rate_hz = max_rate_hz
        self.max_total_per_s = max_total_per_s
        self._desired: dict[tuple[int, int], int] = {}
        self._sent: dict[tuple[int, int], int] = {}
        self._last_t: dict[tuple[int, int], float] = {}
        self._tokens = max_total_per_s / 10
        self._token_t: float | None = None
        self.sent_count = 0
        self.error: str | None = None

    def submit(self, channel: int, cc: int, value: int) -> None:
        self._desired[(channel, cc)] = max(0, min(127, int(value)))

    def note_external(self, channel: int, cc: int, value: int) -> None:
        """The host already has this value; don't echo it back."""
        key = (channel, cc)
        self._desired[key] = self._sent[key] = max(0, min(127, int(value)))

    def forget(self) -> None:
        """Clear the sent-cache so the next flush re-sends every desired value."""
        self._sent.clear()

    def pending(self) -> dict[tuple[int, int], int]:
        return {k: v for k, v in self._desired.items() if self._sent.get(k) != v}

    def send_now(self, channel: int, cc: int, value: int, t: float) -> None:
        """Bypass rate limit and de-dup (used by MIDI Learn)."""
        key = (channel, cc)
        self._raw(key, value, t)
        self._desired[key] = value

    def flush(self, t: float, only: set[tuple[int, int]] | None = None) -> int:
        if self._token_t is None:
            self._token_t = t
        self._tokens = min(
            self.max_total_per_s / 10,
            self._tokens + (t - self._token_t) * self.max_total_per_s,
        )
        self._token_t = t
        min_dt = 1.0 / self.max_rate_hz
        n = 0
        for key, val in self._desired.items():
            if only is not None and key not in only:
                continue
            if self._sent.get(key) == val:
                continue
            if t - self._last_t.get(key, -1e9) < min_dt - 1e-9:
                continue
            if self._tokens < 1:
                break
            self._raw(key, val, t)
            self._tokens -= 1
            n += 1
        return n

    def _raw(self, key: tuple[int, int], val: int, t: float) -> None:
        ch, cc = key
        try:
            self._send(ch, cc, val)
            self.error = None
        except Exception as exc:  # port vanished etc.; keep running, report it
            self.error = str(exc)
            return
        self._sent[key] = val
        self._last_t[key] = t
        self.sent_count += 1
