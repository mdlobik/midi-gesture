"""The GitHub Pages (standalone) build: up to date with handfx/web, and the
real app in headless Chromium + fake camera goes ARMED -> LIVE on the phone
alone (no Mac)."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_pages  # noqa: E402


def test_docs_phone_is_built_from_handfx_web():
    assert build_pages.stale() == [], "run: python tools/build_pages.py"
    html = (ROOT / "docs/phone/index.html").read_text()
    assert '"standalone": true' in html and "tasks-vision@1.2.3" in html


def _have_playwright() -> bool:
    if shutil.which("node") is None:
        return False
    return subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _have_playwright(), reason="needs node + playwright + chromium")
def test_standalone_app_engages_on_the_phone_alone(tmp_path):
    cv2 = pytest.importorskip("cv2")
    from aiohttp import web

    from handfx.phone.assets import ensure_web_assets
    from tests.test_tracker_real import _fetch

    try:
        assets = ensure_web_assets()
    except Exception as exc:
        pytest.skip(f"assets unavailable: {exc}")
    site = tmp_path / "site"
    build_pages.build(site, assets="./mp", model="./mp/hand_landmarker.task")
    for rel, src in assets.items():
        dst = site / "mp" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)

    # fake camera: 1 s empty frame (clears the arm latch), then the photo
    img = cv2.resize(cv2.imread(str(_fetch("hand_landmarker/woman_hands.jpg"))), (480, 640))
    blank = cv2.cvtColor(img * 0 + 20, cv2.COLOR_BGR2YUV_I420).tobytes()
    photo = cv2.cvtColor(img, cv2.COLOR_BGR2YUV_I420).tobytes()
    y4m = tmp_path / "cam.y4m"
    with open(y4m, "wb") as f:
        f.write(b"YUV4MPEG2 W480 H640 F30:1 Ip A1:1 C420jpeg\n")
        for i in range(150):
            f.write(b"FRAME\n" + (blank if i < 30 else photo))

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = web.Application()
    app.router.add_static("/", site)
    loop = asyncio.new_event_loop()
    runner = web.AppRunner(app)

    def serve():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", port).start())
        loop.run_forever()

    threading.Thread(target=serve, daemon=True).start()
    try:
        # http://127.0.0.1 is a secure context, like https on GitHub Pages
        r = subprocess.run(["node", str(ROOT / "tests/e2e/standalone.js"), f"http://127.0.0.1:{port}/index.html",
                            str(y4m), str(tmp_path / "shot.png")], capture_output=True, text=True, timeout=150)
    finally:
        loop.call_soon_threadsafe(loop.stop)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout.splitlines()[-1])
    assert not out["errors"], out
    assert out["conn"].startswith("Standalone"), out
    assert "idle" in out["states"] and "engaged" in out["states"], out
