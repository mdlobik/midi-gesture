"""Build and start the phone link for a running engine."""

from __future__ import annotations

import sys

from handfx import config as config_mod
from handfx.phone.assets import ensure_web_assets
from handfx.phone.certs import LocalTLS
from handfx.phone.server import PhoneLink


def start_phone_link(cfg, engine) -> PhoneLink | None:
    try:
        assets = ensure_web_assets()
    except Exception as exc:  # offline first run: Mac webcam mode still works
        print(f"[handfx] phone app unavailable (assets): {exc}", file=sys.stderr)
        return None
    tls = LocalTLS(config_mod.settings_path().parent / "tls")
    link = PhoneLink(
        port=cfg.phone.port,
        token=cfg.phone.token,
        tls=tls,
        assets=assets,
        on_frame=engine.phone_frame,
        on_command=lambda cmd, arg: engine.post(cmd, arg),
    )
    link.start()
    return link
