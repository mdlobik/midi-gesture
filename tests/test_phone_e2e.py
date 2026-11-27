"""End to end: the real phone app (handfx/web) in headless Chromium with a fake
camera showing a real photo, real MediaPipe JS, real HTTPS/WSS server, real
engine. Skipped when Node + Playwright + Chromium are not installed."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from handfx.config import AppConfig, Area  # noqa: E402
from handfx.controller import State  # noqa: E402
from handfx.engine import Engine  # noqa: E402
from handfx.phone.certs import LocalTLS  # noqa: E402
from tests.test_engine import FakeMidi  # noqa: E402
from tests.test_tracker_real import _fetch  # noqa: E402

HERE = Path(__file__).parent


def _have_playwright() -> bool:
    if shutil.which("node") is None:
        return False
    r = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return r.returncode == 0


pytestmark = pytest.mark.skipif(not _have_playwright(), reason="needs node + playwright + chromium")


def test_phone_app_tracks_and_drives_the_mac_engine(tmp_path, monkeypatch):
    import handfx.phone.server as srv
    from handfx.phone.assets import ensure_web_assets

    try:
        assets = ensure_web_assets()
    except Exception as exc:
        pytest.skip(f"web assets unavailable: {exc}")
    monkeypatch.setattr(srv, "local_ipv4s", lambda: ["127.0.0.1"])

    img = cv2.resize(cv2.imread(str(_fetch("hand_landmarker/woman_hands.jpg"))), (480, 640))
    yuv = cv2.cvtColor(img, cv2.COLOR_BGR2YUV_I420)
    y4m = tmp_path / "cam.y4m"
    with open(y4m, "wb") as f:
        f.write(b"YUV4MPEG2 W480 H640 F30:1 Ip A1:1 C420jpeg\n")
        for _ in range(30):
            f.write(b"FRAME\n" + yuv.tobytes())

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    cfg = AppConfig()
    cfg.camera.source = "phone"
    cfg.control.area = Area(0.05, 0.05, 0.95, 0.8)
    snaps = []
    eng = Engine(cfg, midi_factory=FakeMidi, on_snapshot=snaps.append)
    link = srv.PhoneLink(
        port=port, token="e2e", tls=LocalTLS(tmp_path / "tls"), assets=assets,
        on_frame=eng.phone_frame, on_command=lambda c, a: eng.post(c, a), host="127.0.0.1",
    )
    link.start()
    assert link.error is None, link.error
    eng.phone = link
    eng.start()
    try:
        r = subprocess.run(
            ["node", str(HERE / "e2e" / "phone.js"), f"https://127.0.0.1:{port}/#k=e2e",
             str(y4m), str(tmp_path / "phone.png")],
            capture_output=True, text=True, timeout=150,
        )
    finally:
        eng.stop()
    assert r.returncode == 0, r.stderr[-2000:]
    page = json.loads(r.stdout.splitlines()[0])
    assert page["startHidden"], page
    # arm tapped on the phone reached the Mac (and the still open hand may already be engaging)
    assert page["banner"].startswith(("Armed", "Engaging", "● LIVE")), page
    assert page["conn"].startswith("Mac"), page

    with_hands = [sn for sn in snaps if len(sn.draw) == 2]
    assert with_hands, "Mac never received both hands from the phone"
    last = with_hands[-1]
    labels = {lbl: sum(p[1] for p in pts) / 21 for lbl, pts in last.draw}
    assert labels["Right"] < labels["Left"]  # her right hand is the raised one
    assert last.status.state in (State.IDLE, State.DWELL, State.ENGAGED)
