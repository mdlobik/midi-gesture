"""One Euro filter (Casiez et al. 2012): low lag when moving, smooth when still."""

from __future__ import annotations

import math


class OneEuro:
    def __init__(self, min_cutoff: float = 1.5, beta: float = 0.4, d_cutoff: float = 1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.reset()

    def reset(self) -> None:
        self._x: float | None = None
        self._dx = 0.0
        self._t: float | None = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-6))
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, t: float, x: float) -> float:
        if self._x is None or self._t is None or t <= self._t:
            self._x, self._t, self._dx = x, t, 0.0
            return x
        dt = t - self._t
        self._t = t
        dx = (x - self._x) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        self._dx = a_d * dx + (1 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * abs(self._dx)
        a = self._alpha(cutoff, dt)
        self._x = a * x + (1 - a) * self._x
        return self._x


class OneEuro2D:
    def __init__(self, min_cutoff: float = 1.5, beta: float = 0.4):
        self.fx = OneEuro(min_cutoff, beta)
        self.fy = OneEuro(min_cutoff, beta)

    def configure(self, min_cutoff: float, beta: float) -> None:
        for f in (self.fx, self.fy):
            f.min_cutoff, f.beta = min_cutoff, beta

    def reset(self) -> None:
        self.fx.reset()
        self.fy.reset()

    def __call__(self, t: float, p: tuple[float, float]) -> tuple[float, float]:
        return (self.fx(t, p[0]), self.fy(t, p[1]))
