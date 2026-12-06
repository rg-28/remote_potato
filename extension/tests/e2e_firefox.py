"""End-to-end test in a real (headless) Firefox:

  * Mode B: extension (dist/firefox) <-> relay <-> phone (Python client, then the real web UI)
            controlling generated HTML5 videos, including one inside an iframe and a decoy preview.
  * Mode A: the real phone web UI against the local server (dry-run backend).

Requirements (not needed for normal use):
    pip install selenium==4.27.1 websockets==15.0.1 qrcode==8.2
    geckodriver + Firefox >= 121, ffmpeg (with libvpx/libopus)

Run from the repo root:
    python extension/build.py --relay wss://127.0.0.1:18081
    python extension/tests/e2e_firefox.py

The relay runs with a throwaway self-signed certificate because Firefox upgrades ws:// to
wss:// for WebSockets opened by extensions (so a plain ws:// relay never works there).
"""

import asyncio
import functools
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "relay"))
sys.path.insert(0, str(ROOT / "server"))
import relay as relay_mod  # noqa: E402
from remote_server.app import RemoteServer  # noqa: E402
from remote_server.backends import DryRunBackend  # noqa: E402
from remote_server.profiles import Controller  # noqa: E402

RELAY_PORT, PAGE_PORT, LOCAL_PORT = 18081, 18082, 18083
EXT_UUID = "6a1c0c2e-0000-4000-8000-00000000beef"
GECKO_ID = "remote-potato@example.org"
TOKEN = "E2ETEST2"

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not cond else ""))


def wait_for(fn, timeout=6.0, interval=0.1):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(interval)
    return last if not isinstance(last, Exception) else None


def make_site(d: Path):
    ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc=size=640x360:rate=10", "-f", "lavfi", "-i",
                         "sine=frequency=440", "-t", "120", "-c:v", "libvpx-vp9", "-b:v", "60k",
                         "-c:a", "libopus", str(d / "main.webm")], check=True)
    subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "5",
                         "-c:v", "libvpx-vp9", "-b:v", "20k", str(d / "preview.webm")], check=True)
    (d / "index.html").write_text("""<!doctype html><title>Test Movie</title>
<style>body{margin:0;background:#222} #wrap{width:640px;height:360px;margin:20px}</style>
<div id="wrap"><video id="main" src="main.webm" width="640" height="360" controls preload="auto"></video></div>
<video id="preview" src="preview.webm" width="160" height="90" muted loop autoplay></video>
<script>
  navigator.mediaSession.metadata = new MediaMetadata({title: "Test Movie", artist: "Test Studio",
    artwork: [{src: "https://example.invalid/small.png", sizes: "96x96"},
              {src: "https://example.invalid/large.png", sizes: "512x512"}]});
</script>""")
    (d / "session.html").write_text("""<!doctype html><title>Playlist page</title>
<a href="#content" id="a11y">Skip navigation</a>
<button id="countdown">Skip in 5</button>
<video id="main" src="main.webm" width="640" height="360" controls preload="auto"></video>
<div role="button" class="player-skip" id="skip-intro" hidden>Skip Intro</div>
<script>
  window.calls = [];
  for (const id of ["a11y", "countdown", "skip-intro"]) {
    document.getElementById(id).addEventListener("click", (e) => { e.preventDefault(); window.calls.push(id); });
  }
  for (const action of ["nexttrack", "previoustrack"]) {
    navigator.mediaSession.setActionHandler(action, () => window.calls.push(action));
  }
</script>""")
    (d / "embed.html").write_text("""<!doctype html><title>Embed page</title>
<p>An article with an embedded player:</p><iframe id="f" src="index.html" width="760" height="560"></iframe>""")


class Loop:
    """An asyncio loop on a background thread running the relay and the local server."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, awaitable, timeout=10):
        async def wrapper():
            return await awaitable
        return asyncio.run_coroutine_threadsafe(wrapper(), self.loop).result(timeout)

    def start(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


class Phone:
    """Python stand-in for the phone in Mode B."""

    def __init__(self, loop: Loop, code: str):
        self.loop, self.code, self.msgs = loop, code, []
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # throwaway self-signed test cert
        self.ws = loop.run(connect(f"wss://127.0.0.1:{RELAY_PORT}/ws/phone?code={code}", ssl=ctx))
        loop.start(self._reader())

    async def _reader(self):
        try:
            async for raw in self.ws:
                self.msgs.append(json.loads(raw))
        except Exception:  # noqa: BLE001
            pass

    def send(self, cmd, **kw):
        self.loop.run(self.ws.send(json.dumps({"t": "cmd", "cmd": cmd, **kw})))

    def last(self, t):
        for m in reversed(self.msgs):
            if m.get("t") == t:
                return m
        return None

    def close(self):
        self.loop.run(self.ws.close())


def video(driver, vid="main"):
    return driver.execute_script(
        "const v=document.getElementById(arguments[0]); return v && {paused:v.paused, t:v.currentTime,"
        " vol:v.volume, muted:v.muted, ready:v.readyState, d:v.duration,"
        " pseudo:document.documentElement.classList.contains('rp-pseudo-fs-root'),"
        " fs:!!document.fullscreenElement}", vid)


def test_mode_b(driver, loop):
    print("\n== Mode B: extension + relay ==")
    driver.get(f"http://127.0.0.1:{PAGE_PORT}/index.html")
    check("test video loads", wait_for(lambda: video(driver)["ready"] >= 2), video(driver))

    # Pairing code from the real popup page.
    main_tab = driver.current_window_handle
    driver.switch_to.new_window("tab")
    driver.get(f"moz-extension://{EXT_UUID}/popup.html")
    code = wait_for(lambda: (c := driver.find_element(By.ID, "code").text) and "–" not in c and c, 20)
    check("popup shows a pairing code", code and len(code) == 6, code)
    qr_ok = wait_for(lambda: driver.execute_script(
        "const i=document.getElementById('qr'); return !i.hidden && i.complete && i.naturalWidth > 0"))
    check("popup shows the relay-generated QR code", qr_ok)
    popup_tab = driver.current_window_handle
    driver.switch_to.window(main_tab)

    phone = Phone(loop, code)
    hello = wait_for(lambda: phone.last("hello"))
    check("phone gets hello with peer=true", hello and hello["peer"], hello)

    phone.send("play_pause")
    check("play_pause starts the main video", wait_for(lambda: not video(driver)["paused"]), video(driver))
    st = wait_for(lambda: (s := phone.last("status")) and s.get("paused") is False and s)
    check("status reports playing + title + duration",
          st and st.get("title") == "Test Movie" and abs(st.get("duration", 0) - 120) < 1, st)
    pv = video(driver, "preview")
    check("decoy preview untouched", pv["muted"] and not pv["paused"] and pv["vol"] == 1, pv)

    phone.send("volume_down")
    phone.send("volume_down")
    check("volume_down x2 -> 0.90", wait_for(lambda: abs(video(driver)["vol"] - 0.9) < 1e-6), video(driver))
    phone.send("set_volume", value=30)
    check("set_volume 30 -> 0.30", wait_for(lambda: abs(video(driver)["vol"] - 0.3) < 1e-6), video(driver))
    phone.send("mute")
    check("mute toggles on", wait_for(lambda: video(driver)["muted"]))
    check("status reports muted", wait_for(lambda: (phone.last("status") or {}).get("muted") is True))
    phone.send("volume_up")
    check("volume_up unmutes and raises", wait_for(lambda: not video(driver)["muted"] and abs(video(driver)["vol"] - 0.35) < 1e-6),
          video(driver))

    phone.send("seek_to", value=60)
    check("seek_to 60", wait_for(lambda: 59.5 <= video(driver)["t"] <= 62), video(driver))
    phone.send("seek", delta=-10)
    check("seek -10", wait_for(lambda: 49.5 <= video(driver)["t"] <= 52.5), video(driver))
    phone.send("seek", delta=10)
    check("seek +10", wait_for(lambda: 59.5 <= video(driver)["t"] <= 63), video(driver))
    phone.send("seek", delta=3600)
    check("seek is clamped to the end", wait_for(lambda: 118 <= video(driver)["t"] <= 120), video(driver))

    phone.send("prev")
    check("prev restarts the video", wait_for(lambda: video(driver)["t"] < 3), video(driver))
    phone.msgs.clear()
    phone.send("next")
    err = wait_for(lambda: phone.last("error"))
    check("next on a generic site -> 'unsupported' error", err and err["code"] == "unsupported", err)

    phone.send("fullscreen")
    fs = wait_for(lambda: (v := video(driver))["pseudo"] or v["fs"])
    check("fullscreen -> fallback pseudo-fullscreen applied (no user gesture)", fs, video(driver))
    rect = driver.execute_script("const r=document.getElementById('wrap').getBoundingClientRect();"
                                 "return [r.width, r.height, innerWidth, innerHeight]")
    check("player covers the viewport", rect[0] == rect[2] and rect[1] == rect[3], rect)
    phone.send("fullscreen")
    check("fullscreen toggles back", wait_for(lambda: not video(driver)["pseudo"]), video(driver))

    phone.send("play_pause")
    check("play_pause pauses", wait_for(lambda: video(driver)["paused"]))

    # A page with Media Session handlers (YouTube, YouTube Music, Spotify...): next/prev use them.
    driver.get(f"http://127.0.0.1:{PAGE_PORT}/session.html")
    wait_for(lambda: video(driver)["ready"] >= 2)
    time.sleep(1.0)
    phone.send("next")
    check("next calls the page's media session handler",
          wait_for(lambda: driver.execute_script("return window.calls") == ["nexttrack"]),
          driver.execute_script("return window.calls"))
    phone.send("prev")
    check("prev calls the page's media session handler",
          wait_for(lambda: driver.execute_script("return window.calls") == ["nexttrack", "previoustrack"]),
          driver.execute_script("return window.calls"))

    # Skip: nothing skippable yet (only an a11y link and a countdown) -> "no_skip", nothing clicked.
    phone.msgs.clear()
    phone.send("skip")
    err = wait_for(lambda: phone.last("error"))
    check("skip with nothing to skip -> 'no_skip'", err and err["code"] == "no_skip", err)
    check("skip ignores 'Skip navigation' and 'Skip in 5'",
          driver.execute_script("return window.calls").count("a11y") == 0
          and driver.execute_script("return window.calls").count("countdown") == 0)
    driver.execute_script("document.getElementById('skip-intro').hidden = false")
    check("status reports canSkip when a Skip button appears",
          wait_for(lambda: (phone.last("status") or {}).get("canSkip") is True, timeout=8), phone.last("status"))
    phone.send("skip")
    check("skip clicks the visible Skip Intro button",
          wait_for(lambda: "skip-intro" in driver.execute_script("return window.calls")),
          driver.execute_script("return window.calls"))

    # Embedded player inside an iframe.
    driver.get(f"http://127.0.0.1:{PAGE_PORT}/embed.html")
    driver.switch_to.frame(driver.find_element(By.ID, "f"))
    check("iframe video loads", wait_for(lambda: video(driver)["ready"] >= 2))
    time.sleep(1.0)  # let the frame report in
    phone.send("play_pause")
    check("play_pause reaches the video inside an iframe", wait_for(lambda: not video(driver)["paused"]), video(driver))
    driver.switch_to.default_content()

    # Extension reconnect keeps the code (relay restart / service worker restart simulated by
    # dropping the extension's socket on the relay side).
    room = loop.relay.rooms[code]
    old_ext = room.ext
    phone.msgs.clear()
    loop.run(old_ext.close())
    check("extension reconnects with the same code", wait_for(
        lambda: loop.relay.rooms.get(code) and loop.relay.rooms[code].ext not in (None, old_ext), timeout=15))
    time.sleep(loop.relay.peer_grace + 0.5)
    check("quick reconnect is invisible to the phone",
          not any(m.get("t") == "peer" and m["connected"] is False for m in phone.msgs), phone.msgs)
    phone.send("play_pause")
    driver.switch_to.frame(driver.find_element(By.ID, "f"))
    check("commands work after reconnect", wait_for(lambda: video(driver)["paused"]), video(driver))
    driver.switch_to.default_content()
    phone.close()

    # The real phone web UI, in relay mode.
    driver.switch_to.window(popup_tab)
    driver.get(f"https://127.0.0.1:{RELAY_PORT}/?code={code.lower()}")
    conn = wait_for(lambda: (t := driver.find_element(By.ID, "conn-text").text).startswith("Connected") and t)
    check("web UI (relay) connects", conn, driver.find_element(By.ID, "conn-text").text)
    check("web UI shows now-playing title",
          wait_for(lambda: driver.find_element(By.ID, "title").text == "Test Movie"),
          driver.find_element(By.ID, "title").text)
    check("touchpad hidden in relay mode", not driver.find_element(By.ID, "touchpad-section").is_displayed())
    check("web UI shows artist and uses the largest https artwork",
          wait_for(lambda: "Test Studio" in driver.find_element(By.ID, "subtitle").text
                   and driver.find_element(By.ID, "art").get_attribute("src") == "https://example.invalid/large.png"),
          (driver.find_element(By.ID, "subtitle").text, driver.find_element(By.ID, "art").get_attribute("src")))
    check("Skip button shown in relay mode", driver.find_element(By.ID, "skip").is_displayed())
    driver.find_element(By.ID, "play").click()
    driver.switch_to.window(main_tab)
    driver.switch_to.frame(driver.find_element(By.ID, "f"))
    check("web UI play button plays the video", wait_for(lambda: not video(driver)["paused"]), video(driver))
    driver.switch_to.default_content()
    driver.switch_to.window(popup_tab)
    check("web UI play icon switches to pause",
          wait_for(lambda: driver.find_element(By.ID, "play-icon").get_attribute("href") == "#i-pause"))
    driver.find_element(By.CSS_SELECTOR, '[data-cmd="seek"][data-delta="10"]').click()
    driver.switch_to.window(main_tab)
    driver.switch_to.frame(driver.find_element(By.ID, "f"))
    check("web UI +10s seeks", wait_for(lambda: video(driver)["t"] >= 10), video(driver))
    driver.switch_to.default_content()

    driver.switch_to.window(popup_tab)
    driver.get(f"https://127.0.0.1:{RELAY_PORT}/?code=ZZZZZZ")
    check("web UI explains an unknown code",
          wait_for(lambda: "Unknown pairing code" in driver.find_element(By.ID, "pair-error").text, 8),
          driver.find_element(By.ID, "conn-text").text)


def test_mode_a(driver, backend):
    print("\n== Mode A: web UI + local server (dry-run backend) ==")
    driver.get(f"http://127.0.0.1:{LOCAL_PORT}/?token={TOKEN}")
    check("web UI (local) connects",
          wait_for(lambda: driver.find_element(By.ID, "conn-text").text == "Connected · laptop"),
          driver.find_element(By.ID, "conn-text").text)
    check("profile switch visible", driver.find_element(By.ID, "profile").is_displayed())
    check("now-playing hidden in local mode", not driver.find_element(By.ID, "now").is_displayed())
    check("Skip button hidden in local mode", not driver.find_element(By.ID, "skip").is_displayed())

    for sel in ('#play', '[data-cmd="volume_up"]', '[data-cmd="mute"]', '[data-cmd="seek"][data-delta="-10"]',
                '[data-cmd="fullscreen"]', '[data-cmd="next"]'):
        driver.find_element(By.CSS_SELECTOR, sel).click()
    wait_for(lambda: len(backend.actions) >= 6)
    keys = [a[1] for a in backend.actions if a[0] == "tap"]
    check("buttons -> media keys", keys == ["media_play_pause", "media_volume_up", "media_volume_mute", "left", "f",
                                            "media_next"], keys)

    backend.actions.clear()
    driver.find_element(By.CSS_SELECTOR, '[data-profile="browser"]').click()
    check("profile switch acknowledged", wait_for(
        lambda: driver.find_element(By.CSS_SELECTOR, '[data-profile="browser"]').get_attribute("aria-checked") == "true"))
    driver.find_element(By.ID, "play").click()
    driver.find_element(By.CSS_SELECTOR, '[data-cmd="volume_down"]').click()
    wait_for(lambda: len(backend.actions) >= 2)
    check("browser profile -> space/down", [a[1] for a in backend.actions] == ["space", "down"], backend.actions)

    backend.actions.clear()
    driver.find_element(By.ID, "touchpad-toggle").click()
    time.sleep(1.0)  # the page smooth-scrolls the touchpad into view
    pad = driver.find_element(By.ID, "touchpad")
    ActionChains(driver).move_to_element(pad).click_and_hold().move_by_offset(40, 25).move_by_offset(30, 0) \
        .release().perform()
    wait_for(lambda: any(a[0] == "move" for a in backend.actions))
    moves = [a for a in backend.actions if a[0] == "move"]
    dx = sum(m[1] for m in moves)
    check("touchpad drag -> relative mouse moves", moves and dx > 70, moves)
    backend.actions.clear()
    ActionChains(driver).move_to_element(pad).click().perform()
    check("touchpad tap -> left click", wait_for(lambda: ("click", "left") in backend.actions), backend.actions)

    # Gestures on the now-playing card (profile is "browser" here: seek=arrows, volume=up/down, play=space).
    art = driver.find_element(By.CSS_SELECTOR, "#hero .art")
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", art)
    time.sleep(0.3)
    backend.actions.clear()
    ActionChains(driver).move_to_element(art).click_and_hold().move_by_offset(-90, 0).release().perform()
    check("swipe left on the card seeks back", wait_for(lambda: ("tap", "left", ()) in backend.actions), backend.actions)
    backend.actions.clear()
    ActionChains(driver).move_to_element(art).click_and_hold().move_by_offset(0, -70).release().perform()
    check("swipe up on the card raises volume",
          wait_for(lambda: backend.actions and all(a == ("tap", "up", ()) for a in backend.actions)), backend.actions)
    backend.actions.clear()
    ActionChains(driver).move_to_element(art).double_click().perform()
    check("double-tap on the card toggles playback", wait_for(lambda: backend.actions == [("tap", "space", ())]),
          backend.actions)

    driver.get(f"http://127.0.0.1:{LOCAL_PORT}/?token=WRONGPIN")
    check("wrong PIN is explained",
          wait_for(lambda: "Wrong PIN" in driver.find_element(By.ID, "pair-error").text, 8),
          driver.find_element(By.ID, "conn-text").text)


def main():
    if not (ROOT / "extension/dist/firefox/manifest.json").exists():
        sys.exit("build first: python extension/build.py --relay wss://127.0.0.1:18081")
    site_dir = Path(tempfile.mkdtemp(prefix="rp-site-"))
    make_site(site_dir)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(site_dir / "key.pem"),
                    "-out", str(site_dir / "cert.pem")], check=True, capture_output=True)
    relay_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    relay_ssl.load_cert_chain(site_dir / "cert.pem", site_dir / "key.pem")
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", PAGE_PORT),
        functools.partial(type("Quiet", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}),
                          directory=str(site_dir)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    loop = Loop()
    loop.relay = relay_mod.Relay(ROOT / "web")
    loop.start(loop.relay.serve("127.0.0.1", RELAY_PORT, ssl_context=relay_ssl))
    backend = DryRunBackend()
    local = RemoteServer(Controller(backend), TOKEN, ROOT / "web")
    loop.start(local.serve("127.0.0.1", LOCAL_PORT))
    time.sleep(0.5)

    # The Firefox snap can only read profiles under $HOME.
    tmp_root = Path(os.environ.get("RP_E2E_TMP", Path.home() / "snap/firefox/common/rp-e2e-tmp"))
    tmp_root.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(tmp_root)
    tempfile.tempdir = str(tmp_root)

    opts = Options()
    opts.accept_insecure_certs = True  # the relay's throwaway certificate
    if os.environ.get("HEADFUL") != "1":
        opts.add_argument("-headless")
    opts.set_preference("media.autoplay.default", 0)  # real users have clicked the page before
    opts.set_preference("extensions.webextensions.uuids", json.dumps({GECKO_ID: EXT_UUID}))
    opts.set_preference("extensions.originControls.grantByDefault", True)
    driver = webdriver.Firefox(options=opts, service=Service(shutil.which("geckodriver")))
    try:
        driver.set_window_size(1280, 900)
        driver.install_addon(str(ROOT / "extension/dist/firefox"), temporary=True)
        time.sleep(1.5)
        test_mode_b(driver, loop)
        test_mode_a(driver, backend)
    finally:
        driver.quit()
        httpd.shutdown()
        shutil.rmtree(site_dir, ignore_errors=True)
        shutil.rmtree(tmp_root, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
