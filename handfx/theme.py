"""Neon-HUD visual theme: dark plum surfaces, pink linework, glowing hands.

Safety colours are kept apart from the pink brand colour on purpose:
LIVE is a hot red full-width banner, ARMED is mint, ENGAGING is amber,
DISARMED is dusty mauve, so "gestures can affect audio" is never ambiguous.
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont

from handfx.controller import State

BG = "#14070f"  # window
PANEL = "#1f0b18"  # cards / inputs
PANEL_HI = "#2c1024"  # hover / checked
LINE = "#5a2448"  # hairlines
TEXT = "#f3dbe8"
TEXT_DIM = "#a77f95"
PINK = "#ff4fa0"  # brand accent, hand skeleton
PINK_SOFT = "#ff8cc4"
GOLD = "#ffd36b"  # anchor→palm vector
LIVE_RED = "#ff2d3d"

STATE_COLOR = {
    State.DISARMED: QColor("#8a6a80"),
    State.IDLE: QColor("#4fe3c1"),
    State.DWELL: QColor("#ffb340"),
    State.ENGAGED: QColor(LIVE_RED),
}

BANNER = {
    State.DISARMED: ("DISARMED · gestures cannot change audio", "#24111d", "#b493a6"),
    State.IDLE: ("ARMED · hold an open hand still in the zone to engage", "#0d2a25", "#7ff5d8"),
    State.DWELL: ("ENGAGING… keep the open hand still", "#3a2405", "#ffcc70"),
    State.ENGAGED: ("●  LIVE · your hand is controlling audio", LIVE_RED, "#ffffff"),
}


def mono(size: int, bold: bool = False) -> QFont:
    f = QFont("Menlo")
    f.setStyleHint(QFont.Monospace)
    f.setPointSize(size)
    f.setBold(bold)
    f.setLetterSpacing(QFont.PercentageSpacing, 108)
    return f


def qcolor(hex_: str, alpha: int = 255) -> QColor:
    c = QColor(hex_)
    c.setAlpha(alpha)
    return c


STYLESHEET = f"""
QMainWindow, QWidget {{ background: {BG}; color: {TEXT}; }}
QLabel {{ background: transparent; }}
QToolTip {{ background: {PANEL_HI}; color: {TEXT}; border: 1px solid {PINK}; }}
QPushButton {{
    background: {PANEL}; color: {TEXT}; border: 1px solid {LINE};
    border-radius: 4px; padding: 6px 10px; font-family: Menlo, monospace;
    letter-spacing: 1px;
}}
QPushButton:hover {{ border-color: {PINK}; background: {PANEL_HI}; }}
QPushButton:checked {{ background: {PINK}; color: #1a0612; border-color: {PINK}; font-weight: bold; }}
QPushButton#learn {{ padding: 3px 6px; font-size: 10px; color: {TEXT_DIM}; }}
QPushButton#learn[solo="true"] {{ background: #ffb340; color: #1a0612; border-color: #ffb340; }}
QPushButton#arm[armed="true"] {{ background: #0d2a25; color: #7ff5d8; border: 1px solid #4fe3c1; }}
QPushButton#arm[armed="false"] {{ background: {PANEL}; color: {TEXT_DIM}; border: 1px solid {LINE}; }}
QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 4px; top: -1px; }}
QTabBar::tab {{
    background: {BG}; color: {TEXT_DIM}; padding: 6px 12px; border: 1px solid transparent;
    font-family: Menlo, monospace; text-transform: uppercase;
}}
QTabBar::tab:selected {{ color: {PINK}; border-bottom: 2px solid {PINK}; }}
QSpinBox, QDoubleSpinBox, QComboBox, QLineEdit, QPlainTextEdit {{
    background: {PANEL}; color: {TEXT}; border: 1px solid {LINE}; border-radius: 3px;
    padding: 3px 6px; selection-background-color: {PINK}; font-family: Menlo, monospace;
}}
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {PINK}; }}
QComboBox QAbstractItemView {{ background: {PANEL}; border: 1px solid {PINK}; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {LINE}; background: {PANEL}; }}
QCheckBox::indicator:checked {{ background: {PINK}; border-color: {PINK}; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {BG}; width: 8px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QStatusBar {{ color: {TEXT_DIM}; font-family: Menlo, monospace; }}
"""
