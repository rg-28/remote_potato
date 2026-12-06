"""End-to-end check of the pynput backend on a real (virtual) X server.

Run inside Xvfb, e.g. via scripts/test-x11-docker.sh. It starts the real server
process with --backend pynput, connects as a phone over WebSocket, sends commands and
verifies that an X11 listener (XRecord) saw the resulting key/mouse events.
Not part of the default unit-test run because it injects real input.
"""

import asyncio
import json
import os
import subprocess
import sys
import time

from pynput import keyboard, mouse
from websockets.asyncio.client import connect

TOKEN = "X11TEST2"
PORT = 18765

seen = []


def on_press(key):
    seen.append(("key", getattr(key, "name", None) or getattr(key, "char", None) or str(key)))


def on_click(x, y, button, pressed):
    if pressed:
        seen.append(("click", button.name))


def on_move(x, y):
    seen.append(("move", x, y))


def on_scroll(x, y, dx, dy):
    seen.append(("scroll", dy))


async def run_phone(profile):
    async with connect(f"ws://127.0.0.1:{PORT}/ws?token={TOKEN}") as ws:
        hello = json.loads(await ws.recv())
        assert hello["backend"] == "pynput", hello
        await ws.send(json.dumps({"t": "profile", "profile": profile}))
        await ws.recv()
        cmds = ["play_pause", "volume_up", "volume_down", "mute", "next", "prev", "fullscreen"]
        for c in cmds:
            await ws.send(json.dumps({"t": "cmd", "cmd": c}))
        await ws.send(json.dumps({"t": "cmd", "cmd": "seek", "delta": -10}))
        await ws.send(json.dumps({"t": "cmd", "cmd": "seek", "delta": 10}))
        await ws.send(json.dumps({"t": "cmd", "cmd": "mouse_move", "dx": 25, "dy": 15}))
        await ws.send(json.dumps({"t": "cmd", "cmd": "mouse_click", "button": "left"}))
        await ws.send(json.dumps({"t": "cmd", "cmd": "scroll", "dy": 2}))
        await asyncio.sleep(1.0)


def main():
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "remote_server", "--backend", "pynput", "--host", "127.0.0.1",
         "--port", str(PORT), "--token", TOKEN, "--no-qr"],
        env=env)
    kl = keyboard.Listener(on_press=on_press)
    ml = mouse.Listener(on_click=on_click, on_move=on_move, on_scroll=on_scroll)
    kl.start(); ml.start()
    kl.wait(); ml.wait()
    try:
        time.sleep(1.5)
        failures = 0
        expected = {
            "media": ["media_play_pause", "media_volume_up", "media_volume_down", "media_volume_mute",
                      "media_next", "media_previous", "f", "left", "right"],
            "browser": ["space", "up", "down", "m", "media_next", "media_previous", "f", "left", "right"],
        }
        for profile, keys in expected.items():
            seen.clear()
            asyncio.run(run_phone(profile))
            got_keys = [s[1] for s in seen if s[0] == "key"]
            ok = got_keys == keys
            failures += not ok
            print(f"[{'PASS' if ok else 'FAIL'}] {profile:7s} keys: {got_keys}")
            clicks = [s for s in seen if s[0] == "click"]
            moves = [s for s in seen if s[0] == "move"]
            scrolls = [s for s in seen if s[0] == "scroll"]
            ok = clicks == [("click", "left")] and moves and scrolls and scrolls[0][1] < 0
            failures += not ok
            print(f"[{'PASS' if ok else 'FAIL'}] {profile:7s} mouse: moves={len(moves)} clicks={clicks} scrolls={scrolls}")
        return 1 if failures else 0
    finally:
        proc.terminate()
        proc.wait(5)
        kl.stop(); ml.stop()


if __name__ == "__main__":
    sys.exit(main())
