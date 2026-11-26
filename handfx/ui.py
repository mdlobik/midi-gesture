"""PySide6 user interface."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from handfx import config as config_mod
from handfx.config import (
    ACTION_LABELS,
    ACTIONS,
    MODE_AXES,
    MODE_LABELS,
    MODES,
    PARAM_LABELS,
    PARAMS,
    AppConfig,
    Area,
)
from handfx.controller import State
from handfx.engine import Engine, Snapshot

HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)  # fmt: skip

COL = {
    State.DISARMED: QColor(130, 130, 130),
    State.IDLE: QColor(70, 200, 120),
    State.DWELL: QColor(255, 180, 0),
    State.ENGAGED: QColor(255, 60, 60),
}
BANNER = {
    State.DISARMED: ("DISARMED — gestures cannot change audio", "#3a3a3a", "#cfcfcf"),
    State.IDLE: ("ARMED — hold an open hand still in the zone to engage", "#16432a", "#b9f5cf"),
    State.DWELL: ("ENGAGING… keep the open hand still", "#6b4b00", "#ffe39a"),
    State.ENGAGED: ("● LIVE — your hand is controlling audio", "#b3131b", "#ffffff"),
}


def camera_names() -> list[str]:
    """Best-effort camera names on macOS (order may not match OpenCV indices)."""
    if sys.platform != "darwin":
        return []
    try:
        out = subprocess.run(
            ["system_profiler", "SPCameraDataType", "-json"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        return [c.get("_name", "?") for c in json.loads(out).get("SPCameraDataType", [])]
    except Exception:
        return []


# ---------------------------------------------------------------- bridge


class SnapshotBridge(QObject):
    """Delivers the newest engine snapshot to the UI thread without letting
    frames pile up; log lines from skipped snapshots are kept."""

    ready = Signal()

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._snap: Snapshot | None = None
        self._log: list[str] = []
        self._midi: list[str] = []
        self._learned = []
        self._pending = False

    def push(self, snap: Snapshot) -> None:
        with self._lock:
            self._snap = snap
            self._log += snap.log
            self._midi += snap.midi_in
            if snap.learned is not None:
                self._learned.append(snap.learned)
            emit = not self._pending
            self._pending = True
        if emit:
            self.ready.emit()

    def take(self):
        with self._lock:
            out = (self._snap, self._log, self._midi, self._learned)
            self._log, self._midi, self._learned = [], [], []
            self._pending = False
            return out


# ---------------------------------------------------------------- video view


class VideoView(QWidget):
    area_drawn = Signal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 270)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.snap: Snapshot | None = None
        self.cfg: AppConfig | None = None
        self.edit_area = False
        self._img: QImage | None = None
        self._drag: QPointF | None = None
        self._drag_now: QPointF | None = None

    def show_snapshot(self, snap: Snapshot, cfg: AppConfig) -> None:
        self.snap, self.cfg = snap, cfg
        f = snap.frame
        if f is not None:
            h, w = f.shape[:2]
            self._img = QImage(f.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        self.update()

    def _img_rect(self) -> QRectF:
        if self._img is None:
            iw, ih = 16, 9
        else:
            iw, ih = self._img.width(), self._img.height()
        s = min(self.width() / iw, self.height() / ih)
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _pt(self, r: QRectF, x: float, y: float) -> QPointF:
        return QPointF(r.x() + x * r.width(), r.y() + y * r.height())

    def _norm(self, p: QPointF) -> tuple[float, float]:
        r = self._img_rect()
        return (
            min(1.0, max(0.0, (p.x() - r.x()) / r.width())),
            min(1.0, max(0.0, (p.y() - r.y()) / r.height())),
        )

    def mousePressEvent(self, e):
        if self.edit_area:
            self._drag = self._drag_now = e.position()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self._drag_now = e.position()
            self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            (x0, y0), (x1, y1) = self._norm(self._drag), self._norm(e.position())
            self._drag = self._drag_now = None
            if abs(x1 - x0) > 0.05 and abs(y1 - y0) > 0.05:
                self.area_drawn.emit(Area(x0, y0, x1, y1).normalized())
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(12, 12, 12))
        r = self._img_rect()
        snap, cfg = self.snap, self.cfg
        if self._img is not None:
            p.drawImage(r, self._img)
        if snap is None or cfg is None:
            p.setPen(QColor(200, 200, 200))
            p.drawText(self.rect(), Qt.AlignCenter, "Starting camera…")
            return
        st = snap.status
        c = cfg.control
        a = c.area
        col = COL[st.state]

        # hysteresis band + exit line
        band = QRectF(self._pt(r, a.x0, a.y1), self._pt(r, a.x1, min(1.0, a.y1 + c.exit_margin)))
        p.fillRect(band, QColor(col.red(), col.green(), col.blue(), 40))
        pen = QPen(col, 1, Qt.DashLine)
        p.setPen(pen)
        ey = min(1.0, a.y1 + c.exit_margin)
        p.drawLine(self._pt(r, a.x0, ey), self._pt(r, a.x1, ey))
        p.setFont(QFont("Helvetica", 10))
        p.drawText(self._pt(r, a.x0, ey) + QPointF(4, 14), "lower below this line to release")

        # activation area
        area_rect = QRectF(self._pt(r, a.x0, a.y0), self._pt(r, a.x1, a.y1))
        if st.state == State.ENGAGED:
            p.fillRect(area_rect, QColor(255, 40, 40, 45))
            p.setPen(QPen(col, 3))
            sm = c.side_margin
            p.setPen(QPen(col, 1, Qt.DotLine))
            p.drawRect(
                QRectF(
                    self._pt(r, a.x0 - sm, a.y0 - sm),
                    self._pt(r, a.x1 + sm, ey),
                )
            )
            p.setPen(QPen(col, 3))
        else:
            p.setPen(QPen(col, 2, Qt.DashLine if st.state == State.DISARMED else Qt.SolidLine))
        p.drawRect(area_rect)
        p.setFont(QFont("Helvetica", 11, QFont.Bold))
        p.drawText(area_rect.bottomLeft() + QPointF(6, -8), f"{c.hand.upper()} HAND ZONE")

        # hands
        for i, (label, pts) in enumerate(snap.draw):
            selected = st.selected == i
            hc = QColor(0, 230, 255) if selected else QColor(150, 150, 150, 150)
            p.setPen(QPen(hc, 3 if selected else 1))
            for i0, i1 in HAND_CONNECTIONS:
                p.drawLine(
                    self._pt(r, pts[i0][0], pts[i0][1]), self._pt(r, pts[i1][0], pts[i1][1])
                )
            p.setFont(QFont("Helvetica", 10))
            p.drawText(self._pt(r, pts[0][0], pts[0][1]) + QPointF(6, 14), label)

        # palm, dwell ring, anchor
        if st.pos is not None:
            pc = self._pt(r, *st.pos)
            if st.anchor is not None:
                ac = self._pt(r, *st.anchor)
                p.setPen(QPen(QColor(255, 255, 255), 2))
                p.drawLine(ac - QPointF(10, 0), ac + QPointF(10, 0))
                p.drawLine(ac - QPointF(0, 10), ac + QPointF(0, 10))
                p.setPen(QPen(QColor(255, 255, 255, 160), 1, Qt.DashLine))
                p.drawLine(ac, pc)
            p.setPen(QPen(col, 2))
            p.setBrush(QBrush(col))
            p.drawEllipse(pc, 6, 6)
            p.setBrush(Qt.NoBrush)
            if st.state == State.DWELL:
                p.setPen(QPen(col, 5))
                p.drawArc(QRectF(pc.x() - 26, pc.y() - 26, 52, 52), 90 * 16, int(-st.dwell * 360 * 16))

        # edit-area drag preview
        if self._drag is not None and self._drag_now is not None:
            p.setPen(QPen(QColor(255, 255, 255), 2, Qt.DashLine))
            p.drawRect(QRectF(self._drag, self._drag_now).normalized())
        if self.edit_area:
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Helvetica", 12, QFont.Bold))
            p.drawText(r.adjusted(8, 8, -8, -8), Qt.AlignBottom | Qt.AlignLeft, "Drag to draw the activation zone")

        # status text
        p.setFont(QFont("Helvetica", 16, QFont.Bold))
        p.setPen(col)
        txt = {State.DISARMED: "DISARMED", State.IDLE: "ARMED", State.DWELL: "ENGAGING", State.ENGAGED: "LIVE"}[st.state]
        if st.state == State.ENGAGED and st.holding:
            txt += " (hand lost — holding)"
        elif st.state == State.ENGAGED and st.in_band:
            txt += " (frozen — release band)"
        elif st.latched and st.state == State.IDLE:
            txt += " (lower or close hand first)"
        fm = p.fontMetrics()
        pill = QRectF(r.x() + 8, r.y() + 8, fm.horizontalAdvance(txt) + 20, fm.height() + 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 190))
        p.drawRoundedRect(pill, 6, 6)
        p.setBrush(Qt.NoBrush)
        p.setPen(col)
        p.drawText(pill, Qt.AlignCenter, txt)
        p.setFont(QFont("Helvetica", 10))
        p.setPen(QColor(220, 220, 220))
        p.drawText(r.adjusted(0, 8, -10, 0), Qt.AlignTop | Qt.AlignRight, f"{snap.fps:4.0f} fps  •  processed locally")
        if snap.camera_msg:
            p.setPen(QColor(255, 120, 120))
            p.setFont(QFont("Helvetica", 13, QFont.Bold))
            p.drawText(self.rect().adjusted(20, 0, -20, 0), Qt.AlignCenter | Qt.TextWordWrap, snap.camera_msg)


# ---------------------------------------------------------------- value meter


class ValueMeter(QWidget):
    def __init__(self, param: str):
        super().__init__()
        self.param = param
        self.cc_val = 0
        self.cc_num = 0
        self.ch = 1
        self.axis = ""
        self.live = False
        self.setMinimumHeight(34)

    def set(self, cc_val: int, cc_num: int, ch: int, axis: str, live: bool) -> None:
        if (cc_val, cc_num, ch, axis, live) != (self.cc_val, self.cc_num, self.ch, self.axis, self.live):
            self.cc_val, self.cc_num, self.ch, self.axis, self.live = cc_val, cc_num, ch, axis, live
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.fillRect(r, QColor(30, 30, 30))
        active = self.live and self.axis
        fill = QColor(255, 70, 70) if active else QColor(70, 140, 220) if self.axis else QColor(90, 90, 90)
        w = r.width() * self.cc_val / 127
        p.fillRect(QRectF(r.x(), r.y(), w, r.height()), fill)
        p.setPen(QColor(255, 255, 255))
        p.setFont(QFont("Helvetica", 11, QFont.Bold))
        tag = f"  [{self.axis.upper()}]" if self.axis else ""
        p.drawText(r.adjusted(8, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, f"{PARAM_LABELS[self.param]}{tag}")
        p.drawText(r.adjusted(0, 0, -8, 0), Qt.AlignVCenter | Qt.AlignRight, f"CC{self.cc_num} ch{self.ch}   {self.cc_val:3d}")


# ---------------------------------------------------------------- main window


class MainWindow(QMainWindow):
    def __init__(self, cfg: AppConfig, engine_factory: Callable[[AppConfig, Callable], Engine], save_path=None):
        super().__init__()
        self.setWindowTitle("HandFX — hand-tracking MIDI effects controller")
        self.cfg = cfg
        self.save_path = save_path
        self.bridge = SnapshotBridge()
        self.bridge.ready.connect(self._on_snapshot)
        self.engine = engine_factory(cfg, self.bridge.push)
        self._last_snap: Snapshot | None = None
        self._learning: str | None = None
        self._syncing = False
        self._bound: list = []

        self._save_timer = QTimer(self, singleShot=True, interval=800)
        self._save_timer.timeout.connect(self.save)

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        self.banner = QLabel()
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setFont(QFont("Helvetica", 18, QFont.Bold))
        self.banner.setMinimumHeight(48)
        outer.addWidget(self.banner)

        row = QHBoxLayout()
        outer.addLayout(row, 1)
        self.video = VideoView()
        self.video.area_drawn.connect(self._on_area_drawn)
        row.addWidget(self.video, 3)

        side = QVBoxLayout()
        row.addLayout(side, 2)

        # arm + mode
        self.arm_btn = QPushButton()
        self.arm_btn.setMinimumHeight(48)
        self.arm_btn.setFont(QFont("Helvetica", 15, QFont.Bold))
        self.arm_btn.clicked.connect(lambda: self.engine.post("toggle_arm"))
        side.addWidget(self.arm_btn)

        modes = QHBoxLayout()
        self.mode_btns = {}
        for i, m in enumerate(MODES):
            b = QPushButton(f"{i + 1} · {MODE_LABELS[m]}")
            b.setCheckable(True)
            b.setMinimumHeight(36)
            b.setStyleSheet("QPushButton:checked{background:#2b5d9e;color:white;font-weight:bold}")
            b.clicked.connect(lambda _=False, m=m: self.engine.post("mode", m))
            modes.addWidget(b)
            self.mode_btns[m] = b
        side.addLayout(modes)

        self.meters = {}
        self.learn_btns = {}
        grid = QGridLayout()
        for i, prm in enumerate(PARAMS):
            m = ValueMeter(prm)
            lb = QPushButton("Learn")
            lb.setToolTip("Sends only this CC (and mutes the others for 2 s) so your host's MIDI Learn picks it up")
            lb.clicked.connect(lambda _=False, prm=prm: self.engine.post("learn_out", prm))
            grid.addWidget(m, i, 0)
            grid.addWidget(lb, i, 1)
            self.meters[prm] = m
            self.learn_btns[prm] = lb
        side.addLayout(grid)

        btns = QHBoxLayout()
        reset = QPushButton("Reset to baseline (R)")
        reset.setToolTip("Deliberately sets all four values to their baseline and sends them")
        reset.clicked.connect(lambda: self.engine.post("reset_baseline"))
        btns.addWidget(reset)
        self.edit_btn = QPushButton("Draw zone (E)")
        self.edit_btn.setCheckable(True)
        self.edit_btn.toggled.connect(self._toggle_edit)
        btns.addWidget(self.edit_btn)
        side.addLayout(btns)

        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color:#bbb")
        side.addWidget(self.info)

        tabs = QTabWidget()
        side.addWidget(tabs, 1)
        tabs.addTab(self._scroll(self._tab_tracking()), "Tracking")
        tabs.addTab(self._scroll(self._tab_response()), "Response")
        tabs.addTab(self._scroll(self._tab_params()), "Parameters")
        tabs.addTab(self._scroll(self._tab_midi()), "MIDI")
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(300)
        tabs.addTab(self.log, "Log")

        self.status = self.statusBar()
        keys = "Keys: 1/2/3 mode · M next mode · A arm/disarm · Esc disarm · R reset · E draw zone"
        self.status.showMessage(keys)
        self._refresh_mode_buttons(self.cfg.mode)
        self._set_banner(State.DISARMED)

        QApplicationInstance().installEventFilter(self)
        self.engine.start()

    # ---------------------------------------------------------------- forms

    @staticmethod
    def _scroll(w: QWidget) -> QScrollArea:
        s = QScrollArea()
        s.setWidgetResizable(True)
        s.setWidget(w)
        return s

    def _get(self, path: str):
        obj = self.cfg
        for part in path.split("."):
            obj = obj[part] if isinstance(obj, dict) else getattr(obj, part)
        return obj

    def _set(self, path: str, value) -> None:
        parts = path.split(".")
        obj = self.cfg
        for part in parts[:-1]:
            obj = obj[part] if isinstance(obj, dict) else getattr(obj, part)
        setattr(obj, parts[-1], value)
        self._changed()

    def _dspin(self, path, lo, hi, step, dec=2, suffix="", tip=""):
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setSingleStep(step)
        w.setDecimals(dec)
        w.setSuffix(suffix)
        w.setValue(float(self._get(path)))
        w.setToolTip(tip)
        w.valueChanged.connect(lambda v: self._set(path, float(v)))
        self._bound.append((path, w))
        return w

    def _ispin(self, path, lo, hi, tip=""):
        w = QSpinBox()
        w.setRange(lo, hi)
        w.setValue(int(self._get(path)))
        w.setToolTip(tip)
        w.valueChanged.connect(lambda v: self._set(path, int(v)))
        self._bound.append((path, w))
        return w

    def _check(self, path, text, tip=""):
        w = QCheckBox(text)
        w.setChecked(bool(self._get(path)))
        w.setToolTip(tip)
        w.toggled.connect(lambda v: self._set(path, bool(v)))
        self._bound.append((path, w))
        return w

    def _tab_tracking(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        cam = QHBoxLayout()
        self.cam_combo = QComboBox()
        for i in range(6):
            self.cam_combo.addItem(f"Camera {i}", i)
        self.cam_combo.setCurrentIndex(min(5, self.cfg.camera.index))
        self.cam_combo.currentIndexChanged.connect(lambda i: self._set("camera.index", int(self.cam_combo.itemData(i))))
        cam.addWidget(self.cam_combo)
        res = QComboBox()
        for wh in ((640, 480), (960, 540), (1280, 720)):
            res.addItem(f"{wh[0]}×{wh[1]}", wh)
        cur = (self.cfg.camera.width, self.cfg.camera.height)
        opts = [res.itemData(i) for i in range(res.count())]
        res.setCurrentIndex(opts.index(cur) if cur in opts else 2)
        res.currentIndexChanged.connect(lambda i: self._set_res(res.itemData(i)))
        cam.addWidget(res)
        f.addRow("Camera", cam)
        names = camera_names()
        if names:
            lbl = QLabel("Detected: " + ", ".join(names) + " (index order may differ — check the preview)")
            lbl.setWordWrap(True)
            f.addRow("", lbl)
        hand = QComboBox()
        hand.addItems(["Right", "Left"])
        hand.setCurrentText(self.cfg.control.hand)
        hand.currentTextChanged.connect(lambda v: self._set("control.hand", v))
        f.addRow("Controlling hand", hand)
        f.addRow("", self._check("camera.swap_handedness", "Swap Left/Right labels", "Use if the preview labels your hands the wrong way round"))
        f.addRow("Hands detected", self._ispin("camera.num_hands", 1, 4, "Keep at 2 so your fretting hand cannot hide the picking hand"))
        f.addRow("Min hand size", self._dspin("control.min_hand_size", 0.0, 0.5, 0.01, tip="Ignore smaller (farther) hands, e.g. the audience"))
        f.addRow("Open = digits ≥", self._ispin("control.open_min_digits", 2, 5, "How many of 5 digits must be extended to count as an open hand"))
        for name, label in (("x0", "Zone left"), ("x1", "Zone right"), ("y0", "Zone top"), ("y1", "Zone bottom")):
            f.addRow(label, self._dspin(f"control.area.{name}", 0.0, 1.0, 0.01))
        f.addRow("Dwell to engage", self._dspin("control.dwell_s", 0.1, 2.0, 0.05, suffix=" s"))
        f.addRow("Stillness limit", self._dspin("control.still_speed", 0.1, 3.0, 0.1, tip="Max palm speed during dwell (frame heights/s)"))
        f.addRow("Release band", self._dspin("control.exit_margin", 0.0, 0.3, 0.01, tip="How far below the zone the hand must drop to release (hysteresis)"))
        f.addRow("Side tolerance", self._dspin("control.side_margin", 0.0, 0.4, 0.01, tip="How far outside the zone (left/right/top) you may drift while engaged"))
        f.addRow("", self._check("control.clutch_enabled", "Close hand to release (clutch)", "Make a fist to let go in place, e.g. to reposition"))
        f.addRow("Tracking-loss grace", self._dspin("control.loss_grace_s", 0.0, 1.0, 0.05, suffix=" s", tip="Bridge dropouts this short while engaged; longer losses release"))
        return w

    def _set_res(self, wh):
        self.cfg.camera.width, self.cfg.camera.height = wh
        self._changed()

    def _tab_response(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.addRow("Sensitivity", self._dspin("control.sensitivity", 0.1, 5.0, 0.1))
        f.addRow("X travel (full range)", self._dspin("control.x_travel", 0.05, 1.0, 0.01, tip="Fraction of frame width for a full 0→max sweep at sensitivity 1"))
        f.addRow("Y travel (full range)", self._dspin("control.y_travel", 0.05, 1.0, 0.01, tip="Fraction of frame height for a full 0→max sweep at sensitivity 1"))
        f.addRow("Dead zone", self._dspin("control.deadzone", 0.0, 0.1, 0.002, dec=3, tip="Backlash dead zone; movements smaller than this are ignored"))
        f.addRow("Smoothing (min cutoff Hz)", self._dspin("control.smoothing_min_cutoff", 0.1, 10.0, 0.1, tip="Lower = smoother but laggier when moving slowly"))
        f.addRow("Smoothing (speed β)", self._dspin("control.smoothing_beta", 0.0, 5.0, 0.05, tip="Higher = less lag on fast moves"))
        f.addRow("Exit-stroke hold", self._dspin("control.exit_hold_s", 0.0, 0.6, 0.05, suffix=" s", tip="Motion during a quick downward stroke is held back this long; if the stroke ends in a release it is discarded (0 = off)"))
        f.addRow("Exit-stroke speed", self._dspin("control.exit_stroke_speed", 0.2, 5.0, 0.1, tip="Downward speed (frame heights/s) treated as a possible exit stroke"))
        f.addRow("Max value rate", self._dspin("control.max_value_rate", 0.5, 20.0, 0.5, tip="Full ranges per second; limits how fast any value can change"))
        return w

    def _tab_params(self) -> QWidget:
        w = QWidget()
        g = QGridLayout(w)
        heads = ("", "Ch", "CC", "Lo", "Hi", "Curve", "Baseline")
        for c, h in enumerate(heads):
            g.addWidget(QLabel(f"<b>{h}</b>"), 0, c)
        for r, p in enumerate(PARAMS, start=1):
            g.addWidget(QLabel(PARAM_LABELS[p]), r, 0)
            g.addWidget(self._ispin(f"params.{p}.channel", 1, 16), r, 1)
            g.addWidget(self._ispin(f"params.{p}.cc", 0, 127), r, 2)
            g.addWidget(self._ispin(f"params.{p}.lo", 0, 127, "CC value at the bottom of the gesture range"), r, 3)
            g.addWidget(self._ispin(f"params.{p}.hi", 0, 127, "CC value at the top of the gesture range"), r, 4)
            g.addWidget(self._dspin(f"params.{p}.curve", 0.2, 5.0, 0.1, tip="1 = linear; >1 = finer control at the low end"), r, 5)
            g.addWidget(self._dspin(f"params.{p}.baseline", 0.0, 1.0, 0.05, tip="Position (0..1) restored by Reset to baseline"), r, 6)
        cap = QPushButton("Use current values as baseline")
        cap.clicked.connect(self._capture_baseline)
        g.addWidget(cap, len(PARAMS) + 1, 0, 1, 7)
        note = QLabel(
            "Lo/Hi limit the CC range the gesture can reach; Curve shapes it. "
            "Constrain the real plugin range in your host too (see docs/HOST_SETUP.md) — "
            "a CC value is not a feedback percentage."
        )
        note.setWordWrap(True)
        g.addWidget(note, len(PARAMS) + 2, 0, 1, 7)
        return w

    def _tab_midi(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.addRow("Virtual MIDI device", QLabel(
            f"<b>{self.cfg.midi.out_name}</b> — select it as an <i>input</i> in your host (CCs), "
            "and optionally as an <i>output</i> for value feedback"))
        ci = QHBoxLayout()
        self.ctl_combo = QComboBox()
        self.ctl_combo.currentIndexChanged.connect(self._on_ctl_combo)
        ci.addWidget(self.ctl_combo, 1)
        rb = QPushButton("Refresh")
        rb.clicked.connect(self._refresh_ports)
        ci.addWidget(rb)
        f.addRow("Controller input (MC8)", ci)
        self.ctl_state = QLabel("")
        f.addRow("", self.ctl_state)
        f.addRow("Max rate per CC", self._dspin("midi.max_rate_hz", 5, 200, 5, dec=0, suffix=" Hz"))
        f.addRow("", self._check("midi.feedback_enabled", "Accept host feedback (incoming CC on the output assignments updates values while not engaged)"))
        f.addRow("", self._check("midi.send_on_arm", "Send all four values when arming"))
        f.addRow(QLabel("<b>Command bindings</b> — press Learn, then press the footswitch"))
        self.bind_labels = {}
        self.bind_learn = {}
        for a in ACTIONS:
            row = QHBoxLayout()
            lab = QLabel()
            lab.setMinimumWidth(150)
            learn = QPushButton("Learn")
            learn.clicked.connect(lambda _=False, a=a: self._learn_action(a))
            clear = QPushButton("Clear")
            clear.clicked.connect(lambda _=False, a=a: self._clear_binding(a))
            row.addWidget(lab, 1)
            row.addWidget(learn)
            row.addWidget(clear)
            f.addRow(ACTION_LABELS[a], row)
            self.bind_labels[a] = lab
            self.bind_learn[a] = learn
        self._refresh_bindings()
        QTimer.singleShot(500, self._refresh_ports)
        return w

    # ---------------------------------------------------------------- actions

    def _changed(self) -> None:
        if self._syncing:
            return
        config_mod.validate(self.cfg)
        self.engine.post("config", self.cfg.copy())
        self._save_timer.start()

    def _on_area_drawn(self, area: Area) -> None:
        self.cfg.control.area = area
        self._sync_widgets()
        self._changed()
        self.edit_btn.setChecked(False)

    def _toggle_edit(self, on: bool) -> None:
        self.video.edit_area = on
        self.video.update()

    def _capture_baseline(self) -> None:
        if self._last_snap is None:
            return
        for p in PARAMS:
            self.cfg.params[p].baseline = round(self._last_snap.status.values[p], 3)
        self._sync_widgets()
        self._changed()

    def _sync_widgets(self) -> None:
        self._syncing = True
        try:
            for path, w in self._bound:
                v = self._get(path)
                if isinstance(w, QCheckBox):
                    w.setChecked(bool(v))
                else:
                    w.setValue(v)
        finally:
            self._syncing = False

    def _refresh_ports(self) -> None:
        names = []
        midi = getattr(self.engine, "midi", None)
        if midi is not None:
            names = midi.list_inputs()
        want = self.cfg.midi.control_input
        self._syncing = True
        self.ctl_combo.clear()
        self.ctl_combo.addItem("(none)", "")
        for n in names:
            self.ctl_combo.addItem(n, n)
        if want and want not in names:
            self.ctl_combo.addItem(f"{want} (not connected)", want)
        idx = max(0, self.ctl_combo.findData(want))
        self.ctl_combo.setCurrentIndex(idx)
        self._syncing = False

    def _on_ctl_combo(self, i: int) -> None:
        if self._syncing or i < 0:
            return
        self._set("midi.control_input", self.ctl_combo.itemData(i) or "")

    def _learn_action(self, a: str) -> None:
        self._learning = a
        self.engine.post("learn_in", a)
        self._refresh_bindings()

    def _clear_binding(self, a: str) -> None:
        self.cfg.midi.bindings = [b for b in self.cfg.midi.bindings if b.action != a]
        self._refresh_bindings()
        self._changed()

    def _refresh_bindings(self) -> None:
        by = {b.action: b for b in self.cfg.midi.bindings}
        for a in ACTIONS:
            b = by.get(a)
            if self._learning == a:
                txt = "waiting for MIDI…"
            elif b is None:
                txt = "—"
            else:
                kind = {"cc": "CC", "note_on": "Note", "program_change": "PC"}[b.kind]
                val = f"={b.value}" if b.kind == "cc" and b.value >= 0 else ""
                ch = f"ch{b.channel}" if b.channel else "any ch"
                txt = f"{kind}{b.number}{val} {ch}"
            self.bind_labels[a].setText(txt)

    # ---------------------------------------------------------------- snapshot

    def _on_snapshot(self) -> None:
        snap, log, midi_in, learned = self.bridge.take()
        if snap is None:
            return
        self._last_snap = snap
        for b in learned:
            self.cfg.midi.bindings = [x for x in self.cfg.midi.bindings if x.action != b.action] + [b]
            self._learning = None
            self._refresh_bindings()
            self._changed()
        for line in log:
            self.log.appendPlainText(line)
        for line in midi_in:
            self.log.appendPlainText("MIDI in  " + line)
        st = snap.status
        self.video.show_snapshot(snap, self.cfg)
        self._set_banner(st.state, st.holding)
        self._refresh_mode_buttons(st.mode)
        axes = MODE_AXES[st.mode]
        for p in PARAMS:
            axis = "x" if p in axes["x"] else "y" if p in axes["y"] else ""
            pc = self.cfg.params[p]
            self.meters[p].set(snap.ccs[p], pc.cc, pc.channel, axis, st.state == State.ENGAGED)
            self.learn_btns[p].setStyleSheet("background:#b8860b" if snap.solo_param == p else "")
        armed = st.state != State.DISARMED
        self.arm_btn.setText("DISARM (A)" if armed else "ARM (A)")
        self.arm_btn.setStyleSheet(
            "background:#1f6f3f;color:white" if armed else "background:#444;color:#ddd"
        )
        parts = []
        if snap.midi_msg:
            parts.append(f"<span style='color:#ff7777'>{snap.midi_msg}</span>")
        else:
            parts.append(f"MIDI out OK · {snap.midi_sent} msgs sent")
        self.info.setText(" · ".join(parts))
        if hasattr(self, "ctl_state"):
            want = self.cfg.midi.control_input
            self.ctl_state.setText(
                f"connected: {snap.control_in}" if snap.control_in else ("not connected" if want else "")
            )
        self.cfg.mode = st.mode
        self.cfg.values = dict(st.values)

    def _set_banner(self, state: State, holding: bool = False) -> None:
        text, bg, fg = BANNER[state]
        if state == State.ENGAGED and holding:
            text = "● LIVE — hand momentarily lost, values holding"
        self.banner.setText(text)
        self.banner.setStyleSheet(f"background:{bg};color:{fg};border-radius:6px;padding:6px")

    def _refresh_mode_buttons(self, mode: str) -> None:
        for m, b in self.mode_btns.items():
            b.setChecked(m == mode)

    # ---------------------------------------------------------------- keys

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and self.isActiveWindow():
            fw = QApplicationInstance().focusWidget()
            if isinstance(fw, (QAbstractSpinBox, QLineEdit, QPlainTextEdit)) and event.key() != Qt.Key_Escape:
                return False
            if self._handle_key(event.key()):
                return True
        return False

    def _handle_key(self, key) -> bool:
        k = {
            Qt.Key_1: ("mode", "space"),
            Qt.Key_2: ("mode", "reverb"),
            Qt.Key_3: ("mode", "delay"),
            Qt.Key_M: ("mode_next", None),
            Qt.Key_A: ("toggle_arm", None),
            Qt.Key_Escape: ("disarm", None),
            Qt.Key_R: ("reset_baseline", None),
        }.get(key)
        if k:
            self.engine.post(*k)
            return True
        if key == Qt.Key_E:
            self.edit_btn.toggle()
            return True
        return False

    # ---------------------------------------------------------------- lifecycle

    def save(self) -> None:
        try:
            config_mod.save(self.cfg, self.save_path)
        except OSError as exc:
            self.log.appendPlainText(f"could not save settings: {exc}")

    def closeEvent(self, e):
        self.engine.stop()
        self.save()
        super().closeEvent(e)


def QApplicationInstance():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance()
