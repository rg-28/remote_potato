"""Remote Potato relay (Mode B).

Pairs one browser extension with one phone by a short pairing code and forwards
commands (phone -> extension) and player status (extension -> phone).
Also serves the phone web UI, so a phone only needs https://<relay>/?code=XXXXXX.

Run behind a TLS-terminating proxy when hosted publicly (see README).
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import http
import json
import logging
import mimetypes
import os
import re
import secrets
import ssl
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))  # shared protocol + helpers
from remote_server.netutil import TOKEN_ALPHABET, FailureTracker, TokenBucket, quiet_handshake_failures  # noqa: E402
from remote_server.protocol import MOUSE_COMMANDS, ProtocolError, parse_command  # noqa: E402

log = logging.getLogger("relay")

CODE_LEN = 6
CODE_RE = re.compile(f"^[{TOKEN_ALPHABET}]{{{CODE_LEN}}}$")
EXT_CAPS = ["play_pause", "play", "pause", "volume_up", "volume_down", "mute", "seek", "seek_to",
            "next", "prev", "fullscreen", "set_volume", "skip", "status"]
STATUS_FIELDS = {"paused": bool, "volume": (int, float), "muted": bool, "time": (int, float),
                 "duration": (int, float), "title": str, "site": str, "fullscreen": bool,
                 "canSkip": bool, "artwork": str, "artist": str}
MAX_ARTWORK_URL = 600
FORWARDED_EXT_ERRORS = {"no_video", "no_tab", "failed", "unsupported", "no_skip"}
CLOSE_REPLACED = 4000
CLOSE_ROOM_GONE = 4004
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https:; "
       "connect-src 'self' ws: wss:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


@dataclass
class Room:
    code: str
    secret: str
    ext: ServerConnection | None = None
    phone: ServerConnection | None = None
    ext_left_at: float | None = None
    last_status: dict | None = None
    created: float = field(default_factory=time.monotonic)


def new_code() -> str:
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(CODE_LEN))


def sanitize_status(msg: dict) -> dict:
    out = {"t": "status"}
    for key, types in STATUS_FIELDS.items():
        value = msg.get(key)
        if isinstance(value, types) and not (types is not bool and isinstance(value, bool)):
            out[key] = value[:200] if isinstance(value, str) else value
    # Artwork is shown on the phone: only plain https image URLs, never data:/javascript:/http.
    art = msg.get("artwork")
    if isinstance(art, str) and art.startswith("https://") and len(art) <= MAX_ARTWORK_URL \
            and not any(c in art for c in '"\'\\<> \n\r'):
        out["artwork"] = art
    else:
        out.pop("artwork", None)
    return out


def _response(status: http.HTTPStatus, body: bytes = b"", ctype="text/plain; charset=utf-8", extra=()):
    headers = Headers([
        ("Content-Type", ctype), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"), ("Connection", "close"), *extra,
    ])
    return Response(status.value, status.phrase, headers, body)


class Relay:
    def __init__(self, web_dir: Path, *, public_url: str | None = None, trust_proxy: bool = False,
                 max_rooms: int = 5000, grace_seconds: float = 600, peer_grace: float = 5,
                 max_conns_per_ip: int = 20,
                 phone_rate: float = 15, phone_burst: float = 30):
        self.static = self._load_static(web_dir)
        self.public_url = public_url.rstrip("/") if public_url else None
        self.trust_proxy = trust_proxy
        self.max_rooms = max_rooms
        self.grace_seconds = grace_seconds
        self.peer_grace = peer_grace
        self.max_conns_per_ip = max_conns_per_ip
        self.phone_limits = (phone_rate, phone_burst)
        self.rooms: dict[str, Room] = {}
        self.failures = FailureTracker(max_failures=20, window=300, lockout=600)
        self.register_buckets: dict[str, TokenBucket] = {}
        self.conns_per_ip: dict[str, int] = {}
        quiet_handshake_failures()

    @staticmethod
    def _load_static(web_dir: Path):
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

    # ---- helpers ---------------------------------------------------------------------

    def client_ip(self, connection: ServerConnection, request: Request | None = None) -> str:
        request = request or connection.request
        if self.trust_proxy and request is not None:
            fwd = request.headers.get("X-Forwarded-For")
            if fwd:
                return fwd.split(",")[0].strip()
        return connection.remote_address[0]

    def base_url(self, request: Request) -> str:
        if self.public_url:
            return self.public_url
        proto = "http"
        if self.trust_proxy:
            proto = request.headers.get("X-Forwarded-Proto", proto).split(",")[0].strip()
        return f"{proto}://{request.headers.get('Host', 'localhost')}"

    @staticmethod
    async def send(ws: ServerConnection | None, msg: dict) -> None:
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg))
        except ConnectionClosed:
            pass

    def phone_url(self, request: Request, code: str) -> str:
        return f"{self.base_url(request)}/{code}"  # short link, redirects to /?code=CODE

    # ---- HTTP ------------------------------------------------------------------------

    def process_request(self, connection: ServerConnection, request: Request):
        ip = self.client_ip(connection, request)
        url = urlsplit(request.path)
        query = parse_qs(url.query)
        code = ((query.get("code") or [""])[0]).strip().upper()

        if url.path in ("/ws/ext", "/ws/phone"):
            if self.conns_per_ip.get(ip, 0) >= self.max_conns_per_ip:
                return _response(http.HTTPStatus.TOO_MANY_REQUESTS, b"Too many connections.\n")
            if url.path == "/ws/phone":
                return self._check_code(ip, code)
            return None

        if url.path == "/pair-check":
            return self._check_code(ip, code) or _response(http.HTTPStatus.NO_CONTENT)

        if url.path == "/qr.svg":
            if not CODE_RE.match(code):
                return _response(http.HTTPStatus.BAD_REQUEST, b"Bad code.\n")
            return _response(http.HTTPStatus.OK, self._qr_svg(self.phone_url(request, code)), "image/svg+xml")

        if url.path == "/healthz":
            return _response(http.HTTPStatus.OK, b"ok\n")

        # Short link: https://relay/K7M2QX -> the phone UI for that code (easy to type or bookmark).
        short = url.path[1:].upper()
        if CODE_RE.match(short):
            return _response(http.HTTPStatus.FOUND, b"", extra=[("Location", f"/?code={short}")])

        if url.path == "/info.json":
            return _response(http.HTTPStatus.OK, b'{"mode":"relay","app":"remote-potato"}', "application/json")

        if url.path in self.static:
            body, ctype = self.static[url.path]
            return _response(http.HTTPStatus.OK, body, ctype, [("Content-Security-Policy", CSP)])
        return _response(http.HTTPStatus.NOT_FOUND, b"Not found.\n")

    def _check_code(self, ip: str, code: str):
        if self.failures.is_locked(ip):
            return _response(http.HTTPStatus.TOO_MANY_REQUESTS, b"Too many wrong codes; try later.\n")
        if not CODE_RE.match(code) or code not in self.rooms:
            self.failures.record_failure(ip)
            return _response(http.HTTPStatus.NOT_FOUND, b"Unknown pairing code.\n")
        return None

    @staticmethod
    def _qr_svg(data: str) -> bytes:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathFillImage, border=2, box_size=10)
        return img.to_string()

    # ---- WebSocket -------------------------------------------------------------------

    async def handler(self, ws: ServerConnection) -> None:
        ip = self.client_ip(ws)
        self.conns_per_ip[ip] = self.conns_per_ip.get(ip, 0) + 1
        try:
            path = urlsplit(ws.request.path).path
            if path == "/ws/ext":
                await self.handle_ext(ws, ip)
            else:
                await self.handle_phone(ws, ip)
        except ConnectionClosed:
            pass
        finally:
            self.conns_per_ip[ip] -= 1
            if not self.conns_per_ip[ip]:
                del self.conns_per_ip[ip]

    async def handle_ext(self, ws: ServerConnection, ip: str) -> None:
        try:
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        except (asyncio.TimeoutError, ValueError, TypeError):
            await ws.close(1008, "register first")
            return
        if not isinstance(first, dict) or first.get("t") != "register":
            await ws.close(1008, "register first")
            return
        bucket = self.register_buckets.setdefault(ip, TokenBucket(rate=10 / 60, burst=10))
        if not bucket.allow():
            await ws.close(1013, "registering too often")
            return

        room = self._claim_room(first.get("code"), first.get("secret"))
        if room is None:
            await ws.close(1013, "relay full")
            return
        old_ext, room.ext, room.ext_left_at = room.ext, ws, None
        if old_ext is not None and old_ext is not ws:
            await old_ext.close(CLOSE_REPLACED, "extension reconnected elsewhere")
        log.info("extension registered room %s from %s", room.code, ip)
        await self.send(ws, {"t": "registered", "code": room.code, "secret": room.secret,
                             "phoneUrl": self.phone_url(ws.request, room.code), "peer": room.phone is not None})
        await self.send(room.phone, {"t": "peer", "connected": True})

        status_bucket = TokenBucket(rate=10, burst=20)
        try:
            async for raw in ws:
                if room.ext is not ws:
                    break  # replaced
                try:
                    msg = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("t")
                if kind == "status":
                    if status_bucket.allow():
                        room.last_status = sanitize_status(msg)
                        await self.send(room.phone, room.last_status)
                elif kind == "error" and msg.get("code") in FORWARDED_EXT_ERRORS:
                    await self.send(room.phone, {"t": "error", "code": msg["code"]})
                elif kind == "ping":
                    await self.send(ws, {"t": "pong"})
                elif kind == "new_code":
                    room = await self._rotate_code(room)
                    await self.send(ws, {"t": "registered", "code": room.code, "secret": room.secret,
                                         "phoneUrl": self.phone_url(ws.request, room.code), "peer": False})
        finally:
            if room.ext is ws:
                room.ext = None
                room.ext_left_at = time.monotonic()
                log.info("extension left room %s", room.code)
                asyncio.ensure_future(self._announce_ext_gone(room, room.ext_left_at))

    async def _announce_ext_gone(self, room: Room, left_at: float) -> None:
        # MV3 service workers / event pages get restarted; they reconnect within a second or two.
        # Only tell the phone if the extension stays away.
        if self.peer_grace:
            await asyncio.sleep(self.peer_grace)
        if room.ext is None and room.ext_left_at == left_at:
            room.last_status = None
            await self.send(room.phone, {"t": "peer", "connected": False})

    def _claim_room(self, code, secret) -> Room | None:
        if isinstance(code, str) and isinstance(secret, str) and CODE_RE.match(code) and len(secret) <= 64:
            room = self.rooms.get(code)
            if room is not None and hmac.compare_digest(room.secret.encode(), secret.encode()):
                return room
            if room is None and len(secret) >= 16:
                # Relay restarted: let the extension keep its code so the phone's bookmark still works.
                room = self.rooms[code] = Room(code, secret)
                return room
        if len(self.rooms) >= self.max_rooms:
            return None
        while (code := new_code()) in self.rooms:
            pass
        room = self.rooms[code] = Room(code, secrets.token_urlsafe(24))
        return room

    async def _rotate_code(self, room: Room) -> Room:
        del self.rooms[room.code]
        phone = room.phone
        room.phone = None
        if phone is not None:
            await self.send(phone, {"t": "error", "code": "room_closed"})
            await phone.close(CLOSE_ROOM_GONE, "pairing code changed")
        while (code := new_code()) in self.rooms:
            pass
        room.code, room.secret = code, secrets.token_urlsafe(24)
        self.rooms[code] = room
        log.info("room rotated to %s", code)
        return room

    async def handle_phone(self, ws: ServerConnection, ip: str) -> None:
        code = parse_qs(urlsplit(ws.request.path).query).get("code", [""])[0].strip().upper()
        room = self.rooms.get(code)
        if room is None:  # vanished between handshake check and now
            await ws.close(CLOSE_ROOM_GONE, "unknown code")
            return
        self.failures.record_success(ip)
        old_phone, room.phone = room.phone, ws
        if old_phone is not None:
            await self.send(old_phone, {"t": "error", "code": "replaced"})
            await old_phone.close(CLOSE_REPLACED, "another phone connected")
        log.info("phone joined room %s from %s", code, ip)
        await self.send(ws, {"t": "hello", "mode": "relay", "caps": EXT_CAPS, "peer": room.ext is not None})
        if room.last_status:
            await self.send(ws, room.last_status)
        await self.send(room.ext, {"t": "peer", "connected": True})

        bucket = TokenBucket(*self.phone_limits)
        last_error = 0.0

        async def error(code_: str, detail: str = "") -> None:
            nonlocal last_error
            if time.monotonic() - last_error >= 1.0:
                last_error = time.monotonic()
                await self.send(ws, {"t": "error", "code": code_, "detail": detail})

        try:
            async for raw in ws:
                if room.phone is not ws:
                    break
                try:
                    msg = json.loads(raw)
                    if not isinstance(msg, dict):
                        raise ValueError
                except (ValueError, TypeError):
                    await error("bad_json")
                    continue
                kind = msg.get("t")
                if kind == "ping":
                    await self.send(ws, {"t": "pong"})
                    continue
                if kind != "cmd":
                    await error("unknown_type", str(kind)[:32])
                    continue
                try:
                    cmd = parse_command(msg)
                except ProtocolError as exc:
                    await error(exc.code, exc.detail)
                    continue
                if cmd["cmd"] in MOUSE_COMMANDS:
                    await error("unsupported", "the touchpad needs the local server (Mode A)")
                    continue
                if not bucket.allow():
                    await error("rate_limited")
                    continue
                if room.ext is None:
                    await error("no_peer")
                    continue
                await self.send(room.ext, {"t": "cmd", **cmd})
        finally:
            if room.phone is ws:
                room.phone = None
                log.info("phone left room %s", room.code)
                await self.send(room.ext, {"t": "peer", "connected": False})

    async def reaper(self, interval: float = 60) -> None:
        """Drop rooms whose extension has been gone longer than the grace period."""
        while True:
            await asyncio.sleep(interval)
            await self.reap_once()

    async def reap_once(self) -> None:
        now = time.monotonic()
        for code, room in list(self.rooms.items()):
            if room.ext is None and room.ext_left_at is not None and now - room.ext_left_at > self.grace_seconds:
                del self.rooms[code]
                if room.phone is not None:
                    await self.send(room.phone, {"t": "error", "code": "room_closed"})
                    await room.phone.close(CLOSE_ROOM_GONE, "extension gone")
        for ip in [ip for ip, b in self.register_buckets.items() if b.allow(0) and b.tokens >= b.burst]:
            del self.register_buckets[ip]

    async def serve(self, host: str, port: int, ready: asyncio.Future | None = None, ssl_context=None) -> None:
        reaper = asyncio.create_task(self.reaper())
        try:
            async with serve(self.handler, host, port, process_request=self.process_request, ssl=ssl_context,
                             max_size=2048, ping_interval=25, ping_timeout=20) as server:
                if ready is not None:
                    ready.set_result(server)
                await server.serve_forever()
        finally:
            reaper.cancel()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Remote Potato relay (Mode B)")
    p.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    p.add_argument("--public-url", default=os.environ.get("PUBLIC_URL"),
                   help="external base URL, e.g. https://remote.example.com (used in QR codes)")
    p.add_argument("--trust-proxy", action="store_true", default=os.environ.get("TRUST_PROXY") == "1",
                   help="honour X-Forwarded-For/-Proto (only when behind your own reverse proxy)")
    p.add_argument("--cert", default=os.environ.get("TLS_CERT"),
                   help="TLS certificate (PEM) to serve https/wss directly, without a proxy")
    p.add_argument("--key", default=os.environ.get("TLS_KEY"), help="TLS private key (PEM)")
    p.add_argument("--web-dir", type=Path, default=Path(os.environ.get("WEB_DIR", HERE.parent / "web")))
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if bool(args.cert) != bool(args.key):
        p.error("--cert and --key must be given together")
    ssl_context = None
    if args.cert:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(args.cert, args.key)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s")
    logging.getLogger("websockets").setLevel(logging.INFO if args.verbose else logging.WARNING)
    relay = Relay(args.web_dir, public_url=args.public_url, trust_proxy=args.trust_proxy)
    log.info("relay listening on %s:%d (public url: %s)", args.host, args.port, args.public_url or "from Host header")
    try:
        asyncio.run(relay.serve(args.host, args.port, ssl_context=ssl_context))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
