"""Build the standalone phone app for GitHub Pages into docs/phone/.

    python tools/build_pages.py            # regenerate docs/phone/
    python tools/build_pages.py --check    # fail if docs/phone/ is stale

The Pages copy runs the gesture logic on the phone (no Mac, no MIDI) and loads
the pinned MediaPipe runtime + model from public CDNs, cached offline by the
service worker after the first visit.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "handfx" / "web"
OUT = ROOT / "docs" / "phone"
CDN_ASSETS = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@1.2.3"
CDN_MODEL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/1/hand_landmarker.task"
)
FILES = ("index.html", "app.js", "controller.js", "style.css", "sw.js",
         "manifest.webmanifest", "icon-192.png", "icon-512.png")


def render(assets: str = CDN_ASSETS, model: str = CDN_MODEL) -> dict[str, bytes]:
    out = {}
    for name in FILES:
        data = (WEB / name).read_bytes()
        if name == "index.html":
            conf = json.dumps({"standalone": True, "assets": assets, "model": model})
            tag = f"<script>window.HANDFX = {conf};</script>"
            data = data.decode().replace("<!--HANDFX_CONFIG-->", tag).encode()
        out[name] = data
    return out


def build(out_dir: Path = OUT, **kw) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in render(**kw).items():
        (out_dir / name).write_bytes(data)


def stale(out_dir: Path = OUT) -> list[str]:
    return [n for n, d in render().items() if not (out_dir / n).exists() or (out_dir / n).read_bytes() != d]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        bad = stale()
        if bad:
            print("docs/phone is stale:", ", ".join(bad), "- run python tools/build_pages.py")
            sys.exit(1)
        print("docs/phone is up to date")
    else:
        build()
        print(f"built {OUT}")
