"""Relay integration tests: a real relay on 127.0.0.1 with real WebSocket clients
playing the extension and the phone."""

import asyncio
import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from websockets.asyncio.client import connect  # noqa: E402
from websockets.exceptions import ConnectionClosed, InvalidStatus  # noqa: E402

import relay as relay_mod  # noqa: E402

WEB_DIR = HERE.parents[1] / "web"


class RelayTestCase(unittest.IsolatedAsyncioTestCase):
    relay_kwargs: dict = {}

    async def asyncSetUp(self):
        self.relay = relay_mod.Relay(WEB_DIR, **{"peer_grace": 0, **self.relay_kwargs})
        ready = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.relay.serve("127.0.0.1", 0, ready=ready))
        server = await ready
        self.port = server.sockets[0].getsockname()[1]
        self.base = f"ws://127.0.0.1:{self.port}"

    async def asyncTearDown(self):
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass

    async def recv(self, ws, timeout=2):
        return json.loads(await asyncio.wait_for(ws.recv(), timeout))

    async def register(self, **extra):
        ext = await connect(f"{self.base}/ws/ext", origin="chrome-extension://abcdef")
        await ext.send(json.dumps({"t": "register", **extra}))
        reg = await self.recv(ext)
        self.assertEqual(reg["t"], "registered")
        return ext, reg

    def phone(self, code):
        return connect(f"{self.base}/ws/phone?code={code}")

    async def http_get(self, path, headers=None):
        def get():
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=3) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read()
        return await asyncio.to_thread(get)


class PairingTests(RelayTestCase):
    async def test_full_round_trip(self):
        ext, reg = await self.register()
        code = reg["code"]
        self.assertRegex(code, relay_mod.CODE_RE)
        self.assertEqual(reg["phoneUrl"], f"http://127.0.0.1:{self.port}/{code}")
        self.assertFalse(reg["peer"])

        async with self.phone(code.lower()) as phone:
            hello = await self.recv(phone)
            self.assertEqual(hello["mode"], "relay")
            self.assertTrue(hello["peer"])
            self.assertIn("seek_to", hello["caps"])
            self.assertIn("skip", hello["caps"])
            self.assertEqual(await self.recv(ext), {"t": "peer", "connected": True})

            # phone -> extension
            await phone.send(json.dumps({"t": "cmd", "cmd": "seek", "delta": -10}))
            self.assertEqual(await self.recv(ext), {"t": "cmd", "cmd": "seek", "delta": -10.0})
            await phone.send(json.dumps({"t": "cmd", "cmd": "set_volume", "value": 33}))
            self.assertEqual(await self.recv(ext), {"t": "cmd", "cmd": "set_volume", "value": 33})

            # extension -> phone, with unknown/oversized fields stripped
            await ext.send(json.dumps({"t": "status", "paused": False, "volume": 0.5, "muted": False,
                                       "time": 12.5, "duration": 3600, "title": "x" * 500,
                                       "evil": "<script>", "cmd": "play"}))
            status = await self.recv(phone)
            self.assertEqual(status["t"], "status")
            self.assertNotIn("evil", status)
            self.assertNotIn("cmd", status)
            self.assertEqual(len(status["title"]), 200)
            self.assertEqual(status["time"], 12.5)

            # skip is forwarded; extension errors worth showing come back
            await phone.send(json.dumps({"t": "cmd", "cmd": "skip"}))
            self.assertEqual(await self.recv(ext), {"t": "cmd", "cmd": "skip"})
            for code in ("no_video", "no_skip"):
                await ext.send(json.dumps({"t": "error", "code": code}))
                self.assertEqual(await self.recv(phone), {"t": "error", "code": code})

        self.assertEqual(await self.recv(ext), {"t": "peer", "connected": False})
        await ext.close()

    async def test_unknown_code_rejected(self):
        for code in ("ZZZZZZ", "bad", ""):
            with self.assertRaises(InvalidStatus) as cm:
                async with self.phone(code):
                    pass
            self.assertEqual(cm.exception.response.status_code, 404)

    async def test_pair_check(self):
        ext, reg = await self.register()
        self.assertEqual((await self.http_get(f"/pair-check?code={reg['code']}"))[0], 204)
        self.assertEqual((await self.http_get("/pair-check?code=ZZZZZZ"))[0], 404)
        await ext.close()

    async def test_code_guessing_locks_out(self):
        ext, reg = await self.register()
        for _ in range(self.relay.failures.max_failures):
            await self.http_get("/pair-check?code=ZZZZZZ")
        self.assertEqual((await self.http_get(f"/pair-check?code={reg['code']}"))[0], 429)
        await ext.close()

    async def test_last_status_sent_to_new_phone(self):
        ext, reg = await self.register()
        await ext.send(json.dumps({"t": "status", "paused": True, "title": "Movie"}))
        await asyncio.sleep(0.05)
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)  # hello
            self.assertEqual(await self.recv(phone), {"t": "status", "paused": True, "title": "Movie"})
        await ext.close()

    async def test_phone_cannot_send_mouse_or_garbage(self):
        ext, reg = await self.register()
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)
            await self.recv(ext)  # peer
            await phone.send(json.dumps({"t": "cmd", "cmd": "mouse_move", "dx": 1, "dy": 1}))
            self.assertEqual((await self.recv(phone))["code"], "unsupported")
            await asyncio.sleep(1.05)
            await phone.send(json.dumps({"t": "status", "paused": True}))  # phones can't fake status
            self.assertEqual((await self.recv(phone))["code"], "unknown_type")
            with self.assertRaises(asyncio.TimeoutError):
                await self.recv(ext, timeout=0.3)
        await ext.close()

    async def test_no_peer(self):
        ext, reg = await self.register()
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)
            await ext.close()
            self.assertEqual(await self.recv(phone), {"t": "peer", "connected": False})
            await phone.send(json.dumps({"t": "cmd", "cmd": "play_pause"}))
            self.assertEqual((await self.recv(phone))["code"], "no_peer")


class ReconnectTests(RelayTestCase):
    async def test_extension_reclaims_code_with_secret(self):
        ext, reg = await self.register()
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)
            await ext.close()  # e.g. MV3 service worker suspended
            self.assertEqual(await self.recv(phone), {"t": "peer", "connected": False})

            ext2, reg2 = await self.register(code=reg["code"], secret=reg["secret"])
            self.assertEqual(reg2["code"], reg["code"])
            self.assertTrue(reg2["peer"])
            self.assertEqual(await self.recv(phone), {"t": "peer", "connected": True})
            await phone.send(json.dumps({"t": "cmd", "cmd": "mute"}))
            self.assertEqual(await self.recv(ext2), {"t": "cmd", "cmd": "mute"})
            await ext2.close()

    async def test_quick_reconnect_is_invisible_to_phone(self):
        self.relay.peer_grace = 0.5
        ext, reg = await self.register()
        await ext.send(json.dumps({"t": "status", "paused": False, "title": "Movie"}))
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)  # hello
            await self.recv(phone)  # cached status
            await ext.close()
            ext2, _ = await self.register(code=reg["code"], secret=reg["secret"])
            self.assertEqual(await self.recv(phone), {"t": "peer", "connected": True})
            with self.assertRaises(asyncio.TimeoutError):  # no "connected: false" after the grace
                await self.recv(phone, timeout=0.8)
            await ext2.close()
            self.assertEqual(await self.recv(phone, timeout=1.5), {"t": "peer", "connected": False})

    async def test_wrong_secret_gets_new_code(self):
        ext, reg = await self.register()
        ext2, reg2 = await self.register(code=reg["code"], secret="x" * 32)
        self.assertNotEqual(reg2["code"], reg["code"])
        await ext.close()
        await ext2.close()

    async def test_code_survives_relay_restart(self):
        secret = "s" * 32
        ext, reg = await self.register(code="ABCDEF", secret=secret)
        self.assertEqual(reg["code"], "ABCDEF")
        await ext.close()

    async def test_second_phone_replaces_first(self):
        ext, reg = await self.register()
        p1 = await connect(f"{self.base}/ws/phone?code={reg['code']}")
        await self.recv(p1)
        async with self.phone(reg["code"]) as p2:
            await self.recv(p2)
            self.assertEqual(await self.recv(p1), {"t": "error", "code": "replaced"})
            with self.assertRaises(ConnectionClosed):
                await self.recv(p1)
            self.assertEqual(p1.close_code, relay_mod.CLOSE_REPLACED)
        await ext.close()

    async def test_new_code_rotation_kicks_phone(self):
        ext, reg = await self.register()
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)
            await self.recv(ext)
            await ext.send(json.dumps({"t": "new_code"}))
            reg2 = await self.recv(ext)
            self.assertEqual(reg2["t"], "registered")
            self.assertNotEqual(reg2["code"], reg["code"])
            self.assertEqual(await self.recv(phone), {"t": "error", "code": "room_closed"})
        self.assertNotIn(reg["code"], self.relay.rooms)
        self.assertIn(reg2["code"], self.relay.rooms)
        await ext.close()

    async def test_reaper_drops_abandoned_rooms(self):
        self.relay.grace_seconds = 0
        ext, reg = await self.register()
        await ext.close()
        await asyncio.sleep(0.05)
        await self.relay.reap_once()
        self.assertNotIn(reg["code"], self.relay.rooms)

    async def test_must_register_first(self):
        ext = await connect(f"{self.base}/ws/ext")
        await ext.send(json.dumps({"t": "status"}))
        with self.assertRaises(ConnectionClosed):
            await self.recv(ext)
        self.assertEqual(ext.close_code, 1008)


class LimitsTests(RelayTestCase):
    relay_kwargs = {"phone_rate": 0.01, "phone_burst": 3, "max_rooms": 2}

    async def test_phone_rate_limit(self):
        ext, reg = await self.register()
        async with self.phone(reg["code"]) as phone:
            await self.recv(phone)
            await self.recv(ext)
            for _ in range(6):
                await phone.send(json.dumps({"t": "cmd", "cmd": "volume_up"}))
            self.assertEqual((await self.recv(phone))["code"], "rate_limited")
            got = 0
            try:
                while True:
                    await self.recv(ext, timeout=0.3)
                    got += 1
            except asyncio.TimeoutError:
                pass
            self.assertEqual(got, 3)
        await ext.close()

    async def test_max_rooms(self):
        a, _ = await self.register()
        b, _ = await self.register()
        c = await connect(f"{self.base}/ws/ext")
        await c.send(json.dumps({"t": "register"}))
        with self.assertRaises(ConnectionClosed):
            await self.recv(c)
        self.assertEqual(c.close_code, 1013)
        await a.close()
        await b.close()

    async def test_oversized_status_closes(self):
        ext, _ = await self.register()
        await ext.send(json.dumps({"t": "status", "title": "x" * 5000}))
        await asyncio.wait_for(ext.wait_closed(), 2)
        self.assertEqual(ext.close_code, 1009)


class HttpTests(RelayTestCase):
    relay_kwargs = {"trust_proxy": True}

    async def test_static_and_info(self):
        status, headers, body = await self.http_get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Remote Potato", body)
        self.assertIn("Content-Security-Policy", headers)
        self.assertEqual(json.loads((await self.http_get("/info.json"))[2])["mode"], "relay")
        self.assertEqual((await self.http_get("/healthz"))[0], 200)

    async def test_short_link_redirects(self):
        def get(path):
            conn = __import__("http.client").client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            conn.request("GET", path)
            r = conn.getresponse()
            return r.status, r.getheader("Location")
        self.assertEqual(await asyncio.to_thread(get, "/k7m2qx"), (302, "/?code=K7M2QX"))
        self.assertEqual((await asyncio.to_thread(get, "/app.js"))[0], 200)
        self.assertEqual((await asyncio.to_thread(get, "/K7M2Q0"))[0], 404)  # 0 is not in the alphabet

    async def test_qr_svg_uses_forwarded_host(self):
        status, headers, body = await self.http_get(
            "/qr.svg?code=ABCDEF", {"X-Forwarded-Proto": "https", "Host": "remote.example.com"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/svg+xml")
        self.assertTrue(body.startswith(b"<svg"))
        self.assertEqual(self.relay.phone_url(type("R", (), {"headers": {"X-Forwarded-Proto": "https",
                                                                         "Host": "remote.example.com"}})(),
                                              "ABCDEF"),
                         "https://remote.example.com/ABCDEF")
        self.assertEqual((await self.http_get("/qr.svg?code=<x>"))[0], 400)


class SanitizeTests(unittest.TestCase):
    def test_artwork_only_plain_https(self):
        ok = "https://i.ytimg.com/vi/abc/hqdefault.jpg"
        self.assertEqual(relay_mod.sanitize_status({"artwork": ok, "artist": "Blender"}),
                         {"t": "status", "artwork": ok, "artist": "Blender"})
        for bad in ("http://x/a.png", "javascript:alert(1)", "data:image/png;base64,AA", 'https://x/a.png") x',
                    "https://x/" + "a" * 700, 42):
            self.assertNotIn("artwork", relay_mod.sanitize_status({"artwork": bad}), bad)

    def test_types(self):
        out = relay_mod.sanitize_status({"paused": "yes", "volume": True, "time": 3, "muted": False,
                                         "canSkip": True})
        self.assertEqual(out, {"t": "status", "time": 3, "muted": False, "canSkip": True})


if __name__ == "__main__":
    unittest.main()
