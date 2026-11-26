"""MIDI ports (mido + python-rtmidi -> CoreMIDI on macOS)."""

from __future__ import annotations

import sys
import threading
from typing import Callable

from handfx.midi_in import InMsg, from_mido

OnMessage = Callable[[InMsg, str], None]


class MidiIO:
    """Virtual output (to the host), virtual input (host feedback / commands)
    and an optional hardware control input such as the MC8 Pro."""

    def __init__(self, on_message: OnMessage):
        import mido

        self._mido = mido
        self._on_message = on_message
        self._lock = threading.Lock()
        self.out = None
        self.vin = None
        self.ctl = None
        self.ctl_name = ""
        self.status_out = None
        self.status_name = ""
        self.status_connects = 0  # increments each time the status output (re)opens
        self.out_error: str | None = None
        self.in_error: str | None = None
        self._own_names: tuple[str, ...] = ()

    # -------------------------------------------------------------- ports

    def open(self, out_name: str, in_name: str) -> None:
        self._own_names = (out_name, in_name)
        try:
            self.out = self._mido.open_output(out_name, virtual=True, client_name="HandFX")
            self.out_error = None
        except Exception as exc:
            self.out = None
            self.out_error = f"cannot create virtual MIDI output '{out_name}': {exc}"
        try:
            self.vin = self._mido.open_input(
                in_name,
                virtual=True,
                client_name="HandFX",
                callback=lambda m: self._cb(m, in_name),
            )
            self.in_error = None
        except Exception as exc:
            self.vin = None
            self.in_error = f"cannot create virtual MIDI input '{in_name}': {exc}"

    def list_inputs(self) -> list[str]:
        try:
            names = self._mido.get_input_names()
        except Exception:
            return []
        # never offer our own virtual ports (would loop our output back in)
        return [n for n in names if not any(n.startswith(o) for o in self._own_names if o)]

    def set_control_input(self, name: str) -> None:
        with self._lock:
            if self.ctl is not None and self.ctl_name == name:
                return
            self._close_ctl()
            self.ctl_name = ""
            if not name:
                return
            match = self._find(name)
            if match is None:
                return
            try:
                self.ctl = self._mido.open_input(match, callback=lambda m: self._cb(m, match))
                self.ctl_name = match
            except Exception as exc:
                print(f"[handfx] cannot open MIDI input {match}: {exc}", file=sys.stderr)
                self.ctl = None

    def poll(self, wanted: str) -> None:
        """Reconnect the control input if it was unplugged and plugged back."""
        if not wanted:
            if self.ctl is not None:
                with self._lock:
                    self._close_ctl()
            return
        present = self._find(wanted)
        if self.ctl is not None and present is None:
            with self._lock:
                self._close_ctl()
        if self.ctl is None and present is not None:
            self.set_control_input(wanted)

    def _find(self, name: str) -> str | None:
        names = self.list_inputs()
        if name in names:
            return name
        for n in names:  # tolerate suffixes like " Port 1" or index changes
            if n.startswith(name) or name.startswith(n):
                return n
        return None

    def _close_ctl(self) -> None:
        if self.ctl is not None:
            try:
                self.ctl.close()
            except Exception:
                pass
        self.ctl = None
        self.ctl_name = ""
        self.status_out = None
        self.status_name = ""
        self.status_connects = 0  # increments each time the status output (re)opens

    def _cb(self, msg, source: str) -> None:
        m = from_mido(msg)
        if m is not None:
            self._on_message(m, source)

    # -------------------------------------------------------------- status output

    def list_outputs(self) -> list[str]:
        try:
            names = self._mido.get_output_names()
        except Exception:
            return []
        return [n for n in names if not any(n.startswith(o) for o in self._own_names if o)]

    def _find_out(self, name: str) -> str | None:
        names = self.list_outputs()
        if name in names:
            return name
        for n in names:
            if n.startswith(name) or name.startswith(n):
                return n
        return None

    def poll_status_output(self, wanted: str) -> None:
        """Open / reconnect / close the controller feedback output."""
        with self._lock:
            present = self._find_out(wanted) if wanted else None
            if self.status_out is not None and (present is None or present != self.status_name):
                try:
                    self.status_out.close()
                except Exception:
                    pass
                self.status_out, self.status_name = None, ""
            if self.status_out is None and present is not None:
                try:
                    self.status_out = self._mido.open_output(present)
                    self.status_name = present
                    self.status_connects += 1
                except Exception as exc:
                    print(f"[handfx] cannot open MIDI output {present}: {exc}", file=sys.stderr)

    def send_status(self, kind: str, channel0: int, number: int, value: int) -> bool:
        if self.status_out is None:
            return False
        if kind == "cc":
            msg = self._mido.Message("control_change", channel=channel0, control=number, value=value)
        elif kind == "note_on":
            msg = self._mido.Message("note_on", channel=channel0, note=number, velocity=value)
        else:
            msg = self._mido.Message("program_change", channel=channel0, program=number)
        try:
            self.status_out.send(msg)
            return True
        except Exception:
            return False

    # -------------------------------------------------------------- output

    def send_cc(self, channel0: int, cc: int, value: int) -> None:
        if self.out is None:
            raise RuntimeError(self.out_error or "MIDI output not open")
        self.out.send(
            self._mido.Message("control_change", channel=channel0, control=cc, value=value)
        )

    def close(self) -> None:
        for p in (self.out, self.vin):
            try:
                if p is not None:
                    p.close()
            except Exception:
                pass
        with self._lock:
            self._close_ctl()
            if self.status_out is not None:
                try:
                    self.status_out.close()
                except Exception:
                    pass
                self.status_out = None
