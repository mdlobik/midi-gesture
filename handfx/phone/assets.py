"""Vendored MediaPipe web runtime for the phone app (pinned + checksum verified).

Served from the Mac so the phone needs no internet connection on stage.
"""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

from handfx.model import MODEL_PATH, ensure_model

TASKS_VISION_VERSION = "1.2.3"
TARBALL_URL = (
    "https://registry.npmjs.org/@mediapipe/tasks-vision/-/"
    f"tasks-vision-{TASKS_VISION_VERSION}.tgz"
)
TARBALL_SHA256 = "469602650dab70256df387983ea44e85fa66020335bae85a54fa8fda062ca0a0"
WEB_ASSET_DIR = MODEL_PATH.parent / f"tasks-vision-{TASKS_VISION_VERSION}"
FILES = (
    "vision_bundle.mjs",
    "wasm/vision_wasm_internal.js",
    "wasm/vision_wasm_internal.wasm",
)


def asset_map() -> dict[str, Path]:
    """URL path under /mp/ -> local file."""
    m = {name: WEB_ASSET_DIR / name for name in FILES}
    m["hand_landmarker.task"] = MODEL_PATH
    return m


def ensure_web_assets() -> dict[str, Path]:
    ensure_model()
    if all((WEB_ASSET_DIR / f).is_file() for f in FILES):
        return asset_map()
    print(f"[handfx] downloading MediaPipe web runtime {TASKS_VISION_VERSION}", file=sys.stderr)
    data = urllib.request.urlopen(TARBALL_URL, timeout=60).read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != TARBALL_SHA256:
        raise RuntimeError(f"tasks-vision checksum mismatch: {digest}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for name in FILES:
            member = tar.getmember(f"package/{name}")
            out = WEB_ASSET_DIR / name
            out.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(member)
            assert src is not None
            out.write_bytes(src.read())
    return asset_map()


if __name__ == "__main__":
    for k, v in ensure_web_assets().items():
        print(k, "->", v)
