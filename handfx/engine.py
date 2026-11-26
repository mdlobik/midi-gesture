"""Worker loop: camera -> hand tracking -> controller -> MIDI. Qt-free so it
can run headless in tests. The UI talks to it only via `post()` and the
snapshot callback."""

from __future__ import annotations

import dataclasses
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from handfx.config import MODES, PARAMS, AppConfig, Area, Binding
from handfx.controller import Controller, State, Status
from handfx.mapping import cc_to_u, u_to_cc
from handfx.midi_in import Debouncer, InMsg, binding_from_learn, match_action, match_feedback
from handfx.midi_out import CCSender
from handfx.phone.protocol import Frame, status_message
from handfx.phone.timesync import ClockMap
from handfx.tracker import mirror_hands, observe

LEARN_SOLO_S = 2.0


@dataclass
class Snapshot:
    frame: np.ndarray | None
    draw: list
    status: Status
    ccs: dict[str, int]
    camera_msg: str = ""
    midi_msg: str = ""
    control_in: str = ""
    fps: float = 0.0
    log: list[str] = field(default_factory=list)
    midi_in: list[str] = field(default_factory=list)
    learned: Binding | None = None
    learning_action: str | None = None
    solo_param: str | None = None
    midi_sent: int = 0
    phone: dict | None = None  # phone link info (connected, fps, ...)
    area_update: Area | None = None  # zone redrawn on the phone
    aspect: float = 16 / 9
    source: str = "webcam"
    recording: dict | None = None  # {"path", "seconds"} while recording
    recording_saved: str | None = None  # path of a recording that just finished
    calibration: dict | None = None  # {"phase", "progress", "message", "result"}
    calibration_applied: object | None = None  # CalibrationResult just applied


class Engine:
    def __init__(
        self,
        cfg: AppConfig,
        camera_factory: Callable[[int, int, int], Any] | None = None,
        tracker_factory: Callable[[AppConfig], Any] | None = None,
        midi_factory: Callable[[Callable[[InMsg, str], None]], Any] | None = None,
        on_snapshot: Callable[[Snapshot], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cfg = cfg.copy()
        self._camera_factory = camera_factory
        self._tracker_factory = tracker_factory
        self._midi_factory = midi_factory
        self.on_snapshot = on_snapshot
        self.clock = clock
        self._cmds: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        baseline = self.cfg.baseline()
        start = {p: self.cfg.values.get(p, baseline[p]) for p in PARAMS}
        aspect = self.cfg.camera.width / max(1, self.cfg.camera.height)
        self.ctl = Controller(self.cfg.control, start, self.cfg.mode, aspect)
        self.midi = None
        self.sender = CCSender(self._send_cc, self.cfg.midi.max_rate_hz)
        self.debounce = Debouncer()
        self._prev_ccs = self._ccs()  # host is assumed to be where we left it; send nothing at start
        self._learning_action: str | None = None
        self._solo: tuple[str, float] | None = None
        self._log: list[str] = []
        self._midi_in_log: list[str] = []
        self._learned: Binding | None = None
        self.camera = None
        self.tracker = None
        self._camera_msg = ""
        self._camera_retry_at = 0.0
        self._camera_fail_since: float | None = None
        self._midi_poll_at = 0.0
        self._fps = 0.0
        self._last_frame_t: float | None = None
        # phone source
        self.phone = None  # PhoneLink (or test double): .broadcast(dict), .info()
        self._phone_q: queue.Queue = queue.Queue()
        self._clockmap = ClockMap()
        self._phone_cid: int | None = None
        self._last_update_t = -1e9
        self._area_update: Area | None = None
        self._last_broadcast = 0.0
        self._last_raw = None
        self.recorder = None
        self._recording_saved: str | None = None
        self.calibrator = None
        self._calib_applied = None
        self._fb_state: tuple | None = None  # (armed, live, mode) last reported to the controller
        self._fb_connects = 0
        self.status_sent: list[str] = []  # events sent to the controller (for UI/tests)

    # ------------------------------------------------------------ public API

    def post(self, kind: str, payload: Any = None) -> None:
        """Thread-safe command entry point (UI, MIDI callbacks, phone)."""
        self._cmds.put((kind, payload))

    def phone_frame(self, frame: Frame, arrival: float, client_id: int) -> None:
        """Thread-safe: a landmark frame from the phone (server thread)."""
        self._phone_q.put((frame, arrival, client_id))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="handfx-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._close_camera()
        if self.tracker is not None:
            try:
                self.tracker.close()
            except Exception:
                pass
        if self.midi is not None:
            self.midi.close()
        if self.phone is not None and hasattr(self.phone, "stop"):
            self.phone.stop()
        self._stop_recording()

    # ------------------------------------------------------------ loop

    def _run(self) -> None:
        self.open_midi()
        while not self._stop.is_set():
            self.step()

    def open_midi(self) -> None:
        if self._midi_factory is None:
            return
        try:
            self.midi = self._midi_factory(self._on_midi)
            self.midi.open(self.cfg.midi.out_name, self.cfg.midi.in_name)
            self.midi.set_control_input(self.cfg.midi.control_input)
        except Exception as exc:
            self.midi = None
            self._log.append(f"MIDI unavailable: {exc}")

    def step(self, frame: np.ndarray | None = None) -> Snapshot:
        """One iteration. `frame` may be injected by tests (RGB, mirrored)."""
        t = self.clock()
        self._drain(t)
        if self.midi is not None and t >= self._midi_poll_at:
            self._midi_poll_at = t + 2.0
            self.midi.poll(self.cfg.midi.control_input)
            if hasattr(self.midi, "poll_status_output"):
                self.midi.poll_status_output(self.cfg.midi.status_output)

        hands, draw = [], []
        self._last_raw = None
        if self.cfg.camera.source == "phone" and frame is None:
            if self.camera is not None:
                self._close_camera()
            t, hands, draw = self._phone_step(t)
        elif frame is None:
            frame = self._grab(t)
        if frame is not None:
            self._tick_fps(t)
            if self.tracker is None and self._tracker_factory is not None:
                try:
                    self.tracker = self._tracker_factory(self.cfg)
                except Exception as exc:
                    self._camera_msg = f"hand tracker failed: {exc}"
            if self.tracker is not None:
                if hasattr(self.tracker, "detect"):
                    raw, aspect = self.tracker.detect(frame, int(t * 1000))
                    hands, draw = observe(
                        raw, aspect, mirror=False, swap_handedness=self.cfg.camera.swap_handedness
                    )
                    self._last_raw = (raw, aspect)
                else:  # simple test doubles
                    hands, draw = self.tracker.process(
                        frame, int(t * 1000), self.cfg.camera.swap_handedness
                    )
        else:
            if self._camera_factory is not None:
                time.sleep(0.03)

        t = max(t, self._last_update_t + 1e-4)
        self._last_update_t = t
        if self.calibrator is not None and self.calibrator.active:
            self.calibrator.feed(t, hands)
        st = self.ctl.update(t, hands)
        if self.recorder is not None:
            raw, aspect = self._last_raw or ([], self.ctl.aspect)
            self.recorder.frame(t, raw, aspect)
            for e in st.events:
                self.recorder.event(t, e)
            if self.recorder.full:
                self._stop_recording()
        self._controller_feedback(st)
        for e in st.events:
            self._log.append(e)
            if e == "armed" and self.cfg.midi.send_on_arm:
                self._push_all(t)
        self._emit(t)

        snap = Snapshot(
            frame=frame,
            draw=draw,
            status=st,
            ccs=self._ccs(),
            camera_msg=self._camera_msg,
            midi_msg=self._midi_msg(),
            control_in=getattr(self.midi, "ctl_name", "") if self.midi else "",
            fps=self._fps,
            log=self._log,
            midi_in=self._midi_in_log,
            learned=self._learned,
            learning_action=self._learning_action,
            solo_param=self._solo[0] if self._solo else None,
            midi_sent=self.sender.sent_count,
            phone=self.phone.info() if self.phone is not None else None,
            area_update=self._area_update,
            aspect=self.ctl.aspect,
            source=self.cfg.camera.source,
            recording=(
                {"path": str(self.recorder.path), "seconds": self.recorder.duration}
                if self.recorder is not None
                else None
            ),
            recording_saved=self._recording_saved,
            calibration=self._calib_status(),
            calibration_applied=self._calib_applied,
        )
        self._recording_saved = None
        self._calib_applied = None
        self._log, self._midi_in_log, self._learned = [], [], None
        self._area_update = None
        if self.phone is not None:
            now = self.clock()
            if now - self._last_broadcast >= 1 / 40 or snap.log:
                self._last_broadcast = now
                self.phone.broadcast(status_message(snap, self.cfg))
        if self.on_snapshot is not None:
            self.on_snapshot(snap)
        return snap

    def _phone_step(self, t: float):
        """Take the next landmark frame from the phone (waits up to 100 ms so
        the loop runs at the phone's frame rate). Returns (t, hands, draw)."""
        try:
            item = self._phone_q.get(timeout=0.1 if self._thread is not None else 0)
        except queue.Empty:
            return t, [], []  # no frame: the controller's tracking-loss rules apply
        while self._phone_q.qsize() > 2:  # fell behind: skip to recent frames
            item = self._phone_q.get_nowait()
        frame, arrival, cid = item
        if cid != self._phone_cid:
            self._phone_cid = cid
            self._clockmap.reset()
        t = self._clockmap.map(frame.ts_ms / 1000.0, arrival)
        self._tick_fps(t)
        self.ctl.aspect = frame.aspect
        raw = mirror_hands(frame.hands)
        self._last_raw = (raw, frame.aspect)
        hands, draw = observe(
            raw, frame.aspect, mirror=False, swap_handedness=self.cfg.camera.swap_handedness
        )
        return t, hands, draw

    # ------------------------------------------------------------ helpers

    def _ccs(self) -> dict[str, int]:
        return {p: u_to_cc(self.ctl.values[p], self.cfg.params[p]) for p in PARAMS}

    def _emit(self, t: float) -> None:
        """Queue only values that changed since the last frame, then flush."""
        ccs = self._ccs()
        for p in PARAMS:
            if ccs[p] != self._prev_ccs.get(p):
                pc = self.cfg.params[p]
                self.sender.submit(pc.channel - 1, pc.cc, ccs[p])
        self._prev_ccs = ccs
        only = None
        if self._solo is not None:
            p, until = self._solo
            if t < until:
                pc = self.cfg.params[p]
                only = {(pc.channel - 1, pc.cc)}
            else:
                self._solo = None
        self.sender.flush(t, only)

    def _push_all(self, t: float) -> None:
        ccs = self._ccs()
        for p in PARAMS:
            pc = self.cfg.params[p]
            self.sender.submit(pc.channel - 1, pc.cc, ccs[p])
        self.sender.forget()
        self._prev_ccs = ccs

    def _send_cc(self, ch0: int, cc: int, val: int) -> None:
        if self.midi is None:
            raise RuntimeError("no MIDI output")
        self.midi.send_cc(ch0, cc, val)

    def _midi_msg(self) -> str:
        if self.midi is None:
            return "MIDI unavailable"
        parts = [x for x in (self.midi.out_error, self.midi.in_error, self.sender.error) if x]
        return "; ".join(parts)

    def _tick_fps(self, t: float) -> None:
        if self._last_frame_t is not None and t > self._last_frame_t:
            inst = 1.0 / (t - self._last_frame_t)
            self._fps = inst if self._fps == 0 else 0.9 * self._fps + 0.1 * inst
        self._last_frame_t = t

    # ------------------------------------------------------------ camera

    def _grab(self, t: float) -> np.ndarray | None:
        if self._camera_factory is None:
            return None
        if self.camera is None:
            if t < self._camera_retry_at:
                return None
            cam = self.cfg.camera
            try:
                self.camera = self._camera_factory(cam.index, cam.width, cam.height)
                self._camera_msg = ""
            except Exception as exc:
                self._camera_msg = str(exc)
                self._camera_retry_at = t + 2.0
                return None
        frame = self.camera.read_rgb_mirrored()
        if frame is None:
            if self._camera_fail_since is None:
                self._camera_fail_since = t
            elif t - self._camera_fail_since > 1.5:
                self._camera_msg = "camera stopped delivering frames - reopening"
                self._close_camera()
                self._camera_retry_at = t + 1.0
            return None
        self._camera_fail_since = None
        h, w = frame.shape[:2]
        self.ctl.aspect = w / h
        return frame

    def _close_camera(self) -> None:
        if self.camera is not None:
            try:
                self.camera.close()
            except Exception:
                pass
        self.camera = None
        self._camera_fail_since = None

    # ------------------------------------------------------------ commands

    def _on_midi(self, m: InMsg, source: str) -> None:
        self.post("midi_in", (m, source))

    def _drain(self, t: float) -> None:
        while True:
            try:
                kind, payload = self._cmds.get_nowait()
            except queue.Empty:
                return
            self._handle(t, kind, payload)

    def _handle(self, t: float, kind: str, payload: Any) -> None:
        ctl = self.ctl
        if kind == "arm":
            ctl.arm()
        elif kind == "disarm":
            ctl.disarm()
        elif kind == "toggle_arm":
            ctl.disarm() if ctl.armed else ctl.arm()
        elif kind == "mode" and payload in MODES:
            ctl.set_mode(payload)
        elif kind == "mode_next":
            ctl.next_mode()
        elif kind.startswith("mode_") and kind[5:] in MODES:
            ctl.set_mode(kind[5:])
        elif kind == "reset_baseline":
            ctl.reset_values(self.cfg.baseline())
        elif kind == "record_start" and self.recorder is None:
            from handfx.rehearsal import Recorder, new_recording_path

            path = payload or new_recording_path()
            self.recorder = Recorder(path, self._cfg_with_state(), t)
            self.recorder.event(t, "armed" if ctl.armed else "disarmed")
            self._log.append(f"recording rehearsal → {path}")
        elif kind == "status_test" and self.midi is not None and hasattr(self.midi, "send_status"):
            m = next((x for x in self.cfg.midi.status_messages if x.event == payload), None)
            if m is not None:
                ok = self.midi.send_status(m.kind, m.channel - 1, m.number, m.value)
                self._log.append(f"test '{payload}' → {'sent' if ok else 'no controller output connected'}")
        elif kind == "calibrate_start":
            from handfx.calibrate import Calibrator

            ctl.disarm()  # never live while calibrating
            self.calibrator = Calibrator(self._cfg_with_state(), t)
            self._log.append("calibration started")
        elif kind == "calibrate_cancel":
            if self.calibrator is not None:
                self._log.append("calibration closed")
            self.calibrator = None
        elif kind == "calibrate_apply":
            from handfx.calibrate import apply_result

            if self.calibrator is not None and self.calibrator.result is not None:
                apply_result(self.cfg, self.calibrator.result)
                ctl.configure(self.cfg.control)
                self._calib_applied = self.calibrator.result
                self._log.append("calibration applied")
            self.calibrator = None
        elif kind == "record_stop":
            self._stop_recording()
        elif kind == "set_area" and isinstance(payload, Area):
            self.cfg.control.area = payload
            ctl.configure(self.cfg.control)
            self._area_update = payload
            self._log.append("zone redrawn on phone")
        elif kind == "config":
            self._apply_config(payload)
        elif kind == "learn_out" and payload in PARAMS:
            self._learn_out(t, payload)
        elif kind == "learn_in":
            self._learning_action = payload
        elif kind == "cancel_learn":
            self._learning_action = None
        elif kind == "midi_in":
            self._handle_midi(t, *payload)

    def _controller_feedback(self, st) -> None:
        """Tell the foot controller (e.g. MC8 LEDs) about state changes."""
        midi = self.midi
        if midi is None or not hasattr(midi, "send_status"):
            return
        cur = (st.state != State.DISARMED, st.state == State.ENGAGED, st.mode)
        reconnected = getattr(midi, "status_connects", 0) != self._fb_connects
        if reconnected:  # controller (re)plugged: bring its LEDs in line
            self._fb_connects = getattr(midi, "status_connects", 0)
            self._fb_state = None
        prev = self._fb_state
        if prev == cur:
            return
        events = []
        if prev is None or prev[0] != cur[0]:
            events.append("armed" if cur[0] else "disarmed")
        if prev is None or prev[1] != cur[1]:
            if cur[1]:
                events.append("live")
            elif prev is not None or reconnected:
                events.append("released")
        if prev is None or prev[2] != cur[2]:
            events.append(f"mode_{cur[2]}")
        self._fb_state = cur
        for e in events:
            self._send_status_event(e)

    def _send_status_event(self, event: str) -> None:
        for m in self.cfg.midi.status_messages:
            if m.event == event and m.enabled:
                if self.midi.send_status(m.kind, m.channel - 1, m.number, m.value):
                    self.status_sent.append(event)

    def _calib_status(self) -> dict | None:
        if self.calibrator is None:
            return None
        st = self.calibrator.status()
        st["result"] = self.calibrator.result
        st["summary"] = self.calibrator.result.describe() if self.calibrator.result else ""
        return st

    def _cfg_with_state(self) -> AppConfig:
        c = self.cfg.copy()
        c.mode = self.ctl.mode
        return c

    def _stop_recording(self) -> None:
        if self.recorder is None:
            return
        self.recorder.close()
        self._recording_saved = str(self.recorder.path)
        self._log.append(f"recording saved ({self.recorder.duration:.0f} s): {self.recorder.path.name}")
        self.recorder = None

    def _apply_config(self, cfg: AppConfig) -> None:
        old = self.cfg
        self.cfg = cfg.copy()
        self.ctl.configure(self.cfg.control)
        self.sender.max_rate_hz = self.cfg.midi.max_rate_hz
        cam_changed = (old.camera.index, old.camera.width, old.camera.height) != (
            cfg.camera.index,
            cfg.camera.width,
            cfg.camera.height,
        )
        if cam_changed:
            self._close_camera()
            self._camera_retry_at = 0.0
        trk = ("num_hands", "min_detection_conf", "min_tracking_conf")
        if any(getattr(old.camera, k) != getattr(cfg.camera, k) for k in trk):
            if self.tracker is not None:
                self.tracker.close()
            self.tracker = None
        if self.midi is not None and old.midi.control_input != cfg.midi.control_input:
            self.midi.set_control_input(cfg.midi.control_input)
        if self.midi is not None and hasattr(self.midi, "poll_status_output"):
            if old.midi.status_output != cfg.midi.status_output:
                self.midi.poll_status_output(cfg.midi.status_output)
        if [dataclasses.astuple(m) for m in old.midi.status_messages] != [
            dataclasses.astuple(m) for m in cfg.midi.status_messages
        ]:
            self._fb_state = None  # re-send current state with the new messages
        # Mapping/assignment changes alter CCs without any motion: don't send
        # them now (that would jump the host). They go out on the next move.
        self._prev_ccs = self._ccs()
        if any(
            (old.params[p].channel, old.params[p].cc) != (cfg.params[p].channel, cfg.params[p].cc)
            for p in PARAMS
        ):
            self.sender = CCSender(self._send_cc, self.cfg.midi.max_rate_hz)

    def _learn_out(self, t: float, p: str) -> None:
        """Send only this parameter's CC (current value, nudged and restored),
        and mute the other three for a moment so host MIDI-learn sees one CC."""
        pc = self.cfg.params[p]
        v = u_to_cc(self.ctl.values[p], pc)
        nudge = v - 1 if v > 0 else v + 1
        for val in (v, nudge, v):
            self.sender.send_now(pc.channel - 1, pc.cc, val, t)
        self._solo = (p, t + LEARN_SOLO_S)
        self._log.append(f"MIDI learn: sent CC{pc.cc} ch{pc.channel} ({p})")

    def _handle_midi(self, t: float, m: InMsg, source: str) -> None:
        self._midi_in_log.append(f"{source}: {m.describe()}")
        if self._learning_action is not None:
            b = binding_from_learn(self._learning_action, m)
            if b is not None:
                self.cfg.midi.bindings = [
                    x for x in self.cfg.midi.bindings if x.action != b.action
                ] + [b]
                self._learned = b
                self._learning_action = None
            return
        action = match_action(self.cfg.midi.bindings, m)
        if action is not None:
            if self.debounce.allow(action, t):
                self._log.append(f"MIDI {m.describe()} -> {action}")
                self._handle(t, action, None)
            return
        if self.cfg.midi.feedback_enabled:
            p = match_feedback(self.cfg.params, m)
            if p is not None and self.ctl.state != State.ENGAGED:
                pc = self.cfg.params[p]
                if self.ctl.set_external(p, cc_to_u(m.value, pc)):
                    self.sender.note_external(pc.channel - 1, pc.cc, m.value)
                    self._prev_ccs[p] = u_to_cc(self.ctl.values[p], pc)
