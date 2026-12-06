"""Runs relay/native_host.py as a subprocess and talks the browser's native-messaging protocol to it."""

import json
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

HOST = Path(__file__).resolve().parents[1] / "native_host.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NativeHostTests(unittest.TestCase):
    def start(self, *args):
        self.log = Path(tempfile.mkdtemp()) / "relay.log"
        # Browsers append extra arguments (manifest path, extension id): the host must ignore them.
        proc = subprocess.Popen(
            [sys.executable, str(HOST), "--host", "127.0.0.1", "--log-file", str(self.log), *args,
             "/home/me/.mozilla/native-messaging-hosts/com.remotepotato.relay.json", "remote-potato@example.org"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    @staticmethod
    def send(proc, msg):
        data = json.dumps(msg).encode()
        proc.stdin.write(struct.pack("=I", len(data)) + data)
        proc.stdin.flush()

    @staticmethod
    def recv(proc):
        (n,) = struct.unpack("=I", proc.stdout.read(4))
        return json.loads(proc.stdout.read(n))

    def test_runs_relay_until_browser_disconnects(self):
        port = free_port()
        proc = self.start("--port", str(port), "--public-url", "https://rg.local:%d" % port)
        msg = self.recv(proc)
        self.assertEqual(msg, {"t": "relay", "state": "running", "port": port,
                               "publicUrl": "https://rg.local:%d" % port})
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as r:
            self.assertEqual(r.read(), b"ok\n")
        self.send(proc, {"t": "ping"})
        self.assertEqual(self.recv(proc), {"t": "pong"})
        self.send(proc, {"t": "status"})
        self.assertEqual(self.recv(proc)["state"], "running")

        proc.stdin.close()  # what the browser does when it quits
        self.assertEqual(proc.wait(timeout=5), 0)
        time.sleep(0.2)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.5)
        self.assertIn("relay stopped", self.log.read_text())

    def test_reuses_a_relay_that_is_already_running(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        self.addCleanup(busy.close)
        proc = self.start("--port", str(busy.getsockname()[1]))
        self.assertEqual(self.recv(proc)["state"], "already-running")
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_reports_failure(self):
        proc = self.start("--port", str(free_port()), "--cert", "/nonexistent.pem", "--key", "/nonexistent.pem")
        msg = self.recv(proc)
        self.assertEqual(msg["state"], "failed")
        self.assertIn("TLS certificate", msg["error"])
        self.assertEqual(proc.wait(timeout=5), 1)


if __name__ == "__main__":
    unittest.main()
