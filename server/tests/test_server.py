"""Integration tests: a real server on 127.0.0.1 with a dry-run backend and a real WebSocket client."""

import asyncio
import json
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from remote_server.app import RemoteServer
from remote_server.backends import DryRunBackend
from remote_server.profiles import Controller

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
TOKEN = "TESTPIN2"


class ServerTestCase(unittest.IsolatedAsyncioTestCase):
    server_kwargs: dict = {}

    async def asyncSetUp(self):
        self.backend = DryRunBackend()
        self.server = RemoteServer(Controller(self.backend), TOKEN, WEB_DIR, **self.server_kwargs)
        ready = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.server.serve("127.0.0.1", 0, ready=ready))
        ws_server = await ready
        self.port = ws_server.sockets[0].getsockname()[1]
        self.base = f"ws://127.0.0.1:{self.port}"

    async def asyncTearDown(self):
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass
        self.server.close()

    def ws(self, token=TOKEN, **kw):
        return connect(f"{self.base}/ws?token={token}", **kw)

    async def http_get(self, path):
        def get():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=3) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read()
        return await asyncio.to_thread(get)

    async def recv_json(self, ws, timeout=2):
        return json.loads(await asyncio.wait_for(ws.recv(), timeout))

    async def drain(self):
        await asyncio.sleep(0.05)
        await asyncio.to_thread(self.server.dispatcher.join_idle)


class AuthTests(ServerTestCase):
    async def test_rejects_missing_and_wrong_token(self):
        for url in (f"{self.base}/ws", f"{self.base}/ws?token=", f"{self.base}/ws?token=NOPE1234"):
            with self.assertRaises(InvalidStatus) as cm:
                async with connect(url):
                    pass
            self.assertEqual(cm.exception.response.status_code, 401, url)

    async def test_accepts_token_case_insensitively(self):
        async with self.ws(TOKEN.lower()) as ws:
            hello = await self.recv_json(ws)
        self.assertEqual(hello["t"], "hello")
        self.assertEqual(hello["mode"], "local")
        self.assertEqual(hello["profile"], "media")
        self.assertIn("mouse", hello["caps"])

    async def test_lockout_after_repeated_failures(self):
        for _ in range(self.server.failures.max_failures):
            with self.assertRaises(InvalidStatus):
                async with self.ws("BADBADBA"):
                    pass
        # Now even the right token is refused for a while.
        with self.assertRaises(InvalidStatus) as cm:
            async with self.ws():
                pass
        self.assertEqual(cm.exception.response.status_code, 429)

    async def test_foreign_origin_rejected(self):
        with self.assertRaises(InvalidStatus) as cm:
            async with self.ws(origin="http://evil.example"):
                pass
        self.assertEqual(cm.exception.response.status_code, 403)
        async with self.ws(origin=f"http://127.0.0.1:{self.port}") as ws:
            self.assertEqual((await self.recv_json(ws))["t"], "hello")

    async def test_auth_endpoint(self):
        self.assertEqual((await self.http_get(f"/auth?token={TOKEN}"))[0], 204)
        self.assertEqual((await self.http_get("/auth?token=WRONG"))[0], 401)

    async def test_non_lan_client_refused(self):
        from remote_server import app as app_mod
        orig = app_mod.is_lan_client
        app_mod.is_lan_client = lambda ip, extra=(): False
        try:
            status, _, _ = await self.http_get("/")
            self.assertEqual(status, 403)
            with self.assertRaises(InvalidStatus) as cm:
                async with self.ws():
                    pass
            self.assertEqual(cm.exception.response.status_code, 403)
        finally:
            app_mod.is_lan_client = orig


class StaticTests(ServerTestCase):
    async def test_serves_ui_with_security_headers(self):
        status, headers, body = await self.http_get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Remote Potato", body)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        status, headers, _ = await self.http_get("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["Content-Type"])

    async def test_no_path_traversal(self):
        for path in ("/../server/remote_server/app.py", "/%2e%2e/README.md", "/nope.html"):
            self.assertEqual((await self.http_get(path))[0], 404, path)

    async def test_info(self):
        status, _, body = await self.http_get("/info.json")
        self.assertEqual(json.loads(body)["mode"], "local")


class CommandTests(ServerTestCase):
    async def test_commands_reach_backend(self):
        async with self.ws() as ws:
            await self.recv_json(ws)
            for cmd in ({"cmd": "play_pause"}, {"cmd": "seek", "delta": 10}, {"cmd": "mouse_move", "dx": 4, "dy": 1}):
                await ws.send(json.dumps({"t": "cmd", **cmd}))
            await self.drain()
        self.assertEqual(self.backend.actions, [("tap", "media_play_pause", ()), ("tap", "right", ()),
                                                ("move", 4, 1)])

    async def test_profile_switch_broadcast(self):
        async with self.ws() as a, self.ws() as b:
            await self.recv_json(a)
            await self.recv_json(b)
            await a.send(json.dumps({"t": "profile", "profile": "browser"}))
            self.assertEqual(await self.recv_json(a), {"t": "profile", "profile": "browser"})
            self.assertEqual(await self.recv_json(b), {"t": "profile", "profile": "browser"})
            await b.send(json.dumps({"t": "cmd", "cmd": "play_pause"}))
            await self.drain()
        self.assertEqual(self.backend.actions, [("tap", "space", ())])

    async def test_bad_messages(self):
        async with self.ws() as ws:
            await self.recv_json(ws)
            await ws.send("not json")
            self.assertEqual((await self.recv_json(ws))["code"], "bad_json")
            await asyncio.sleep(1.05)  # error replies are throttled to 1/s
            await ws.send(json.dumps({"t": "cmd", "cmd": "format_disk"}))
            self.assertEqual((await self.recv_json(ws))["code"], "unknown_command")
            await ws.send('{"t":"ping"}')
            self.assertEqual(await self.recv_json(ws), {"t": "pong"})
        self.assertEqual(self.backend.actions, [])

    async def test_oversized_message_closes_connection(self):
        async with self.ws() as ws:
            await self.recv_json(ws)
            await ws.send(json.dumps({"t": "cmd", "cmd": "mute", "pad": "x" * 5000}))
            await asyncio.wait_for(ws.wait_closed(), 2)
            self.assertEqual(ws.close_code, 1009)  # message too big
        self.assertEqual(self.backend.actions, [])


class RateLimitTests(ServerTestCase):
    server_kwargs = {"cmd_rate": 0.01, "cmd_burst": 3, "mouse_rate": 0.01, "mouse_burst": 5}

    async def test_rate_limit(self):
        async with self.ws() as ws:
            await self.recv_json(ws)
            for _ in range(6):
                await ws.send(json.dumps({"t": "cmd", "cmd": "volume_up"}))
            self.assertEqual((await self.recv_json(ws))["code"], "rate_limited")
            # mouse has its own budget
            for _ in range(5):
                await ws.send(json.dumps({"t": "cmd", "cmd": "mouse_click"}))
            await self.drain()
        taps = [a for a in self.backend.actions if a[0] == "tap"]
        clicks = [a for a in self.backend.actions if a[0] == "click"]
        self.assertEqual(len(taps), 3)
        self.assertEqual(len(clicks), 5)


class MaxClientsTests(ServerTestCase):
    server_kwargs = {"max_clients": 1}

    async def test_max_clients(self):
        async with self.ws() as ws:
            await self.recv_json(ws)
            with self.assertRaises(InvalidStatus) as cm:
                async with self.ws():
                    pass
            self.assertEqual(cm.exception.response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
