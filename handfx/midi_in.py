"""Incoming MIDI: command bindings (e.g. MC8 Pro), host feedback, learn."""

from __future__ import annotations

from dataclasses import dataclass

from handfx.config import PARAMS, Binding, ParamConfig


@dataclass(frozen=True)
class InMsg:
    kind: str  # "cc" | "note_on" | "program_change" | other
    channel: int  # 1..16
    number: int
    value: int

    def describe(self) -> str:
        if self.kind == "cc":
            return f"CC{self.number}={self.value} ch{self.channel}"
        if self.kind == "note_on":
            return f"Note {self.number} vel {self.value} ch{self.channel}"
        if self.kind == "program_change":
            return f"PC{self.number} ch{self.channel}"
        return f"{self.kind} ch{self.channel}"


def from_mido(msg) -> InMsg | None:
    t = getattr(msg, "type", None)
    ch = getattr(msg, "channel", None)
    if ch is None:
        return None
    if t == "control_change":
        return InMsg("cc", ch + 1, msg.control, msg.value)
    if t == "note_on":
        return InMsg("note_on", ch + 1, msg.note, msg.velocity)
    if t == "program_change":
        return InMsg("program_change", ch + 1, msg.program, 0)
    return None


def binding_from_learn(action: str, m: InMsg) -> Binding | None:
    """Build a binding from the first usable message after pressing Learn.
    CC bindings match the exact value learned, so a footswitch that sends
    127 on press and 0 on release triggers once, not twice."""
    if m.kind == "note_on" and m.value == 0:
        return None
    if m.kind not in ("cc", "note_on", "program_change"):
        return None
    return Binding(
        action=action,
        kind=m.kind,
        channel=m.channel,
        number=m.number,
        value=m.value if m.kind == "cc" else -1,
    )


def match_action(bindings: list[Binding], m: InMsg) -> str | None:
    for b in bindings:
        if b.matches(m.kind, m.channel, m.number, m.value):
            return b.action
    return None


def match_feedback(params: dict[str, ParamConfig], m: InMsg) -> str | None:
    if m.kind != "cc":
        return None
    for p in PARAMS:
        pc = params[p]
        if pc.channel == m.channel and pc.cc == m.number:
            return p
    return None


class Debouncer:
    """Ignore the same action repeating within `window` seconds (switch bounce,
    or a controller that sends both a CC and a PC for one press)."""

    def __init__(self, window: float = 0.15):
        self.window = window
        self._last: dict[str, float] = {}

    def allow(self, action: str, t: float) -> bool:
        if t - self._last.get(action, -1e9) < self.window:
            return False
        self._last[action] = t
        return True
