"""HTTP + WebSocket server for Mode A (local, system-wide control).

One port serves both the phone web UI (plain GET) and the WebSocket endpoint (/ws).
"""

from __future__ import annotations

import asyncio
import collections
import http
import json
import logging
import mimetypes
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from .netutil import (FailureTracker, TokenBucket, is_lan_client, parse_ip, quiet_handshake_failures,
                      tokens_match)
from .profiles import PROFILE_LABELS, PROFILES, Controller, UnsupportedCommand
from .protocol import MOUSE_COMMANDS, ProtocolError, parse_command

log = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 1024
VOLUME_COMMANDS = {"volume_up", "volume_down", "mute", "set_volume"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https:; "
       "connect-src 'self' ws: wss:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class Dispatcher:
    """Runs controller commands in order on a single worker thread.

    Consecutive queued mouse moves are merged so slow backends (ydotool) keep up.
    """

    MAX_QUEUE = 200

    def __init__(self, controller: Controller, after=None):
        self.controller = controller
        self._after = after  # called on the worker thread as after(cmd) once it ran
        self._queue: collections.deque[dict] = collections.deque()
        self._cv = threading.Condition()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="input-worker", daemon=True)
        self._thread.start()

    def submit(self, cmd: dict) -> bool:
        with self._cv:
            if cmd["cmd"] == "mouse_move" and self._queue and self._queue[-1]["cmd"] == "mouse_move":
                last = self._queue[-1]
                last["dx"] += cmd["dx"]
                last["dy"] += cmd["dy"]
            elif len(self._queue) >= self.MAX_QUEUE:
                return False
            else:
                self._queue.append(dict(cmd))
            self._cv.notify()
        return True

    def _run(self):
        while True:
            with self._cv:
                while not self._queue and not self._stopped:
                    self._cv.wait()
                if self._stopped:
                    return
                cmd = self._queue.popleft()
            try:
                self.controller.handle(cmd)
            except UnsupportedCommand:
                log.info("unsupported in this mode: %s", cmd["cmd"])
            except Exception:
                log.exception("backend failed on %s", cmd)
            if self._after:
                try:
                    self._after(cmd)
                except Exception:
                    log.exception("after-hook failed")

    def join_idle(self, timeout: float = 2.0) -> None:
        """Wait until the queue is drained (used by tests)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._cv:
                if not self._queue:
                    break
            time.sleep(0.01)
        time.sleep(0.02)

    def stop(self):
        with self._cv:
            self._stopped = True
            self._cv.notify()
        self._thread.join(timeout=2)


def _load_static(web_dir: Path) -> dict[str, tuple[bytes, str]]:
    files = {}
    for path in sorted(web_dir.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix == ".webmanifest":
                ctype = "application/manifest+json"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            files["/" + path.relative_to(web_dir).as_posix()] = (path.read_bytes(), ctype)
    if "/index.html" in files:
        files["/"] = files["/index.html"]
    return files


def _response(status: http.HTTPStatus, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
              extra=()) -> Response:
    headers = Headers([
        ("Content-Type", ctype),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),  # the token lives in the page URL
        ("Connection", "close"),
        *extra,
    ])
    return Response(status.value, status.phrase, headers, body)


class RemoteServer:
    def __init__(self, controller: Controller, token: str, web_dir: Path, *,
                 extra_networks=(), allowed_origins=(), max_clients: int = 4,
                 cmd_rate: float = 15, cmd_burst: float = 30,
                 mouse_rate: float = 120, mouse_burst: float = 120):
        self.controller = controller
        self.token = token
        self.static = _load_static(web_dir)
        self.extra_networks = tuple(extra_networks)
        self.allowed_origins = set(allowed_origins)
        self.max_clients = max_clients
        self.limits = (cmd_rate, cmd_burst, mouse_rate, mouse_burst)
        self.failures = FailureTracker(max_failures=10)  # the UI re-checks via /auth, so ~5 typos
        self.clients: set[ServerConnection] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._volume_timer: asyncio.TimerHandle | None = None
        self.dispatcher = Dispatcher(controller, after=self._after_command)
        quiet_handshake_failures()

    # ---- HTTP side -------------------------------------------------------------------

    def _origin_ok(self, request: Request) -> bool:
        origin = request.headers.get("Origin")
        if origin is None:
            return True  # non-browser client
        if origin in self.allowed_origins:
            return True
        return urlsplit(origin).netloc.lower() == (request.headers.get("Host") or "").lower()

    def _check_auth(self, ip: str, query: dict) -> Response | None:
        if self.failures.is_locked(ip):
            return _response(http.HTTPStatus.TOO_MANY_REQUESTS, b"Too many wrong PINs; try again in 5 minutes.\n")
        token = (query.get("token") or [None])[0]
        if not tokens_match(token, self.token):
            self.failures.record_failure(ip)
            log.warning("rejected connection from %s: bad or missing token", ip)
            return _response(http.HTTPStatus.UNAUTHORIZED, b"Bad or missing PIN.\n")
        self.failures.record_success(ip)
        return None

    def process_request(self, connection: ServerConnection, request: Request):
        ip = str(parse_ip(connection.remote_address[0]))
        if not is_lan_client(ip, self.extra_networks):
            log.warning("refused non-LAN client %s", ip)
            return _response(http.HTTPStatus.FORBIDDEN, b"LAN clients only.\n")

        url = urlsplit(request.path)
        query = parse_qs(url.query)

        if url.path == "/ws":
            if not self._origin_ok(request):
                log.warning("refused WebSocket from %s with foreign Origin %s", ip, request.headers.get("Origin"))
                return _response(http.HTTPStatus.FORBIDDEN, b"Bad origin.\n")
            if len(self.clients) >= self.max_clients:
                return _response(http.HTTPStatus.SERVICE_UNAVAILABLE, b"Too many phones connected.\n")
            return self._check_auth(ip, query)  # None -> continue with the upgrade

        if url.path == "/auth":  # lets the UI explain *why* a WebSocket failed
            return self._check_auth(ip, query) or _response(http.HTTPStatus.NO_CONTENT)

        if url.path == "/info.json":
            body = json.dumps({"mode": "local", "app": "remote-potato"}).encode()
            return _response(http.HTTPStatus.OK, body, "application/json")

        if url.path in self.static:
            body, ctype = self.static[url.path]
            return _response(http.HTTPStatus.OK, body, ctype, [("Content-Security-Policy", CSP)])

        return _response(http.HTTPStatus.NOT_FOUND, b"Not found.\n")

    # ---- WebSocket side --------------------------------------------------------------

    def _hello(self) -> dict:
        return {
            "t": "hello", "mode": "local",
            "profile": self.controller.profile,
            "profiles": PROFILE_LABELS,
            "caps": self.controller.caps,
            "backend": self.controller.backend.name,
        }

    def _broadcast(self, msg: dict) -> None:
        data = json.dumps(msg)
        for ws in list(self.clients):
            asyncio.ensure_future(self._safe_send(ws, data))

    @staticmethod
    async def _safe_send(ws, data: str) -> None:
        try:
            await ws.send(data)
        except ConnectionClosed:
            pass

    def _after_command(self, cmd: dict) -> None:
        # Runs on the worker thread. Report system volume after volume commands, if readable.
        if cmd["cmd"] in VOLUME_COMMANDS and self._loop is not None and self.controller.volume is not None:
            self._loop.call_soon_threadsafe(self._schedule_volume_refresh)

    def _schedule_volume_refresh(self) -> None:
        # Debounced: holding the volume button only triggers one read once it settles.
        if self._volume_timer is not None:
            self._volume_timer.cancel()
        self._volume_timer = self._loop.call_later(
            0.2, lambda: asyncio.ensure_future(self._refresh_volume()))

    async def _refresh_volume(self) -> None:
        self._volume_timer = None
        vol = await asyncio.to_thread(self.controller.read_volume)
        if vol is not None:
            self._broadcast({"t": "status", "volume": vol[0], "muted": vol[1]})

    async def handler(self, ws: ServerConnection) -> None:
        ip = ws.remote_address[0]
        cmd_rate, cmd_burst, mouse_rate, mouse_burst = self.limits
        cmd_bucket = TokenBucket(cmd_rate, cmd_burst)
        mouse_bucket = TokenBucket(mouse_rate, mouse_burst)
        last_error = 0.0

        async def error(code: str, detail: str = "") -> None:
            nonlocal last_error
            now = time.monotonic()
            if now - last_error < 1.0:  # don't let error replies become a flood themselves
                return
            last_error = now
            await ws.send(json.dumps({"t": "error", "code": code, "detail": detail}))

        self.clients.add(ws)
        log.info("phone connected from %s (%d connected)", ip, len(self.clients))
        try:
            await ws.send(json.dumps(self._hello()))
            vol = await asyncio.to_thread(self.controller.read_volume)
            if vol is not None:
                await ws.send(json.dumps({"t": "status", "volume": vol[0], "muted": vol[1]}))

            async for raw in ws:
                if not isinstance(raw, str):
                    await error("bad_request", "text frames only")
                    continue
                try:
                    msg = json.loads(raw)
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    await error("bad_json")
                    continue

                kind = msg.get("t")
                if kind == "ping":
                    await ws.send('{"t":"pong"}')
                elif kind == "profile":
                    profile = msg.get("profile")
                    if profile not in PROFILES:
                        await error("bad_request", "unknown profile")
                        continue
                    self.controller.set_profile(profile)
                    log.info("profile -> %s", PROFILE_LABELS[profile])
                    self._broadcast({"t": "profile", "profile": profile})
                elif kind == "cmd":
                    try:
                        cmd = parse_command(msg)
                    except ProtocolError as exc:
                        await error(exc.code, exc.detail)
                        continue
                    bucket = mouse_bucket if cmd["cmd"] in MOUSE_COMMANDS else cmd_bucket
                    if not bucket.allow():
                        await error("rate_limited")
                        continue
                    if cmd["cmd"] != "mouse_move":
                        log.debug("cmd from %s: %s", ip, cmd)
                    if not self.dispatcher.submit(cmd):
                        await error("busy")
                else:
                    await error("unknown_type", str(kind)[:32])
        except ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)
            log.info("phone disconnected from %s (%d connected)", ip, len(self.clients))

    async def serve(self, host: str, port: int, ssl_context=None, ready: asyncio.Future | None = None):
        self._loop = asyncio.get_running_loop()
        async with serve(self.handler, host, port, process_request=self.process_request,
                         max_size=MAX_MESSAGE_BYTES, ssl=ssl_context,
                         ping_interval=20, ping_timeout=20) as server:
            if ready is not None:
                ready.set_result(server)
            await server.serve_forever()

    def close(self):
        self.dispatcher.stop()
        self.controller.backend.close()
