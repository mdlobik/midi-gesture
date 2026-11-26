"""Entry point: python -m handfx"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="handfx", description=__doc__)
    ap.add_argument("--settings", type=Path, help="settings JSON path")
    ap.add_argument("--list-midi", action="store_true", help="list MIDI ports and exit")
    args = ap.parse_args(argv)

    if args.list_midi:
        import mido

        print("inputs: ", mido.get_input_names())
        print("outputs:", mido.get_output_names())
        return 0

    from PySide6.QtWidgets import QApplication

    from handfx import config as config_mod
    from handfx.camera import Camera
    from handfx.engine import Engine
    from handfx.macos import keep_awake
    from handfx.midi_io import MidiIO
    from handfx.model import ensure_model
    from handfx.tracker import HandTracker
    from handfx.ui import MainWindow

    model = ensure_model()
    cfg = config_mod.load(args.settings)
    keep_awake()

    def tracker_factory(c):
        return HandTracker(
            model,
            num_hands=c.camera.num_hands,
            min_detection_conf=c.camera.min_detection_conf,
            min_tracking_conf=c.camera.min_tracking_conf,
        )

    def engine_factory(c, on_snapshot):
        return Engine(
            c,
            camera_factory=Camera,
            tracker_factory=tracker_factory,
            midi_factory=MidiIO,
            on_snapshot=on_snapshot,
        )

    app = QApplication(sys.argv[:1])
    app.setApplicationName("HandFX")
    app.setStyle("Fusion")
    _dark_palette(app)
    win = MainWindow(cfg, engine_factory, save_path=args.settings)
    win.resize(1500, 900)
    win.show()
    return app.exec()


def _dark_palette(app) -> None:
    from PySide6.QtGui import QColor, QPalette

    pal = QPalette()
    for role, col in (
        (QPalette.Window, "#1e1e1e"),
        (QPalette.WindowText, "#e6e6e6"),
        (QPalette.Base, "#141414"),
        (QPalette.AlternateBase, "#262626"),
        (QPalette.Text, "#e6e6e6"),
        (QPalette.Button, "#2d2d2d"),
        (QPalette.ButtonText, "#e6e6e6"),
        (QPalette.Highlight, "#2b5d9e"),
        (QPalette.HighlightedText, "#ffffff"),
        (QPalette.ToolTipBase, "#2d2d2d"),
        (QPalette.ToolTipText, "#e6e6e6"),
    ):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
