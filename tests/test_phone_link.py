"""Real HTTPS/WSS server round trips (certificate chain verified, not ignored)."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import time

import aiohttp
import pytest

from handfx.phone.certs import LocalTLS
from handfx.phone.server import PhoneLink
from tests.phone_helpers import frame_msg, hand_payload


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p if p < 65000 else free_port()


@pytest.fixture
def link(tmp_path, monkeypatch):
    monkeypatch.setattr("handfx.phone.server.local_ipv4s", lambda: ["127.0.0.1"])
    assets_dir = tmp_path / "mp"
    (assets_dir / "wasm").mkdir(parents=True)
    (assets_dir / "vision_bundle.mjs").write_text("export const ok = 1;")
    (assets_dir / "wasm" / "vision_wasm_internal.wasm").write_bytes(b"\0asm\1\0\0\0")
    frames, cmds = [], []
    port = free_port()
    lk = PhoneLink(
        port=port, token="secret-token", tls=LocalTLS(tmp_path / "tls"),
        assets={"vision_bundle.mjs": assets_dir / "vision_bundle.mjs",
                "wasm/vision_wasm_internal.wasm": assets_dir / "wasm" / "vision_wasm_internal.wasm"},
        on_frame=lambda f, arr, cid: frames.append((f, arr, cid)),
        on_command=lambda c, a: cmds.append((c, a)), host="127.0.0.1",
    )
    lk.start()
    assert lk.error is None, lk.error
    lk.frames, lk.cmds = frames, cmds
    lk.ssl_client = ssl.create_default_context(cafile=str(lk.tls.ca_cert_path))
    yield lk
    lk.stop()


def run(coro):
    return asyncio.run(coro)


def test_static_app_assets_and_setup_page(link):
    async def go():
        base = f"https://127.0.0.1:{link.port}"
        async with aiohttp.ClientSession() as s:
            async with s.get(base + "/", ssl=link.ssl_client) as r:
                assert r.status == 200 and "HandFX" in await r.text()
            for path, ctype in (("/app.js", "text/javascript"), ("/sw.js", "text/javascript"),
                                ("/manifest.webmanifest", "application/manifest+json"),
                                ("/mp/vision_bundle.mjs", "text/javascript"),
                                ("/mp/wasm/vision_wasm_internal.wasm", "application/wasm")):
                async with s.get(base + path, ssl=link.ssl_client) as r:
                    assert r.status == 200, path
                    assert r.headers["Content-Type"].startswith(ctype), (path, r.headers["Content-Type"])
            for bad in ("/..%2Fserver.py", "/mp/../../etc/passwd", "/mp/nope.js"):
                async with s.get(base + bad, ssl=link.ssl_client) as r:
                    assert r.status == 404, bad
            setup = f"http://127.0.0.1:{link.port + 1}"
            async with s.get(setup + "/") as r:
                html = await r.text()
                assert "Download certificate" in html and "#k=secret-token" in html
            async with s.get(setup + "/handfx-ca.crt") as r:
                assert r.headers["Content-Type"] == "application/x-x509-ca-cert"
                from cryptography import x509
                x509.load_der_x509_certificate(await r.read())
    run(go())


def test_websocket_pairing_frames_commands_and_status(link):
    async def go():
        url = f"wss://127.0.0.1:{link.port}/ws"
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(url, ssl=link.ssl_client) as ws:  # wrong code
                await ws.send_json({"type": "hello", "token": "guess"})
                msg = await ws.receive_json()
                assert msg["error"] == "pairing"
                await ws.receive()
                assert ws.close_code == 4001
            async with s.ws_connect(url, ssl=link.ssl_client) as ws:
                await ws.send_json({"type": "hello", "token": "secret-token", "client": "SM-S911B"})
                assert (await ws.receive_json())["type"] == "welcome"
                await ws.send_json(frame_msg(1234.0, [hand_payload(0.6, 0.3)]))
                await ws.send_json({"type": "cmd", "cmd": "mode", "arg": "reverb"})
                await ws.send_json({"type": "cmd", "cmd": "explode"})
                err = await ws.receive_json()
                assert err["type"] == "error"
                await ws.send_json({"type": "ping", "t": 42})
                assert (await ws.receive_json()) == {"type": "pong", "t": 42}
                for _ in range(50):
                    if link.frames:
                        break
                    await asyncio.sleep(0.02)
                assert link.info()["connected"] and link.info()["client"] == "SM-S911B"
                link.broadcast({"type": "status", "state": "idle"})
                assert (await ws.receive_json()) == {"type": "status", "state": "idle"}
        await asyncio.sleep(0.1)
        assert not link.info()["connected"]
    run(go())
    f, arrival, cid = link.frames[0]
    assert f.ts_ms == 1234.0 and len(f.hands) == 1 and arrival <= time.monotonic()
    assert link.cmds == [("mode", "reverb")]


def test_newest_phone_takes_over_and_old_frames_are_ignored(link):
    async def go():
        url = f"wss://127.0.0.1:{link.port}/ws"
        async with aiohttp.ClientSession() as s:
            a = await s.ws_connect(url, ssl=link.ssl_client)
            await a.send_json({"type": "hello", "token": "secret-token", "client": "old"})
            await a.receive_json()
            b = await s.ws_connect(url, ssl=link.ssl_client)  # reconnect after a Wi-Fi blip
            await b.send_json({"type": "hello", "token": "secret-token", "client": "new"})
            await b.receive_json()
            await a.send_json(frame_msg(1.0, []))
            await b.send_json(frame_msg(2.0, []))
            await asyncio.sleep(0.2)
            await a.close()
            await b.close()
    run(go())
    assert [f.ts_ms for f, _, _ in link.frames] == [2.0]


def test_repairing_disconnects_old_phones(link):
    async def go():
        url = f"wss://127.0.0.1:{link.port}/ws"
        async with aiohttp.ClientSession() as s:
            ws = await s.ws_connect(url, ssl=link.ssl_client)
            await ws.send_json({"type": "hello", "token": "secret-token"})
            await ws.receive_json()
            link.set_token("fresh")
            msg = await asyncio.wait_for(ws.receive(), 3)
            assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING)
    run(go())
