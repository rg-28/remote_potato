import threading
import time
import types
import unittest
from unittest import mock

from remote_server import backends
from remote_server.app import Dispatcher
from remote_server.backends import DryRunBackend, UinputBackend, YdotoolBackend, create_backend
from remote_server.netutil import FailureTracker, TokenBucket, is_lan_client, new_token, tokens_match
from remote_server.profiles import Controller, KeyStepVolume, PactlVolume, UnsupportedCommand, WpctlVolume
from remote_server.protocol import ProtocolError, parse_command


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class ProtocolTests(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(parse_command({"cmd": "play_pause", "junk": 1}), {"cmd": "play_pause"})

    def test_unknown(self):
        with self.assertRaises(ProtocolError) as cm:
            parse_command({"cmd": "rm -rf"})
        self.assertEqual(cm.exception.code, "unknown_command")

    def test_seek_clamped_and_validated(self):
        self.assertEqual(parse_command({"cmd": "seek", "delta": -99999})["delta"], -3600)
        for bad in (0, "10", True, None, float("nan"), float("inf")):
            with self.assertRaises(ProtocolError, msg=repr(bad)):
                parse_command({"cmd": "seek", "delta": bad})

    def test_mouse_values_are_ints_and_clamped(self):
        self.assertEqual(parse_command({"cmd": "mouse_move", "dx": 3.6, "dy": -9000}),
                         {"cmd": "mouse_move", "dx": 4, "dy": -500})
        self.assertEqual(parse_command({"cmd": "mouse_click"}), {"cmd": "mouse_click", "button": "left"})
        with self.assertRaises(ProtocolError):
            parse_command({"cmd": "mouse_click", "button": "back"})

    def test_set_volume(self):
        self.assertEqual(parse_command({"cmd": "set_volume", "value": 150})["value"], 100)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.backend = DryRunBackend()

    def run_cmds(self, profile, *cmds, **kw):
        c = Controller(self.backend, profile, **kw)
        for cmd in cmds:
            c.handle(parse_command(cmd))
        return self.backend.actions

    def test_media_profile(self):
        actions = self.run_cmds("media", {"cmd": "play_pause"}, {"cmd": "volume_up"}, {"cmd": "volume_down"},
                                {"cmd": "mute"}, {"cmd": "next"}, {"cmd": "prev"}, {"cmd": "fullscreen"})
        self.assertEqual([a[1] for a in actions], [
            "media_play_pause", "media_volume_up", "media_volume_down", "media_volume_mute",
            "media_next", "media_previous", "f"])

    def test_browser_profile(self):
        actions = self.run_cmds("browser", {"cmd": "play_pause"}, {"cmd": "volume_up"}, {"cmd": "volume_down"},
                                {"cmd": "mute"}, {"cmd": "fullscreen"})
        self.assertEqual([a[1] for a in actions], ["space", "up", "down", "m", "f"])

    def test_seek_presses_arrows(self):
        actions = self.run_cmds("browser", {"cmd": "seek", "delta": -10}, {"cmd": "seek", "delta": 10},
                                arrow_seek_seconds=5)
        self.assertEqual(actions, [("tap", "left", ())] * 2 + [("tap", "right", ())] * 2)

    def test_seek_press_count_is_capped(self):
        actions = self.run_cmds("media", {"cmd": "seek", "delta": 3600}, arrow_seek_seconds=1)
        self.assertEqual(len(actions), 30)

    def test_profile_switch(self):
        c = Controller(self.backend, "media")
        c.set_profile("browser")
        c.handle({"cmd": "play_pause"})
        self.assertEqual(self.backend.actions, [("tap", "space", ())])
        with self.assertRaises(ValueError):
            c.set_profile("nope")

    def test_unsupported(self):
        c = Controller(self.backend)
        for cmd in ({"cmd": "play"}, {"cmd": "skip"}, {"cmd": "seek_to", "value": 3}, {"cmd": "set_volume", "value": 3}):
            with self.assertRaises(UnsupportedCommand):
                c.handle(parse_command(cmd))
        self.assertNotIn("set_volume", c.caps)

    def test_mouse(self):
        actions = self.run_cmds("media", {"cmd": "mouse_move", "dx": 5, "dy": -2},
                                {"cmd": "mouse_click", "button": "right"}, {"cmd": "scroll", "dy": 3})
        self.assertEqual(actions, [("move", 5, -2), ("click", "right"), ("scroll", 3)])


class VolumeTests(unittest.TestCase):
    def test_keystep(self):
        b = DryRunBackend()
        KeyStepVolume(b).set(40)
        keys = [a[1] for a in b.actions]
        self.assertEqual(keys.count("media_volume_down"), 50)
        self.assertEqual(keys.count("media_volume_up"), 20)
        self.assertEqual(keys.index("media_volume_up"), 50)  # all downs first

    def test_wpctl_parse(self):
        with mock.patch("remote_server.profiles._run", return_value="Volume: 0.35 [MUTED]\n"):
            self.assertEqual(WpctlVolume().get(), (0.35, True))
        with mock.patch("remote_server.profiles._run", return_value="Volume: 1.20\n"):
            self.assertEqual(WpctlVolume().get(), (1.0, False))

    def test_pactl_parse(self):
        outs = iter(["Volume: front-left: 26214 /  40% / -23.88 dB,   front-right: 26214 /  40%\n", "Mute: no\n"])
        with mock.patch("remote_server.profiles._run", side_effect=lambda a: next(outs)):
            self.assertEqual(PactlVolume().get(), (0.4, False))

    def test_set_commands(self):
        with mock.patch("remote_server.profiles._run") as run:
            WpctlVolume().set(42)
            PactlVolume().set(42)
        self.assertEqual(run.call_args_list[0].args[0], ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.42"])
        self.assertEqual(run.call_args_list[1].args[0], ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "42%"])


class YdotoolTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.b = YdotoolBackend(run=self.calls.append, binary="/usr/bin/ydotool")

    def test_key_with_modifier(self):
        self.b.tap("media_play_pause")
        self.b.tap("n", ("shift",))
        self.assertEqual(self.calls[0], ["/usr/bin/ydotool", "key", "164:1", "164:0"])
        self.assertEqual(self.calls[1], ["/usr/bin/ydotool", "key", "42:1", "49:1", "49:0", "42:0"])

    def test_mouse(self):
        self.b.mouse_move(3, -4)
        self.b.mouse_click("right")
        self.b.scroll(2)
        self.assertEqual(self.calls, [
            ["/usr/bin/ydotool", "mousemove", "-x", "3", "-y", "-4"],
            ["/usr/bin/ydotool", "click", "0xC1"],
            ["/usr/bin/ydotool", "mousemove", "--wheel", "-x", "0", "-y", "-2"],
        ])

    def test_missing_binary(self):
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(backends.BackendUnavailable):
                YdotoolBackend()


class FakeUInput:
    def __init__(self, caps, name):
        self.caps, self.name, self.events = caps, name, []

    def write(self, etype, code, value):
        self.events.append((etype, code, value))

    def syn(self):
        self.events.append("syn")

    def close(self):
        pass


class UinputTests(unittest.TestCase):
    def setUp(self):
        with mock.patch("time.sleep"):
            self.b = UinputBackend(types.SimpleNamespace(UInput=FakeUInput))
        self.dev = self.b._dev

    def test_capabilities_cover_all_keys(self):
        self.assertTrue(set(backends.LINUX_KEYCODES.values()) <= set(self.dev.caps[backends.EV_KEY]))
        self.assertEqual(set(backends.LINUX_KEYCODES), set(backends.KEYS))

    def test_tap(self):
        self.b.tap("space")
        self.assertEqual(self.dev.events, [(1, 57, 1), "syn", (1, 57, 0), "syn"])

    def test_mouse(self):
        self.b.mouse_move(2, 0)
        self.b.scroll(1)
        self.assertEqual(self.dev.events, [(2, 0, 2), "syn", (2, 8, -1), "syn"])

    def test_permission_error(self):
        def boom(*a, **k):
            raise PermissionError("denied")
        with self.assertRaises(backends.BackendUnavailable):
            UinputBackend(types.SimpleNamespace(UInput=boom))


class AutoBackendTests(unittest.TestCase):
    def test_wayland_prefers_uinput_then_ydotool(self):
        sentinel = object()
        with mock.patch.object(backends, "is_wayland", return_value=True), \
             mock.patch.object(backends, "UinputBackend", side_effect=backends.BackendUnavailable("x")), \
             mock.patch.object(backends, "YdotoolBackend", return_value=sentinel):
            self.assertIs(create_backend("auto"), sentinel)

    def test_x11_uses_pynput(self):
        sentinel = object()
        with mock.patch.object(backends, "is_wayland", return_value=False), \
             mock.patch.object(backends, "PynputBackend", return_value=sentinel):
            self.assertIs(create_backend("auto"), sentinel)


class NetutilTests(unittest.TestCase):
    def test_token(self):
        t = new_token()
        self.assertEqual(len(t), 8)
        self.assertTrue(tokens_match(t.lower(), t))
        self.assertTrue(tokens_match(t[:4] + "-" + t[4:], t))
        self.assertFalse(tokens_match("WRONG123", t))
        self.assertFalse(tokens_match(None, t))
        self.assertFalse(tokens_match("", t))

    def test_lan_check(self):
        import ipaddress
        for ok in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "127.0.0.1", "::1", "fe80::1", "fd00::5",
                   "::ffff:192.168.0.9"):
            self.assertTrue(is_lan_client(ok), ok)
        for bad in ("8.8.8.8", "2001:4860::8888", "100.64.1.1", "garbage"):
            self.assertFalse(is_lan_client(bad), bad)
        self.assertTrue(is_lan_client("100.64.1.1", [ipaddress.ip_network("100.64.0.0/10")]))

    def test_token_bucket(self):
        clock = FakeClock()
        b = TokenBucket(rate=2, burst=3, clock=clock)
        self.assertEqual([b.allow() for _ in range(4)], [True, True, True, False])
        clock.t += 0.5
        self.assertTrue(b.allow())
        self.assertFalse(b.allow())
        clock.t += 100
        self.assertEqual(sum(b.allow() for _ in range(10)), 3)  # never exceeds burst

    def test_failure_tracker(self):
        clock = FakeClock()
        f = FailureTracker(max_failures=3, window=60, lockout=120, clock=clock)
        for _ in range(2):
            f.record_failure("ip")
        self.assertFalse(f.is_locked("ip"))
        f.record_failure("ip")
        self.assertTrue(f.is_locked("ip"))
        clock.t += 121
        self.assertFalse(f.is_locked("ip"))
        # failures outside the window are forgotten
        f.record_failure("ip"); f.record_failure("ip")
        clock.t += 61
        f.record_failure("ip")
        self.assertFalse(f.is_locked("ip"))


class DispatcherTests(unittest.TestCase):
    def test_order_and_mouse_coalescing(self):
        gate = threading.Event()

        class Slow(DryRunBackend):
            def tap(self, key, modifiers=()):
                gate.wait(2)
                super().tap(key, modifiers)

        b = Slow()
        d = Dispatcher(Controller(b))
        try:
            d.submit({"cmd": "play_pause"})   # blocks the worker until gate is set
            time.sleep(0.05)
            for _ in range(10):
                d.submit({"cmd": "mouse_move", "dx": 1, "dy": 2})
            d.submit({"cmd": "mute"})
            gate.set()
            d.join_idle()
        finally:
            d.stop()
        self.assertEqual(b.actions, [("tap", "media_play_pause", ()), ("move", 10, 20),
                                     ("tap", "media_volume_mute", ())])

    def test_backend_errors_do_not_kill_worker(self):
        class Flaky(DryRunBackend):
            n = 0

            def tap(self, key, modifiers=()):
                Flaky.n += 1
                if Flaky.n == 1:
                    raise RuntimeError("boom")
                super().tap(key, modifiers)

        b = Flaky()
        d = Dispatcher(Controller(b))
        try:
            with self.assertLogs("remote_server.app", "ERROR"):
                d.submit({"cmd": "play_pause"})
                d.join_idle()
            d.submit({"cmd": "mute"})
            d.join_idle()
        finally:
            d.stop()
        self.assertEqual(b.actions, [("tap", "media_volume_mute", ())])


if __name__ == "__main__":
    unittest.main()
