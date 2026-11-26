"""HTTPS + secure WebSocket server for the phone app (aiohttp, own thread).

https://<mac-ip>:<port>/       the phone app (PWA) and its MediaPipe assets
wss://<mac-ip>:<port>/ws       landmarks in, HUD status out
http://<mac-ip>:<port+1>/      one-time setup page: download the HandFX CA
"""

from __future__ import annotations

import asyncio
import hmac
import json
import mimetypes
import secrets
import ssl
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from aiohttp import WSMsgType, web

from handfx.phone.certs import LocalTLS, local_ipv4s
from handfx.phone.protocol import Frame, ProtocolError, parse_command, parse_frame

mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/manifest+json", ".webmanifest")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

OnFrame = Callable[[Frame, float, int], None]  # frame, arrival (monotonic), client id
OnCommand = Callable[[str, object], None]


def new_token() -> str:
    return secrets.token_urlsafe(9)


class PhoneLink:
    def __init__(
        self,
        port: int,
        token: str,
        tls: LocalTLS,
        assets: dict[str, Path],  # url path under /mp/ -> local file
        on_frame: OnFrame,
        on_command: OnCommand,
        web_dir: Path = WEB_DIR,
        host: str = "0.0.0.0",
    ):
        self.port = port
        self.token = token
        self.tls = tls
        self.assets = assets
        self.on_frame = on_frame
        self.on_command = on_command
        self.web_dir = web_dir
        self.host = host
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._runners: list[web.AppRunner] = []
        self._clients: dict[int, web.WebSocketResponse] = {}
        self._client_names: dict[int, str] = {}
        self._active: int | None = None
        self._next_id = 1
        self._ssl: ssl.SSLContext | None = None
        self._ips: list[str] = []
        self._frames = 0
        self._fps = 0.0
        self._fps_t = time.monotonic()
        self.last_frame_at: float | None = None
        self.error: str | None = None
        self._started = threading.Event()

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="handfx-phone", daemon=True)
        self._thread.start()
        self._started.wait(timeout=10)

    def stop(self) -> None:
        if self._loop is None:
            return
        fut = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
        try:
            fut.result(timeout=5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._startup())
        except Exception as exc:
            self.error = f"phone link could not start: {exc}"
            print(f"[handfx] {self.error}", file=sys.stderr)
            self._started.set()
            return
        self._started.set()
        self._loop.run_forever()

    async def _startup(self) -> None:
        self._ips = local_ipv4s()
        cert, key = self.tls.ensure_server_cert(self._ips)
        self._ssl = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self._ssl.load_cert_chain(str(cert), str(key))

        app = web.Application(client_max_size=1 << 20)
        app.add_routes(
            [
                web.get("/ws", self._ws),
                web.get("/mp/{name:.+}", self._asset),
                web.get("/", self._index),
                web.get("/{name:[A-Za-z0-9._-]+}", self._static),
            ]
        )
        app.on_response_prepare.append(self._headers)
        r1 = web.AppRunner(app, access_log=None)
        await r1.setup()
        await web.TCPSite(r1, self.host, self.port, ssl_context=self._ssl).start()

        setup = web.Application()
        setup.add_routes([web.get("/", self._setup_page), web.get("/handfx-ca.crt", self._ca)])
        r2 = web.AppRunner(setup, access_log=None)
        await r2.setup()
        await web.TCPSite(r2, self.host, self.port + 1).start()
        self._runners = [r1, r2]
        self._watch = asyncio.get_running_loop().create_task(self._watch_network())

    async def _shutdown(self) -> None:
        watch = getattr(self, "_watch", None)
        if watch is not None:
            watch.cancel()
        for ws in list(self._clients.values()):
            await ws.close()
        for r in self._runners:
            await r.cleanup()

    async def _watch_network(self) -> None:
        """Re-issue the server certificate if the Mac's addresses change
        (new Wi-Fi, phone hotspot). Same CA, so the phone keeps trusting it."""
        while True:
            await asyncio.sleep(15)
            ips = local_ipv4s()
            if ips != self._ips:
                self._ips = ips
                try:
                    cert, key = self.tls.ensure_server_cert(ips)
                    self._ssl.load_cert_chain(str(cert), str(key))
                except Exception as exc:
                    self.error = f"certificate update failed: {exc}"

    # ---------------------------------------------------------------- info

    def urls(self) -> list[str]:
        return [f"https://{ip}:{self.port}/#k={self.token}" for ip in self._ips]

    def setup_urls(self) -> list[str]:
        return [f"http://{ip}:{self.port + 1}/" for ip in self._ips]

    def info(self) -> dict:
        now = time.monotonic()
        if now - self._fps_t >= 1.0:
            self._fps = self._frames / (now - self._fps_t)
            self._frames, self._fps_t = 0, now
        connected = self._active is not None and self._active in self._clients
        return {
            "connected": connected,
            "client": self._client_names.get(self._active, "") if connected else "",
            "viewers": max(0, len(self._clients) - (1 if connected else 0)),
            "fps": round(self._fps, 1),
            "frame_age": None if self.last_frame_at is None else now - self.last_frame_at,
            "error": self.error,
        }

    def set_token(self, token: str) -> None:
        self.token = token
        if self._loop is not None:  # disconnect phones paired with the old code
            for ws in list(self._clients.values()):
                asyncio.run_coroutine_threadsafe(ws.close(code=4001, message=b"re-paired"), self._loop)

    # ---------------------------------------------------------------- outbound

    def broadcast(self, msg: dict) -> None:
        if self._loop is None or not self._clients:
            return
        data = json.dumps(msg, separators=(",", ":"))
        self._loop.call_soon_threadsafe(self._send_all, data)

    def _send_all(self, data: str) -> None:
        for ws in list(self._clients.values()):
            if not ws.closed:
                asyncio.ensure_future(self._safe_send(ws, data))

    @staticmethod
    async def _safe_send(ws: web.WebSocketResponse, data: str) -> None:
        try:
            await ws.send_str(data)
        except (ConnectionError, RuntimeError):
            pass

    # ---------------------------------------------------------------- handlers

    async def _headers(self, request: web.Request, response: web.StreamResponse) -> None:
        response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"

    async def _index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(self.web_dir / "index.html")

    async def _static(self, request: web.Request) -> web.StreamResponse:
        path = (self.web_dir / request.match_info["name"]).resolve()
        if path.parent != self.web_dir.resolve() or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def _asset(self, request: web.Request) -> web.StreamResponse:
        path = self.assets.get(request.match_info["name"])
        if path is None or not path.is_file():
            raise web.HTTPNotFound(text="asset missing - run ./run.command once to download it")
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "public, max-age=604800, immutable"
        return resp

    async def _setup_page(self, request: web.Request) -> web.StreamResponse:
        host = request.host.split(":")[0]
        app_url = f"https://{host}:{self.port}/#k={self.token}"
        html = SETUP_HTML.replace("{{APP}}", app_url).replace("{{FP}}", self.tls.ca_fingerprint())
        return web.Response(text=html, content_type="text/html")

    async def _ca(self, request: web.Request) -> web.StreamResponse:
        return web.Response(
            body=self.tls.ca_der(),
            content_type="application/x-x509-ca-cert",
            headers={"Content-Disposition": 'attachment; filename="handfx-ca.crt"'},
        )

    async def _ws(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=2.0, max_msg_size=1 << 18)
        await ws.prepare(request)
        try:
            first = await asyncio.wait_for(ws.receive(), timeout=5)
            hello = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, ValueError):
            hello = {}
        if hello.get("type") != "hello" or not hmac.compare_digest(
            str(hello.get("token", "")), self.token
        ):
            await ws.send_str(json.dumps({"type": "error", "error": "pairing"}))
            await ws.close(code=4001, message=b"bad pairing code")
            return ws

        cid = self._next_id
        self._next_id += 1
        self._clients[cid] = ws
        self._client_names[cid] = str(hello.get("client", "phone"))[:60]
        role = hello.get("role", "camera")
        if role == "camera":
            self._active = cid  # newest camera wins: a reconnecting phone takes over at once
        await ws.send_str(json.dumps({"type": "welcome", "id": cid, "role": role}))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                    kind = data.get("type")
                    if kind == "frame":
                        if cid != self._active:
                            continue
                        frame = parse_frame(data)
                        self._frames += 1
                        self.last_frame_at = time.monotonic()
                        self.on_frame(frame, self.last_frame_at, cid)
                    elif kind == "cmd":
                        self.on_command(*parse_command(data))
                    elif kind == "ping":
                        await ws.send_str(json.dumps({"type": "pong", "t": data.get("t")}))
                except (ValueError, ProtocolError, TypeError, AttributeError) as exc:
                    await ws.send_str(json.dumps({"type": "error", "error": str(exc)[:200]}))
        finally:
            self._clients.pop(cid, None)
            self._client_names.pop(cid, None)
            if self._active == cid:
                self._active = None
        return ws


SETUP_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HandFX phone setup</title>
<style>
body{margin:0;background:#14070f;color:#f3dbe8;font:15px/1.55 Menlo,ui-monospace,monospace;padding:20px}
h1{font:700 22px system-ui,sans-serif;margin:0 0 4px}h1 span{color:#ff4fa0}
ol{padding-left:20px}li{margin:0 0 14px}
a.b{display:block;text-align:center;padding:14px;border-radius:6px;font-weight:700;
text-decoration:none;margin:10px 0;letter-spacing:.06em}
.p{background:#ff4fa0;color:#1a0612}.s{border:1px solid #ff4fa0;color:#ff8cc4}
small{color:#a77f95}code{color:#ffd36b}
</style></head><body>
<h1>Hand<span>FX</span> phone setup</h1>
<small>One-time step on this phone. Camera access needs a secure (HTTPS) page,
and HTTPS on your local network needs this phone to trust your Mac.</small>
<ol>
<li><b>Download the HandFX certificate</b>
<a class="b p" href="/handfx-ca.crt">Download certificate</a>
<small>Fingerprint starts {{FP}}</small></li>
<li><b>Install it as a CA certificate.</b> On Samsung: Settings → Security and privacy →
More security settings → Install from device storage → <code>CA certificate</code> →
Install anyway → pick <code>handfx-ca.crt</code> from Downloads.
<small>It only lets this phone trust the HandFX server running on your own Mac.</small></li>
<li><b>Open the app</b> and add it to your home screen from Chrome's menu.
<a class="b s" href="{{APP}}">Open HandFX</a></li>
</ol>
<small>Skipping the certificate? Open the app link and choose Advanced → Proceed.
The camera should still work, but Chrome will warn every time and won't install it as an app.</small>
</body></html>"""
