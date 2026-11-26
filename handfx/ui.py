"""PySide6 user interface."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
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
from handfx import theme
from handfx.config import (
    STATUS_EVENT_LABELS,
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

BANNER = theme.BANNER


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


def _diamond(p: QPainter, c: QPointF, r: float) -> None:
    p.drawPolygon(QPolygonF([c + QPointF(0, -r), c + QPointF(r, 0), c + QPointF(0, r), c + QPointF(-r, 0)]))


def _glow_line(p: QPainter, a: QPointF, b: QPointF, col: QColor, width: float = 2.0) -> None:
    for w, alpha in ((width * 5, 35), (width * 2.5, 70)):
        g = QColor(col)
        g.setAlpha(alpha)
        p.setPen(QPen(g, w, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(a, b)
    p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(a, b)


def _brackets(p: QPainter, rect: QRectF, length: float) -> None:
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    L = min(length, rect.width() / 2, rect.height() / 2)
    for (cx, cy, dx, dy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))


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
        if snap.source == "phone":
            self._img = None  # video stays on the phone; draw landmarks only
        elif f is not None:
            h, w = f.shape[:2]
            self._img = QImage(f.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        self.update()

    def _img_rect(self) -> QRectF:
        if self._img is not None:
            iw, ih = self._img.width(), self._img.height()
        else:
            aspect = self.snap.aspect if self.snap is not None else 16 / 9
            iw, ih = aspect * 100, 100
        pad = 26  # room for the X/Y HUD bars
        s = min((self.width() - 2 * pad) / iw, (self.height() - 2 * pad) / ih)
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

    # ------------------------------------------------------------ painting

    def _paint_backdrop(self, p: QPainter, r: QRectF) -> None:
        p.fillRect(self.rect(), QColor(theme.BG))
        grid = theme.qcolor(theme.PINK, 14)
        p.setPen(QPen(grid, 1))
        step = 22
        x = 0
        while x < self.width():
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            x += step
        y = 0
        while y < self.height():
            p.drawLine(QPointF(0, y), QPointF(self.width(), y))
            y += step
        if self._img is not None:
            p.drawImage(r, self._img)
            # plum grade so the HUD reads on any background
            p.fillRect(r, QColor(70, 0, 50, 70))
        elif self.snap is not None and self.snap.source == "phone":
            p.fillRect(r, QColor(theme.PANEL))
            p.setPen(theme.qcolor(theme.TEXT_DIM))
            p.setFont(theme.mono(9, True))
            ph = self.snap.phone or {}
            line = (
                f"PHONE CAMERA · {ph.get('client') or 'phone'} · {ph.get('fps', 0):.0f} FPS · VIDEO STAYS ON THE PHONE"
                if ph.get("connected")
                else "WAITING FOR THE PHONE · SEE THE PHONE TAB"
            )
            p.drawText(r.adjusted(0, 0, 0, -30), Qt.AlignBottom | Qt.AlignHCenter, line)
        p.setPen(QPen(theme.qcolor(theme.PINK, 200), 2))
        _brackets(p, r.adjusted(-6, -6, 6, 6), 26)

    def _paint_axis_bars(self, p: QPainter, r: QRectF, st, live: bool) -> None:
        axes = MODE_AXES[st.mode]
        on = theme.qcolor(theme.PINK if not live else theme.LIVE_RED)
        dim = theme.qcolor(theme.LINE)
        p.setFont(theme.mono(8, True))
        # X bar (top): first X parameter's value, handle diamond
        xv = st.values[axes["x"][0]]
        x0, x1 = r.left() + r.width() * 0.3, r.right() - r.width() * 0.3
        y = r.top() - 16
        p.setPen(QPen(dim, 4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        hx = x0 + (x1 - x0) * xv
        _glow_line(p, QPointF(x0, y), QPointF(hx, y), on, 2.5)
        p.setPen(QPen(on, 2))
        p.setBrush(QColor(theme.BG))
        _diamond(p, QPointF(hx, y), 6)
        p.setBrush(Qt.NoBrush)
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        names = " + ".join(PARAM_LABELS[q].upper() for q in axes["x"])
        p.drawText(QRectF(x1 + 10, y - 8, r.right() - x1, 16), Qt.AlignVCenter | Qt.AlignLeft, f"X  {names}")
        # Y bar (right side)
        yv = st.values[axes["y"][0]]
        ya, yb = r.bottom() - r.height() * 0.22, r.top() + r.height() * 0.22
        x = r.right() + 16
        p.setPen(QPen(dim, 4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(x, ya), QPointF(x, yb))
        hy = ya + (yb - ya) * yv
        _glow_line(p, QPointF(x, ya), QPointF(x, hy), on, 2.5)
        p.setPen(QPen(on, 2))
        p.setBrush(QColor(theme.BG))
        _diamond(p, QPointF(x, hy), 6)
        p.setBrush(Qt.NoBrush)
        p.save()
        p.translate(x - 7, (ya + yb) / 2)
        p.rotate(-90)
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        names = " + ".join(PARAM_LABELS[q].upper() for q in axes["y"])
        span = ya - yb
        p.drawText(QRectF(-span / 2, -13, span, 12), Qt.AlignCenter, f"Y  {names}")
        p.restore()

    def _paint_hand(self, p: QPainter, r: QRectF, pts, selected: bool, live: bool, label: str) -> None:
        if selected:
            core = QColor("#ffffff") if live else theme.qcolor(theme.PINK_SOFT)
            glow = theme.qcolor(theme.LIVE_RED if live else theme.PINK)
            for i0, i1 in HAND_CONNECTIONS:
                a, b = self._pt(r, pts[i0][0], pts[i0][1]), self._pt(r, pts[i1][0], pts[i1][1])
                for w, alpha in ((10, 40), (5, 90)):
                    g = QColor(glow)
                    g.setAlpha(alpha)
                    p.setPen(QPen(g, w, Qt.SolidLine, Qt.RoundCap))
                    p.drawLine(a, b)
            p.setPen(QPen(core, 1.6))
            for i0, i1 in HAND_CONNECTIONS:
                p.drawLine(self._pt(r, pts[i0][0], pts[i0][1]), self._pt(r, pts[i1][0], pts[i1][1]))
            p.setBrush(QColor(theme.BG))
            p.setPen(QPen(glow, 1.6))
            for x, y, _ in pts:
                p.drawEllipse(self._pt(r, x, y), 3.5, 3.5)
            p.setBrush(Qt.NoBrush)
        else:
            p.setPen(QPen(QColor(150, 110, 170, 110), 1))
            for i0, i1 in HAND_CONNECTIONS:
                p.drawLine(self._pt(r, pts[i0][0], pts[i0][1]), self._pt(r, pts[i1][0], pts[i1][1]))
        p.setFont(theme.mono(8, True))
        p.setPen(theme.qcolor(theme.TEXT_DIM if not selected else theme.TEXT))
        p.drawText(self._pt(r, pts[0][0], pts[0][1]) + QPointF(8, 14), label.upper())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self._img_rect()
        self._paint_backdrop(p, r)
        snap, cfg = self.snap, self.cfg
        if snap is None or cfg is None:
            p.setPen(theme.qcolor(theme.TEXT_DIM))
            p.setFont(theme.mono(12))
            p.drawText(self.rect(), Qt.AlignCenter, "STARTING CAMERA…")
            return
        st = snap.status
        c = cfg.control
        a = c.area
        col = theme.STATE_COLOR[st.state]
        live = st.state == State.ENGAGED

        # release band + line
        ey = min(1.0, a.y1 + c.exit_margin)
        band = QRectF(self._pt(r, a.x0, a.y1), self._pt(r, a.x1, ey))
        p.fillRect(band, QColor(col.red(), col.green(), col.blue(), 34))
        p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 170), 1, Qt.DashLine))
        p.drawLine(self._pt(r, a.x0, ey), self._pt(r, a.x1, ey))
        p.setFont(theme.mono(8, True))
        p.drawText(self._pt(r, a.x0, ey) + QPointF(4, 13), "RELEASE ▼")

        # activation zone: corner brackets, filled when live
        zone = QRectF(self._pt(r, a.x0, a.y0), self._pt(r, a.x1, a.y1))
        if live:
            p.fillRect(zone, QColor(255, 45, 61, 40))
            sm = c.side_margin
            p.setPen(QPen(QColor(255, 45, 61, 110), 1, Qt.DotLine))
            p.drawRect(QRectF(self._pt(r, a.x0 - sm, a.y0 - sm), self._pt(r, a.x1 + sm, ey)))
        p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 70), 1))
        p.drawRect(zone)
        p.setPen(QPen(col, 3 if live else 2, Qt.SolidLine, Qt.SquareCap))
        _brackets(p, zone, 22)
        p.setFont(theme.mono(9, True))
        p.drawText(zone.bottomLeft() + QPointF(30, -8), f"{c.hand.upper()} HAND ZONE")

        # hands
        for i, (label, pts) in enumerate(snap.draw):
            self._paint_hand(p, r, pts, st.selected == i, live, label)

        # neutral point → palm vector, palm diamond, dwell ring
        if st.pos is not None:
            pc = self._pt(r, *st.pos)
            if st.anchor is not None:
                ac = self._pt(r, *st.anchor)
                _glow_line(p, ac, pc, QColor(theme.GOLD), 2)
                p.setPen(QPen(QColor(theme.GOLD), 2))
                p.setBrush(Qt.NoBrush)
                _diamond(p, ac, 9)
            p.setPen(QPen(col, 2))
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 90))
            _diamond(p, pc, 10)
            p.setBrush(Qt.NoBrush)
            if st.state == State.DWELL:
                p.setPen(QPen(theme.qcolor(theme.LINE), 4))
                ring = QRectF(pc.x() - 28, pc.y() - 28, 56, 56)
                p.drawEllipse(ring)
                p.setPen(QPen(col, 4, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring, 90 * 16, int(-st.dwell * 360 * 16))

        self._paint_axis_bars(p, r, st, live)

        cal = snap.calibration
        if cal:
            res = cal.get("result")
            if res is not None:
                ra = res.area
                p.setPen(QPen(QColor(theme.GOLD), 2, Qt.DashLine))
                p.drawRect(QRectF(self._pt(r, ra.x0, ra.y0), self._pt(r, ra.x1, ra.y1)))
                p.setFont(theme.mono(9, True))
                p.setPen(QColor(theme.GOLD))
                p.drawText(self._pt(r, ra.x0, ra.y0) + QPointF(6, 16), "SUGGESTED ZONE")
            band = QRectF(r.left(), r.bottom() - 58, r.width(), 58)
            p.fillRect(band, QColor(20, 7, 15, 225))
            p.setPen(QColor(theme.GOLD) if cal["phase"] != "failed" else QColor("#ff8a94"))
            p.setFont(theme.mono(11, True))
            p.drawText(band.adjusted(14, 6, -14, -22), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, cal["message"].upper())
            bar = QRectF(band.left() + 14, band.bottom() - 16, band.width() - 28, 6)
            p.fillRect(bar, theme.qcolor(theme.LINE))
            p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * cal["progress"], bar.height()), QColor(theme.GOLD))

        if self._drag is not None and self._drag_now is not None:
            p.setPen(QPen(theme.qcolor(theme.PINK), 2, Qt.DashLine))
            p.drawRect(QRectF(self._drag, self._drag_now).normalized())
        if self.edit_area:
            p.setPen(theme.qcolor(theme.PINK))
            p.setFont(theme.mono(11, True))
            p.drawText(r.adjusted(12, 12, -12, -12), Qt.AlignBottom | Qt.AlignLeft, "DRAG TO DRAW THE ACTIVATION ZONE")

        # status pill + fps
        txt = {State.DISARMED: "DISARMED", State.IDLE: "ARMED", State.DWELL: "ENGAGING", State.ENGAGED: "● LIVE"}[st.state]
        if live and st.holding:
            txt += " · HAND LOST, HOLDING"
        elif live and st.in_band:
            txt += " · FROZEN (RELEASE BAND)"
        elif st.latched and st.state == State.IDLE:
            txt += " · LOWER OR CLOSE HAND FIRST"
        p.setFont(theme.mono(11, True))
        fm = p.fontMetrics()
        pill = QRectF(r.x() + 12, r.y() + 12, fm.horizontalAdvance(txt) + 22, fm.height() + 10)
        p.setPen(QPen(col, 1.5))
        p.setBrush(QColor(255, 45, 61, 230) if live else QColor(20, 7, 15, 215))
        p.drawRoundedRect(pill, 3, 3)
        p.setBrush(Qt.NoBrush)
        p.setPen(QColor("#ffffff") if live else col)
        p.drawText(pill, Qt.AlignCenter, txt)
        p.setFont(theme.mono(8))
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        p.drawText(
            r.adjusted(0, 14, -14, 0),
            Qt.AlignTop | Qt.AlignRight,
            f"{MODE_LABELS[st.mode].upper()} MODE   {snap.fps:4.0f} FPS   LOCAL ONLY",
        )
        if snap.camera_msg:
            p.setPen(QColor("#ff8a94"))
            p.setFont(theme.mono(12, True))
            p.drawText(self.rect().adjusted(40, 0, -40, 0), Qt.AlignCenter | Qt.TextWordWrap, snap.camera_msg)


# ---------------------------------------------------------------- value meter


class ValueMeter(QWidget):
    """Ring gauge: 270° arc, CC value in the middle, axis chip in the corner."""

    def __init__(self, param: str):
        super().__init__()
        self.param = param
        self.cc_val = 0
        self.cc_num = 0
        self.ch = 1
        self.axis = ""
        self.live = False
        self.setMinimumSize(120, 132)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set(self, cc_val: int, cc_num: int, ch: int, axis: str, live: bool) -> None:
        if (cc_val, cc_num, ch, axis, live) != (self.cc_val, self.cc_num, self.ch, self.axis, self.live):
            self.cc_val, self.cc_num, self.ch, self.axis, self.live = cc_val, cc_num, ch, axis, live
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        active = bool(self.axis) and self.live
        edge = theme.qcolor(theme.LIVE_RED if active else theme.PINK if self.axis else theme.LINE)
        p.setPen(QPen(theme.qcolor(theme.LINE), 1))
        p.setBrush(QColor(theme.PANEL))
        p.drawRoundedRect(r, 5, 5)
        p.setBrush(Qt.NoBrush)

        p.setFont(theme.mono(8, True))
        p.setPen(theme.qcolor(theme.TEXT if self.axis else theme.TEXT_DIM))
        p.drawText(r.adjusted(8, 6, -8, 0), Qt.AlignTop | Qt.AlignLeft, PARAM_LABELS[self.param].upper())
        if self.axis:
            chip = QRectF(r.right() - 24, r.top() + 5, 18, 15)
            p.setPen(Qt.NoPen)
            p.setBrush(edge)
            p.drawRoundedRect(chip, 2, 2)
            p.setBrush(Qt.NoBrush)
            p.setPen(QColor(theme.BG))
            p.drawText(chip, Qt.AlignCenter, self.axis.upper())

        size = min(r.width() - 24, r.height() - 46)
        ring = QRectF(r.center().x() - size / 2, r.top() + 24, size, size)
        start, span = 225 * 16, -270 * 16
        p.setPen(QPen(theme.qcolor(theme.LINE), 7, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(ring, start, span)
        frac = self.cc_val / 127
        if frac > 0:
            for w, alpha in ((14, 45), (7, 255)):
                g = QColor(edge if self.axis else QColor(theme.TEXT_DIM))
                g.setAlpha(alpha if self.axis else min(alpha, 120))
                p.setPen(QPen(g, w, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring, start, int(span * frac))
        p.setFont(theme.mono(max(10, int(size / 4.2)), True))
        p.setPen(QColor("#ffffff") if active else theme.qcolor(theme.TEXT))
        p.drawText(ring, Qt.AlignCenter, f"{self.cc_val}")
        p.setFont(theme.mono(8))
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        p.drawText(r.adjusted(0, 0, 0, -6), Qt.AlignBottom | Qt.AlignHCenter, f"CC{self.cc_num} · CH{self.ch}")


class QRCodeView(QWidget):
    """Renders a QR code (dark modules on light, with quiet zone) + caption."""

    def __init__(self, caption: str):
        super().__init__()
        self.caption = caption
        self._matrix: list[list[bool]] = []
        self.setMinimumSize(150, 176)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set_text(self, text: str) -> None:
        import qrcode

        qr = qrcode.QRCode(border=3, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        self._matrix = qr.get_matrix()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(theme.mono(8, True))
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        p.drawText(QRectF(0, 0, self.width(), 16), Qt.AlignCenter, self.caption)
        if not self._matrix:
            return
        n = len(self._matrix)
        size = min(self.width(), self.height() - 22)
        cell = max(1, int(size // n))
        side = cell * n
        x0 = (self.width() - side) / 2
        y0 = 20
        p.fillRect(QRectF(x0, y0, side, side), QColor("#f3dbe8"))
        dark = QColor("#14070f")
        for r, row in enumerate(self._matrix):
            for c, on in enumerate(row):
                if on:
                    p.fillRect(QRectF(x0 + c * cell, y0 + r * cell, cell, cell), dark)


class TimelineView(QWidget):
    """Replay result as coloured state bands, with suspicious engagements (red
    triangles) and near misses (amber ticks) marked."""

    COLORS = {"disarmed": "#3a2433", "idle": "#1f4a40", "dwell": "#ffb340", "engaged": "#ff2d3d"}

    def __init__(self):
        super().__init__()
        self.report = None
        self.setMinimumHeight(62)

    def set_report(self, rep) -> None:
        self.report = rep
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(4, 18, -4, -16)
        p.fillRect(r, QColor(theme.PANEL))
        rep = self.report
        p.setFont(theme.mono(8))
        if rep is None or rep.duration <= 0:
            p.setPen(theme.qcolor(theme.TEXT_DIM))
            p.drawText(r, Qt.AlignCenter, "Replay a recording to see its timeline")
            return
        X = lambda t: r.left() + r.width() * min(1.0, t / rep.duration)  # noqa: E731
        for t0, t1, state in rep.timeline:
            p.fillRect(QRectF(X(t0), r.top(), max(1.0, X(t1) - X(t0)), r.height()), QColor(self.COLORS.get(state, "#333")))
        for t, _prog in rep.near_misses:
            p.setPen(QPen(QColor("#ffb340"), 2))
            p.drawLine(QPointF(X(t), r.top() - 6), QPointF(X(t), r.top()))
        for e in rep.engagements:
            if e.suspicious:
                x = X(e.start)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#ff2d3d"))
                p.drawPolygon(QPolygonF([QPointF(x, r.top() - 2), QPointF(x - 6, r.top() - 14), QPointF(x + 6, r.top() - 14)]))
        p.setBrush(Qt.NoBrush)
        p.setPen(theme.qcolor(theme.TEXT_DIM))
        mm = lambda t: f"{int(t // 60)}:{int(t % 60):02d}"  # noqa: E731
        p.drawText(QRectF(r.left(), r.bottom() + 2, 80, 14), Qt.AlignLeft, "0:00")
        p.drawText(QRectF(r.right() - 80, r.bottom() + 2, 80, 14), Qt.AlignRight, mm(rep.duration))
        p.drawText(QRectF(r.left(), r.bottom() + 2, r.width(), 14), Qt.AlignCenter,
                   "green armed · amber dwell · red LIVE · ▼ suspicious · | near miss")


# ---------------------------------------------------------------- main window


class MainWindow(QMainWindow):
    replay_done = Signal(object)
    def __init__(self, cfg: AppConfig, engine_factory: Callable[[AppConfig, Callable], Engine], save_path=None):
        super().__init__()
        self.setWindowTitle("HandFX — hand-tracking MIDI effects controller")
        self.cfg = cfg
        self.save_path = save_path
        self.bridge = SnapshotBridge()
        self.bridge.ready.connect(self._on_snapshot)
        self.replay_done.connect(self._on_replay_done)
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
        self.banner.setFont(theme.mono(15, True))
        self.banner.setMinimumHeight(46)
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
        self.arm_btn.setObjectName("arm")
        self.arm_btn.setMinimumHeight(46)
        self.arm_btn.setFont(theme.mono(13, True))
        self.arm_btn.clicked.connect(lambda: self.engine.post("toggle_arm"))
        side.addWidget(self.arm_btn)

        modes = QHBoxLayout()
        self.mode_btns = {}
        for i, m in enumerate(MODES):
            b = QPushButton(f"{i + 1} {MODE_LABELS[m].upper()}")
            b.setCheckable(True)
            b.setMinimumHeight(36)
            b.clicked.connect(lambda _=False, m=m: self.engine.post("mode", m))
            modes.addWidget(b)
            self.mode_btns[m] = b
        side.addLayout(modes)

        self.meters = {}
        self.learn_btns = {}
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, prm in enumerate(PARAMS):
            m = ValueMeter(prm)
            lb = QPushButton("MIDI LEARN")
            lb.setObjectName("learn")
            lb.setToolTip("Sends only this CC (and mutes the others for 2 s) so your host's MIDI Learn picks it up")
            lb.clicked.connect(lambda _=False, prm=prm: self.engine.post("learn_out", prm))
            row_, col_ = divmod(i, 2)
            grid.addWidget(m, row_ * 2, col_)
            grid.addWidget(lb, row_ * 2 + 1, col_)
            self.meters[prm] = m
            self.learn_btns[prm] = lb
        side.addLayout(grid)

        btns = QHBoxLayout()
        reset = QPushButton("RESET TO BASELINE  R")
        reset.setToolTip("Deliberately sets all four values to their baseline and sends them")
        reset.clicked.connect(lambda: self.engine.post("reset_baseline"))
        btns.addWidget(reset)
        self.edit_btn = QPushButton("DRAW ZONE  E")
        self.edit_btn.setCheckable(True)
        self.edit_btn.toggled.connect(self._toggle_edit)
        btns.addWidget(self.edit_btn)
        self.calib_btn = QPushButton("CALIBRATE")
        self.calib_btn.setToolTip("Play for 8 s, then raise your picking hand: HandFX suggests a zone and settings")
        self.calib_btn.clicked.connect(self._calibrate_clicked)
        btns.addWidget(self.calib_btn)
        side.addLayout(btns)

        self.calib_panel = QFrame()
        self.calib_panel.setObjectName("calib")
        self.calib_panel.setStyleSheet(
            f"QFrame#calib{{border:1px solid {theme.GOLD};border-radius:5px;background:{theme.PANEL}}}"
        )
        cp = QVBoxLayout(self.calib_panel)
        self.calib_text = QLabel()
        self.calib_text.setWordWrap(True)
        self.calib_text.setFont(theme.mono(9))
        cp.addWidget(self.calib_text)
        cbtn = QHBoxLayout()
        self.calib_apply = QPushButton("APPLY SUGGESTION")
        self.calib_apply.clicked.connect(lambda: self.engine.post("calibrate_apply"))
        discard = QPushButton("DISCARD")
        discard.clicked.connect(lambda: self.engine.post("calibrate_cancel"))
        cbtn.addWidget(self.calib_apply)
        cbtn.addWidget(discard)
        cp.addLayout(cbtn)
        self.calib_panel.hide()
        side.addWidget(self.calib_panel)

        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color:{theme.TEXT_DIM}")
        self.info.setFont(theme.mono(9))
        side.addWidget(self.info)

        tabs = QTabWidget()
        side.addWidget(tabs, 1)
        tabs.addTab(self._scroll(self._tab_tracking()), "Tracking")
        tabs.addTab(self._scroll(self._tab_response()), "Response")
        tabs.addTab(self._scroll(self._tab_params()), "Parameters")
        tabs.addTab(self._scroll(self._tab_midi()), "MIDI")
        tabs.addTab(self._scroll(self._tab_phone()), "Phone")
        tabs.addTab(self._tab_rehearsal(), "Rehearsal")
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
            obj = _step(obj, part)
        return obj

    def _set(self, path: str, value) -> None:
        parts = path.split(".")
        obj = self.cfg
        for part in parts[:-1]:
            obj = _step(obj, part)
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
        src = QComboBox()
        src.addItem("Mac webcam", "webcam")
        src.addItem("Phone over Wi-Fi", "phone")
        src.setCurrentIndex(max(0, src.findData(self.cfg.camera.source)))
        src.currentIndexChanged.connect(lambda i: self._set("camera.source", src.itemData(i)))
        self.src_combo = src
        f.addRow("Camera source", src)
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
        f.addRow(QLabel("<b>Status to controller</b> — light MC8 LEDs / switch pages when HandFX changes state"))
        so = QHBoxLayout()
        self.status_combo = QComboBox()
        self.status_combo.currentIndexChanged.connect(self._on_status_combo)
        so.addWidget(self.status_combo, 1)
        f.addRow("Controller output", so)
        grid = QGridLayout()
        for c_, h in enumerate(("Send", "Type", "Ch", "No.", "Value", "")):
            grid.addWidget(QLabel(f"<small>{h}</small>"), 0, c_ + 1)
        for row_, m in enumerate(self.cfg.midi.status_messages, start=1):
            i = row_ - 1
            grid.addWidget(QLabel(STATUS_EVENT_LABELS[m.event]), row_, 0)
            grid.addWidget(self._check(f"midi.status_messages.{i}.enabled", ""), row_, 1)
            kind = QComboBox()
            for k, lab in (("cc", "CC"), ("note_on", "Note"), ("program_change", "PC")):
                kind.addItem(lab, k)
            kind.setCurrentIndex(max(0, kind.findData(m.kind)))
            kind.currentIndexChanged.connect(lambda _i, kind=kind, i=i: self._set(f"midi.status_messages.{i}.kind", kind.currentData()))
            grid.addWidget(kind, row_, 2)
            grid.addWidget(self._ispin(f"midi.status_messages.{i}.channel", 1, 16), row_, 3)
            grid.addWidget(self._ispin(f"midi.status_messages.{i}.number", 0, 127), row_, 4)
            grid.addWidget(self._ispin(f"midi.status_messages.{i}.value", 0, 127, "Ignored for Program Change"), row_, 5)
            test = QPushButton("TEST")
            test.clicked.connect(lambda _=False, e=m.event: self.engine.post("status_test", e))
            grid.addWidget(test, row_, 6)
        f.addRow(grid)
        hint = QLabel(
            "Which message lights an MC8 LED or changes its page depends on how your MC8 is "
            "programmed. See Morningstar's MIDI implementation for the messages it accepts, or "
            "program a preset that reacts to these. The current state is re-sent when the "
            "controller is plugged in."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{theme.TEXT_DIM}")
        f.addRow(hint)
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

    def _tab_phone(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.phone_state = QLabel("Phone link starting…")
        self.phone_state.setWordWrap(True)
        self.phone_state.setFont(theme.mono(10, True))
        v.addWidget(self.phone_state)
        steps = QLabel(
            "<b>1 · One-time setup:</b> on the phone, scan the left code (or open the setup "
            "address), download the HandFX certificate and install it as a <i>CA certificate</i>.<br>"
            "<b>2 · Open the app:</b> scan the right code, tap <i>Start camera</i>, then add it to "
            "the home screen from Chrome's menu.<br>"
            "<b>3 ·</b> Set <i>Camera source → Phone over Wi-Fi</i> on the Tracking tab. "
            "Phone and Mac must be on the same Wi-Fi (the phone's own hotspot works well on stage)."
        )
        steps.setWordWrap(True)
        v.addWidget(steps)
        qrs = QHBoxLayout()
        self.qr_setup = QRCodeView("1 · SETUP (CERTIFICATE)")
        self.qr_app = QRCodeView("2 · PHONE APP")
        qrs.addWidget(self.qr_setup)
        qrs.addWidget(self.qr_app)
        v.addLayout(qrs)
        self.phone_urls = QLabel()
        self.phone_urls.setWordWrap(True)
        self.phone_urls.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.phone_urls.setFont(theme.mono(9))
        v.addWidget(self.phone_urls)
        row = QHBoxLayout()
        repair = QPushButton("NEW PAIRING CODE")
        repair.setToolTip("Disconnects phones paired with the old code; rescan the app QR code")
        repair.clicked.connect(self._new_pairing)
        row.addWidget(repair)
        row.addWidget(self._check("phone.enabled", "Serve phone app (restart to apply)"))
        v.addLayout(row)
        v.addStretch(1)
        QTimer.singleShot(800, self._refresh_phone_urls)
        return w

    def _tab_rehearsal(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        intro = QLabel(
            "Record a run-through as hand positions only (no video), then replay it with the "
            "current settings to see where control would engage. Tip: record yourself just "
            "<i>playing</i> a song. Replayed as armed the whole time, a good setup shows zero "
            "engagements."
        )
        intro.setWordWrap(True)
        v.addWidget(intro)
        row = QHBoxLayout()
        self.rec_btn = QPushButton("● RECORD REHEARSAL")
        self.rec_btn.setCheckable(True)
        self.rec_btn.clicked.connect(self._record_clicked)
        row.addWidget(self.rec_btn)
        self.rec_state = QLabel("")
        self.rec_state.setFont(theme.mono(9))
        row.addWidget(self.rec_state, 1)
        v.addLayout(row)
        row2 = QHBoxLayout()
        self.rec_combo = QComboBox()
        row2.addWidget(self.rec_combo, 1)
        refresh = QPushButton("REFRESH")
        refresh.clicked.connect(self._refresh_recordings)
        row2.addWidget(refresh)
        v.addLayout(row2)
        row3 = QHBoxLayout()
        self.replay_always = QCheckBox("Treat as armed the whole time (stress test)")
        self.replay_always.setChecked(True)
        row3.addWidget(self.replay_always, 1)
        self.replay_btn = QPushButton("REPLAY WITH CURRENT SETTINGS")
        self.replay_btn.clicked.connect(self._replay_clicked)
        row3.addWidget(self.replay_btn)
        v.addLayout(row3)
        self.timeline = TimelineView()
        v.addWidget(self.timeline)
        self.replay_text = QPlainTextEdit(readOnly=True)
        self.replay_text.setFont(theme.mono(9))
        v.addWidget(self.replay_text, 1)
        self._refresh_recordings()
        return w

    def _refresh_recordings(self, select: str | None = None) -> None:
        from handfx.rehearsal import list_recordings

        self.rec_combo.clear()
        for path in list_recordings():
            self.rec_combo.addItem(path.name, str(path))
        if select:
            self.rec_combo.setCurrentIndex(max(0, self.rec_combo.findData(select)))

    def _record_clicked(self, on: bool) -> None:
        self.engine.post("record_start" if on else "record_stop")

    def _replay_clicked(self) -> None:
        path = self.rec_combo.currentData()
        if not path:
            self.replay_text.setPlainText("No recording selected. Record a rehearsal first.")
            return
        self.replay_btn.setEnabled(False)
        self.replay_text.setPlainText("Replaying…")
        cfg = self.cfg.copy()
        armed = "always" if self.replay_always.isChecked() else "as_recorded"

        def work():
            from pathlib import Path

            from handfx.rehearsal import load, replay

            try:
                rep = replay(load(Path(path)), cfg.control, cfg.camera.swap_handedness, armed)
            except Exception as exc:
                rep = exc
            self.replay_done.emit(rep)

        threading.Thread(target=work, daemon=True).start()

    def _on_replay_done(self, rep) -> None:
        self.replay_btn.setEnabled(True)
        if isinstance(rep, Exception):
            self.replay_text.setPlainText(f"Could not replay: {rep}")
            return
        self.timeline.set_report(rep)
        self.replay_text.setPlainText(rep.summary())

    def _calibrate_clicked(self) -> None:
        snap = self._last_snap
        if snap is not None and snap.calibration and snap.calibration["phase"] in ("play", "raise"):
            self.engine.post("calibrate_cancel")
        else:
            self.engine.post("calibrate_start")

    def _phone_link(self):
        return getattr(self.engine, "phone", None)

    def _refresh_phone_urls(self) -> None:
        link = self._phone_link()
        if link is None or not hasattr(link, "urls"):
            self.phone_urls.setText("Phone link is off." if not self.cfg.phone.enabled else "Phone link not running.")
            return
        apps, setups = link.urls(), link.setup_urls()
        if apps:
            self.qr_app.set_text(apps[0])
            self.qr_setup.set_text(setups[0])
        lines = [f"App:   {u}" for u in apps] + [f"Setup: {u}" for u in setups]
        self.phone_urls.setText("\n".join(lines) or "No network address found. Join a Wi-Fi network.")
        QTimer.singleShot(15000, self._refresh_phone_urls)  # addresses change when you switch networks

    def _new_pairing(self) -> None:
        from handfx.phone.server import new_token

        token = new_token()
        self.cfg.phone.token = token
        link = self._phone_link()
        if link is not None and hasattr(link, "set_token"):
            link.set_token(token)
        self._refresh_phone_urls()
        self._changed()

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

    def _refresh_status_ports(self) -> None:
        midi = getattr(self.engine, "midi", None)
        names = midi.list_outputs() if midi is not None and hasattr(midi, "list_outputs") else []
        want = self.cfg.midi.status_output
        self._syncing = True
        self.status_combo.clear()
        self.status_combo.addItem("(none)", "")
        for n in names:
            self.status_combo.addItem(n, n)
        if want and want not in names:
            self.status_combo.addItem(f"{want} (not connected)", want)
        self.status_combo.setCurrentIndex(max(0, self.status_combo.findData(want)))
        self._syncing = False

    def _on_status_combo(self, i: int) -> None:
        if self._syncing or i < 0:
            return
        self._set("midi.status_output", self.status_combo.itemData(i) or "")

    def _refresh_ports(self) -> None:
        self._refresh_status_ports()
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
        if snap.calibration_applied is not None:
            from handfx.calibrate import apply_result

            apply_result(self.cfg, snap.calibration_applied)
            self._sync_widgets()
            self._changed()
            self.log.appendPlainText("Calibration applied:\n" + snap.calibration_applied.describe())
        cal = snap.calibration
        busy = bool(cal) and cal["phase"] in ("play", "raise")
        self.calib_btn.setText("CANCEL CALIBRATION" if busy else "CALIBRATE")
        if cal and cal["phase"] in ("done", "failed"):
            self.calib_text.setText(
                ("<b>Suggested settings</b> (dashed gold zone on the preview)<br>" + cal["summary"].replace("\n", "<br>"))
                if cal["phase"] == "done"
                else f"<b>Calibration failed</b><br>{cal['message']}"
            )
            self.calib_apply.setEnabled(cal["phase"] == "done")
            self.calib_panel.show()
        else:
            self.calib_panel.hide()
        if hasattr(self, "rec_btn"):
            rec = snap.recording
            if self.rec_btn.isChecked() != (rec is not None):
                self.rec_btn.setChecked(rec is not None)
            self.rec_btn.setText("■ STOP RECORDING" if rec else "● RECORD REHEARSAL")
            if rec:
                sec = rec["seconds"]
                self.rec_state.setText(f"recording {int(sec // 60)}:{int(sec % 60):02d} · landmarks only")
            elif snap.recording_saved:
                self.rec_state.setText("saved")
                self._refresh_recordings(select=snap.recording_saved)
        if snap.area_update is not None:
            self.cfg.control.area = snap.area_update
            self._sync_widgets()
            self._changed()
        st = snap.status
        self.video.show_snapshot(snap, self.cfg)
        self._set_banner(st.state, st.holding)
        self._refresh_mode_buttons(st.mode)
        axes = MODE_AXES[st.mode]
        for p in PARAMS:
            axis = "x" if p in axes["x"] else "y" if p in axes["y"] else ""
            pc = self.cfg.params[p]
            self.meters[p].set(snap.ccs[p], pc.cc, pc.channel, axis, st.state == State.ENGAGED)
            _set_prop(self.learn_btns[p], "solo", snap.solo_param == p)
        armed = st.state != State.DISARMED
        self.arm_btn.setText("ARMED · PRESS A TO DISARM" if armed else "DISARMED · PRESS A TO ARM")
        _set_prop(self.arm_btn, "armed", armed)
        parts = []
        if snap.midi_msg:
            parts.append(f"<span style='color:#ff8a94'>{snap.midi_msg}</span>")
        else:
            parts.append(f"MIDI out OK · {snap.midi_sent} msgs sent")
        ph = snap.phone
        if ph is not None:
            if ph.get("error"):
                parts.append(f"<span style='color:#ff8a94'>{ph['error']}</span>")
            elif ph.get("connected"):
                parts.append(f"Phone: {ph['client']} · {ph['fps']:.0f} fps")
            elif snap.source == "phone":
                parts.append("<span style='color:#ffcc70'>Phone not connected</span>")
            if hasattr(self, "phone_state"):
                self.phone_state.setText(
                    f"● CONNECTED: {ph['client']} · {ph['fps']:.0f} fps"
                    if ph.get("connected")
                    else ("○ " + (ph.get("error") or "No phone connected"))
                )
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
            text = "●  LIVE · hand momentarily lost, values holding"
        self.banner.setText(text)
        border = fg if state == State.ENGAGED else theme.LINE
        self.banner.setStyleSheet(
            f"background:{bg};color:{fg};border:1px solid {border};border-radius:5px;padding:6px"
        )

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


def _step(obj, part: str):
    if isinstance(obj, dict):
        return obj[part]
    if isinstance(obj, list):
        return obj[int(part)]
    return getattr(obj, part)


def _set_prop(w: QWidget, name: str, value: bool) -> None:
    if w.property(name) != value:
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)


def QApplicationInstance():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance()
