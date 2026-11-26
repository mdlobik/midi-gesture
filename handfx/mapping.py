"""Normalized gesture position <-> MIDI CC value, per parameter range and curve."""

from __future__ import annotations

from handfx.config import ParamConfig


def clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def u_to_cc(u: float, p: ParamConfig) -> int:
    shaped = clamp01(u) ** p.curve
    return int(round(p.lo + (p.hi - p.lo) * shaped))


def cc_to_u(cc: int, p: ParamConfig) -> float:
    """Inverse of u_to_cc. Values outside lo..hi clamp to the range ends."""
    if p.hi == p.lo:
        return 0.0
    f = clamp01((cc - p.lo) / (p.hi - p.lo))
    return f ** (1.0 / p.curve)
