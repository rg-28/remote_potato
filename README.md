# Remote Potato

Use your phone as a remote for media on your laptop. Big buttons for play/pause, volume, mute,
seek −10 s/+10 s, next/previous and fullscreen, plus a volume slider and a touchpad.
The phone side is a web page (no install needed) or a small Android app.

There are two ways to connect the phone to the laptop. Both use the same phone UI.

| | **Mode A: local server** | **Mode B: browser extension + relay** |
|---|---|---|
| Controls | the whole OS: media keys, keyboard, mouse | the main `<video>` in a browser tab |
| Laptop needs | Python 3.9+ | Chrome / Edge / Firefox extension |
| Network | phone and laptop on the same Wi-Fi | anywhere; both connect *out* to a relay |
| Shows what's playing | system volume only (Linux) | title, position, volume, play state |
| Touchpad | yes | no |
| Works with | anything that reacts to media keys or shortcuts (VLC, Spotify, browsers, …) | YouTube, Prime Video, any HTML5 player |

```
Mode A   phone ──http/ws (LAN, PIN)──▶ server/ (Python) ──pynput/uinput/ydotool──▶ OS input
Mode B   phone ──https/wss──▶ relay/ ◀──wss── extension/ ──▶ <video>.play(), .volume, .currentTime …
```

Protocol details: [docs/PROTOCOL.md](docs/PROTOCOL.md).

### The phone remote

* **Now-playing card**: the video thumbnail or album art (extension mode), title, channel or artist,
  and a seek bar. In local mode it shows your laptop and the media keys / browser keys switch.
* **Gestures on the card**: swipe ←/→ to seek 10 s (a long swipe seeks 30 s), swipe ↑/↓ for volume,
  double-tap to play or pause. A short on-card flash confirms each one.
* **Thumb zone**: −10 s, previous, play/pause, next, +10 s, then a volume bar (a slider when the
  absolute volume can be set), then Mute, Fullscreen and Skip (or Touchpad in local mode).

---

## Mode A: local server

### Start it

**Windows** (Python 3.9+ from [python.org](https://www.python.org/downloads/), with "Add to PATH" ticked):

```powershell
scripts\start-server.bat                 # or: powershell -ExecutionPolicy Bypass -File scripts\start-server.ps1
```

**Linux** (Python 3.9+ with venv; on Debian/Ubuntu run `sudo apt install python3-venv`):

```bash
scripts/start-server.sh
```

The first run creates `server/.venv` and installs the pinned dependencies.
Any extra arguments are passed to the server, e.g. `scripts/start-server.sh --profile browser`.

The terminal then shows something like:

```
  Remote Potato · Mode A (local server)
  backend : pynput (X11)   profile: media keys
  listen  : 192.168.1.50:8765

  On your phone (same Wi-Fi), open:
    http://192.168.1.50:8765/?token=K7M2QX9P
  PIN: K7M2QX9P
  ▄▄▄▄▄▄▄ (QR code)
```

### Pair the phone

1. Make sure the phone is on the **same Wi-Fi** as the laptop.
2. Scan the QR code with the phone camera and open the link. If you can't scan it, type the URL instead,
   or open `http://<ip>:8765/` and enter the PIN.
3. Optional: use "Add to Home screen" in the browser menu. It opens the remote directly, PIN included.

The PIN changes on every start. To keep the same one (so a bookmark keeps working), use
`--token MYPIN123` or set the `REMOTE_POTATO_TOKEN` environment variable.

### Control profiles

Switch profiles from the phone (segmented control at the top) or with `--profile`:

| Button | `media` (default): system-wide | `browser`: focused window |
|---|---|---|
| play/pause | Play/Pause media key | Space |
| volume ± | Volume Up/Down media keys (system volume) | ↑ / ↓ |
| mute | Mute media key | M |
| seek ±10 s | ← / → | ← / → |
| next / prev | Next/Previous track media keys | Next/Previous track media keys |
| fullscreen | F | F |

* **media**: works whatever has focus, as long as some app handles media keys. Browsers do this
  for YouTube and Prime Video through the Media Session API, and so do Spotify, VLC and most players.
* **browser**: sends keyboard shortcuts to the focused window. The video tab must be in front.
* Each −10/+10 press sends `round(10 / N)` arrow presses, where `N` is `--arrow-seek-seconds`
  (default 10). Prime Video seeks 10 s per arrow; YouTube seeks 5 s, so use `--arrow-seek-seconds 5` there.
* **Volume slider**: shown when the server can set absolute volume. On Linux it uses `wpctl` (PipeWire)
  or `pactl` (PulseAudio) and also shows the current level on the phone. On Windows it's approximate:
  it presses volume-down 50 times, then volume-up `value/2` times (each press moves 2%).

### Server options

```
--host ADDR            bind address (default: the LAN IP). 0.0.0.0 = all interfaces (non-LAN clients still refused)
--port 8765            also REMOTE_POTATO_PORT
--profile media|browser
--backend auto|pynput|uinput|ydotool|dryrun   dryrun = log only, inject nothing (for troubleshooting)
--token PIN            fixed PIN (also REMOTE_POTATO_TOKEN)
--arrow-seek-seconds N
--allow-cidr CIDR      accept another client network, e.g. 100.64.0.0/10 for Tailscale
--allow-origin ORIGIN  allow a web page on another origin to open the WebSocket
--cert FILE --key FILE serve https/wss (enables the screen wake lock on the phone)
--no-qr, -v
```

### Linux: X11 and Wayland

* **X11**: works out of the box with pynput (XTest). This is tested end-to-end; see [Testing](#testing).
* **Wayland**: Wayland deliberately doesn't let apps inject input into other apps. pynput then only
  reaches XWayland windows, and media keys usually don't work at all. When `XDG_SESSION_TYPE=wayland`,
  `--backend auto` tries these instead:
  1. **uinput** (recommended): a virtual keyboard/mouse at the kernel level, which works on every
     compositor. It needs write access to `/dev/uinput`:
     ```bash
     echo uinput | sudo tee /etc/modules-load.d/uinput.conf      # load at boot
     sudo modprobe uinput
     echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' \
       | sudo tee /etc/udev/rules.d/60-remote-potato-uinput.rules
     sudo udevadm control --reload-rules && sudo udevadm trigger
     ```
     `uaccess` grants access to the user logged in at the seat. Log out and back in if it still says
     "permission denied". Uses `python-evdev`, which is already installed as a pynput dependency.
     If pip had to build it: `sudo apt install gcc python3-dev`.
  2. **ydotool** (v1.0+): `sudo apt install ydotool`, then run the `ydotoold` daemon. Your user must be
     able to reach its socket; set `YDOTOOL_SOCKET` if it isn't the default.
  3. Otherwise it falls back to pynput with a warning.

  Force a backend with `--backend uinput` or `--backend ydotool`.

### Firewall

The phone connects *in* to the laptop on TCP 8765, so allow that, preferably for private networks only.

* **Windows Defender Firewall**: on first start Windows asks whether Python may communicate on networks.
  Tick **Private networks** and click Allow. Alternatively, run
  `powershell -ExecutionPolicy Bypass -File scripts\windows-firewall.ps1`, which asks for admin rights
  and adds an inbound rule for TCP 8765 on Private networks (`-Remove` deletes it).
  Your Wi-Fi must be set to **Private**: Settings → Network & internet → Wi-Fi → (network) → Private network.
* **ufw** (Ubuntu): `sudo ufw allow from 192.168.0.0/16 to any port 8765 proto tcp`
  (adjust to your LAN, e.g. `10.0.0.0/8`).
* **firewalld** (Fedora): `sudo firewall-cmd --zone=home --add-port=8765/tcp --permanent && sudo firewall-cmd --reload`

### Security model (Mode A)

* A random 8-character PIN (about 40 bits) is required, checked during the WebSocket handshake with a
  constant-time compare. It's embedded in the QR URL. After 10 failed attempts the client IP is locked
  out for 5 minutes.
* The server binds to the LAN IP only, and refuses clients that aren't from private, loopback or
  link-local addresses.
* WebSocket `Origin` must match the page's host, which blocks other websites in your browser from
  connecting. Messages are capped at 1 KB and validated against a whitelist with clamped values.
  Rate limits: 15 commands/s (burst 30); 120/s for the touchpad. At most 4 phones at once.
* It's plain HTTP on your LAN, so someone sniffing the same Wi-Fi could see the PIN. Use `--cert/--key`
  if that matters. The page sets `Referrer-Policy: no-referrer` and a strict CSP.
* Anyone with the PIN can press media keys, arrows, F/M/Space and move the mouse, and nothing else.
  There is no text input or command execution.

---

## Mode B: browser extension + relay

The extension connects *out* to a relay. The phone connects to the same relay and is paired by a
6-character code. Nothing is installed at OS level, and the phone doesn't have to be on the same network.

### 1. Run a relay

**On this computer, started automatically with the browser (recommended for home use):**

```bash
scripts/install-native-host.sh        # Windows: powershell -ExecutionPolicy Bypass -File scripts\install-native-host.ps1
```

This registers a small native-messaging host (`relay/native_host.py`). The extension asks the browser to
start it when the browser opens, and the browser stops it when you quit, so there's nothing to run by hand.
The installer also creates a self-signed certificate (`scripts/make-lan-cert.sh`) valid for
`<hostname>.local`, `localhost` and the LAN IP. Then:

1. Restart Firefox. On Ubuntu (snap Firefox) a system dialog may ask once whether Firefox may start
   "Remote Potato relay". Allow it.
2. The popup shows **Local relay: running**. If it stays disconnected, click **Open relay page** and
   accept the certificate warning once.
3. Allow TCP 8080 from your LAN in the firewall (see [Firewall](#firewall)).

The extension's default relay URL is `wss://localhost:8080`, which matches. Turn it off under
**Settings → Start the relay on this computer with the browser**, or uninstall with `--uninstall`.
Relay log: `~/.local/state/remote-potato/relay.log`. Chrome/Edge/Brave need the extension ID:
`scripts/install-native-host.sh --chrome-extension-id <id from chrome://extensions>`.
If a relay is already running on the port (e.g. started by hand), the host uses it instead of starting another.

**Local test (same Wi-Fi, Chrome/Edge only):**

```bash
scripts/start-relay.sh            # Windows: powershell -ExecutionPolicy Bypass -File scripts\start-relay.ps1
```

Then set the extension's relay URL to `ws://<laptop-lan-ip>:8080` and open TCP 8080 in the firewall
(same steps as above, with port 8080).

> **Firefox needs `wss://`.** Firefox upgrades `ws://` to `wss://` for WebSockets opened by extensions,
> even for `127.0.0.1`, so a plain `ws://` relay never connects (verified with Firefox 148).
> Either use a public HTTPS relay, or run the relay with TLS: `scripts/start-relay.sh --cert cert.pem --key key.pem`.
> With a self-signed certificate, open `https://<ip>:8080/` once in Firefox and accept the warning.

**Public deployment (recommended; any network, works on cellular):** it **must** be served over
HTTPS/WSS. Otherwise browsers block it (mixed content, Firefox's upgrade) and the pairing code and
commands travel in clear text.

*Docker + Caddy, with automatic Let's Encrypt certificates.* DNS for your domain must point at the
server, and ports 80 and 443 must be open:

```bash
cd relay/deploy
DOMAIN=remote.example.com docker compose up -d --build
```

*Plain Docker behind your own reverse proxy:*

```bash
docker build -f relay/Dockerfile -t remote-potato-relay .          # from the repo root
docker run -d --restart unless-stopped -p 127.0.0.1:8080:8080 \
  -e PUBLIC_URL=https://remote.example.com -e TRUST_PROXY=1 remote-potato-relay
```

nginx needs the WebSocket upgrade headers:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 120s;
}
```

*PaaS (Fly.io, Render, Railway, …):* deploy `relay/Dockerfile` with the repo root as build context.
The platform terminates TLS. The relay listens on `$PORT` (default 8080). Set `PUBLIC_URL` to the app's
https URL and `TRUST_PROXY=1`.

Relay environment variables and flags: `PORT`, `HOST`, `PUBLIC_URL` (used in the QR code and phone link),
`TRUST_PROXY=1` (trust `X-Forwarded-For/-Proto`; only set this behind your own proxy),
`TLS_CERT`/`TLS_KEY` or `--cert/--key`. Health check: `GET /healthz`.

### 2. Install the extension

**Chrome / Edge:** open `chrome://extensions` (or `edge://extensions`), enable **Developer mode**,
click **Load unpacked** and select `extension/src`.

**Firefox (128+):**

```bash
python3 extension/build.py            # writes extension/dist/firefox and .zip files for both browsers
```

Open `about:debugging#/runtime/this-firefox` → **Load Temporary Add-on…** → pick
`extension/dist/firefox/manifest.json`. Temporary add-ons disappear when Firefox restarts. To install
permanently, sign the zip on addons.mozilla.org (it can be unlisted).

To bake your relay into the builds so users don't need to type it:
`python3 extension/build.py --relay wss://remote.example.com`.
Otherwise set it in the popup: **Settings → Relay URL → Save**.

### 3. Pair

Click the extension icon. The popup shows the **pairing code**, a **QR code** and the phone link,
a short link like `https://rg.local:8080/K7M2QX`. Scan it, or type that link on the phone. The popup shows "Phone connected", and
the toolbar badge shows **ON**.

* **No QR needed after the first time:** the code stays the same, so bookmark the link or use
  "Add to Home screen". `<hostname>.local` is your computer's mDNS name (Avahi on Linux, Bonjour on
  Windows/macOS). It keeps working when the router hands out a new IP. Android resolves `.local` names
  on most phones running Android 12+. If yours doesn't, use the IP form, `https://192.168.1.3:8080/K7M2QX`.
  Visiting the relay without a code (`https://rg.local:8080/`) offers the last code used on that phone.
* **Which video is controlled:** in order of preference, the tab you pinned with **Control this tab**,
  then a video that's currently playing, then the main video in the active tab, then the most recently
  used one. Inside a page, the largest visible video wins. Looping or small muted videos (hover
  previews, hero trailers) are ignored. Videos inside iframes are supported.
* **New code** in Settings rotates the code and disconnects the current phone. The code survives
  browser restarts and relay restarts. Only one phone per code: a second phone takes over and the
  first is told so.

### How the extension controls video

It calls the standard element APIs: `play()`/`pause()`, `volume` (5% steps; volume-up unmutes),
`muted`, `currentTime` (clamped), plus site-specific helpers:

* **next/previous**: triggers the page's own Media Session "next track"/"previous track" action, the
  same thing your keyboard's ⏭/⏮ media keys do. This works on YouTube, YouTube Music, Spotify Web,
  SoundCloud and most players. A tiny script (`mainworld.js`) runs in the page to see those handlers.
  If the page has none, it clicks the site's own button (YouTube, YouTube Music, Prime Video next episode).
  "Previous" behaves like the site's ⏮ button: more than ~3 s into a track it restarts the track, and a
  quick second press goes to the previous one. On YouTube outside a playlist that means the previous
  page in your history. Sites with neither handler nor button don't support "next" (the phone shows a
  notice). For tabs that were already open when the extension loaded, reload the tab once.
* **skip**: presses the Skip button the site is showing right now: YouTube's *Skip Ad*, Prime Video's
  *Skip Intro* / *Skip Recap*, or any visible "Skip …" button on other sites. The phone's Skip button
  turns orange while there's something to skip. Otherwise it says "Nothing to skip right now".
  Unskippable ads can't be skipped. Extension mode only.
* **fullscreen**: `requestFullscreen()` requires a real user gesture, which a remote command never is,
  so browsers refuse it. The extension falls back to stretching the player over the whole page and
  switching the browser window to fullscreen (like F11). Press the button again, or Esc, to undo.
* **play()**: may be refused by the browser's autoplay policy if you haven't interacted with the page
  yet. Click anywhere on the page once.

### Security and privacy (Mode B)

* Pairing codes are 6 characters (about 30 bits). Wrong guesses are limited to 20 per 5 minutes per
  IP, then that IP is locked out for 10 minutes. The extension's reconnect secret is 192-bit.
* The relay only forwards whitelisted commands from phone to extension and sanitised status from
  extension to phone. The phone can't send status and the extension can't send commands. Messages
  are capped at 1–2 KB and rate-limited. The relay also caps the number of rooms and connections per IP.
* The relay sees commands and the controlled tab's **title and site name**, so run your own relay.
* The extension needs "read and change all your data on all websites" because it has to find the
  `<video>` on any site. It doesn't read or send page content other than the title.

---

## Android app

`android/` is a small Kotlin app (no AndroidX; its only dependency is
[zxing-android-embedded](https://github.com/journeyapps/zxing-android-embedded) for QR scanning).
It opens the same phone UI from either mode and adds:

* a built-in QR scanner, and it remembers the last link
* **hardware volume buttons control the laptop** (can be turned off in the setup screen)
* keeps the screen on while the remote is open. Back returns to the setup screen.

Build it with Android Studio (open the `android/` folder, then Run), or from the command line with
JDK 17+ and the Android SDK (platform 34):

```bash
cd android
gradle wrapper --gradle-version 8.9      # once, if you don't have ./gradlew yet
./gradlew assembleDebug                  # -> app/build/outputs/apk/debug/app-debug.apk
adb install app/build/outputs/apk/debug/app-debug.apk
```

The app allows cleartext HTTP because Mode A is plain HTTP on your LAN.

---

## Testing

```bash
# Mode A: unit tests + real WebSocket integration tests (dry-run backend, nothing is injected)
cd server && .venv/bin/python -m unittest discover -s tests -t .

# Relay: integration tests with real WebSocket clients as extension and phone
cd relay && ../server/.venv/bin/python -m unittest discover -s tests

# Real key injection on X11, inside Docker + Xvfb (no keys are pressed on your desktop)
scripts/test-x11-docker.sh

# Real Firefox: extension + relay + phone + web UI, and the web UI against Mode A
#   needs: pip install selenium==4.27.1, geckodriver, ffmpeg, openssl
python3 extension/build.py --relay wss://127.0.0.1:18081
python3 extension/tests/e2e_firefox.py
```

What they cover:

* **Protocol and validation**: unknown commands, NaN/inf/bool values, clamping, oversized messages
  (close code 1009).
* **Mode A server**: PIN required (401), case-insensitive PIN, lockout (429), foreign Origin (403),
  non-LAN client (403), max clients (503), rate limits, profile switching broadcast, static files and
  security headers, no path traversal, command → backend mapping for both profiles, mouse-move
  coalescing, a backend crash not killing the worker.
* **Backends**: exact `ydotool` command lines and uinput event sequences (mocked), Wayland auto-selection,
  and **pynput on a real X server**. The X11 test runs the real server process, connects over WebSocket,
  and checks with an XRecord listener that the expected keys, mouse moves, clicks and scrolls arrive,
  for both profiles.
* **Relay**: pairing, both forwarding directions, status sanitising, last status for late phones,
  reconnect with secret, code kept across relay restarts, quick reconnect hidden from the phone,
  second phone takes over, code rotation, reaper, rate limits, room cap, code guessing lockout, QR endpoint.
* **Firefox e2e** (55 checks): the built extension pairs through the popup (code and QR); every command
  works on a real `<video>` (play/pause, volume, set_volume, mute, volume-up unmutes, seek, seek_to,
  clamping, prev, next → "unsupported", next/prev through a page's Media Session handlers, skip (clicks a visible Skip button, ignores "Skip navigation" and countdowns), artwork and artist on the phone, pseudo-fullscreen covering the viewport and back); the decoy
  preview video is left alone; a video inside an iframe is controlled; the extension reconnects with
  the same code; the real phone UI works in relay mode (title, play icon, seeking) and explains unknown
  codes; the phone UI works against Mode A (buttons, profile switch, touchpad drag and tap, swipe and
  double-tap gestures on the card, wrong PIN).
  A separate 150 s idle run confirmed Firefox keeps the background connected.
* **Android app**: built (debug + minified release, lint clean of errors) and run on an API 34
  emulator against a real Mode A server: setup screen, opening the URL, button taps (one event per
  tap), **hardware volume keys → laptop volume** (the phone's own volume is untouched), touchpad drag
  and tap, auto-reconnect after a server restart.

**Not tested (no way to run them here):**

* Real playback on **primevideo.com** and **youtube.com**: DRM, logins and their changing DOM. The
  site selectors (next buttons, player containers, title cleanup) are best effort. Prime Video's
  `currentTime` may be offset from the time its own UI shows, which affects only the displayed position.
* **Chrome/Edge**: the extension was only run in Firefox. The Chrome manifest wasn't loaded in Chrome;
  `ws://` relays from a Chrome extension are expected to work, but that's untested.
* **Windows**: no Windows machine. The pynput SendInput path, VK-code letters, the `.ps1`/`.bat`
  scripts, the firewall script, and `KeyStepVolume` are untested.
* **Wayland**: uinput and ydotool are unit-tested with mocks only (no `/dev/uinput` access here).
* Whether media keys reach a particular app is up to the OS and the app.
* The Android QR scanner (the emulator has no real camera), and the app on a physical phone.
* Real phones (iOS Safari / Android Chrome) and the two-finger touchpad gestures (scroll,
  right-click), which adb can't simulate.

---

## Troubleshooting

**The phone can't open the page**
* Same Wi-Fi? Guest networks and some routers isolate clients ("AP/client isolation"). Use the main network.
* Firewall: see [Firewall](#firewall). On Windows, check the Wi-Fi is set to *Private*.
* The laptop has several interfaces (VPN, Docker, Ethernet + Wi-Fi) and the wrong IP was picked:
  start with `--host <wifi-ip>` (find it with `ip -4 addr` or `ipconfig`).
* A VPN on the laptop or phone may route LAN traffic away. Pause it.

**"Wrong PIN"**: the PIN changes on every restart. Rescan the QR, or use `--token`.
**"Too many attempts"**: wait 5 minutes, or restart the server.

**Buttons do nothing (Mode A)**
* Run with `-v` and watch the log: if commands arrive, it's an injection or focus issue.
* `browser` profile: the browser window must be focused, and on YouTube the player must have keyboard
  focus (click the video once).
* `media` profile: nothing handles media keys. In Chrome, check `chrome://flags/#hardware-media-key-handling`
  is enabled.
* Windows: keys can't reach windows running as Administrator unless the server runs as Administrator too (UIPI).
* Linux Wayland: see [Wayland](#linux-x11-and-wayland). `backend: pynput (Wayland)` in the banner
  means the fallback is in use.
* Seek jumps the wrong amount: set `--arrow-seek-seconds`.

**Extension popup says "Disconnected"**
* Check the relay URL (Settings). Use `wss://` for a public relay, and always for Firefox.
* Open `https://<relay>/healthz` in the browser: it should say `ok`.
* The service worker log: `chrome://extensions` → Remote Potato → "service worker" → Console.
  In Firefox: `about:debugging` → Inspect.

**"No video found on the tab"**: reload the page (tabs opened before the extension was installed may
miss the content script). Click **Control this tab** in the popup if several tabs have videos.
Videos in closed shadow DOM, canvas/WebGL players and plugin players can't be controlled.

**Fullscreen doesn't fill the screen on a site**: the player is in a cross-origin iframe, or the site's
CSS fights the pseudo-fullscreen. Use the site's own fullscreen button, or the `F` key in Mode A.

**Phone says "Another phone connected"**: only one phone per pairing code (Mode B). Reload to take
control back.

---

## Project layout

```
web/          shared phone UI: index.html, app.js, style.css, manifest.webmanifest
server/       Mode A, Python package remote_server
  remote_server/app.py        HTTP + WebSocket server, auth, rate limits, input worker thread
  remote_server/backends.py   pynput / uinput / ydotool / dryrun
  remote_server/profiles.py   media vs browser key mapping, system volume
  remote_server/protocol.py   message validation (shared with the relay)
  remote_server/netutil.py    PIN, LAN checks, token bucket, lockout (shared with the relay)
  tests/                      unittest suites + x11_e2e.py
relay/        Mode B relay (relay.py), native_host.py (relay started by the browser), Dockerfile, deploy/, tests/
extension/    src/ (MV3: background.js, content.js, popup.*), build.py, tests/e2e_firefox.py
android/      Kotlin WebView app
scripts/      start-server.{sh,ps1,bat}, start-relay.{sh,ps1}, install-native-host.{sh,ps1},
              make-lan-cert.sh, windows-firewall.ps1, test-x11-docker.sh
docs/         PROTOCOL.md
```

Dependencies are pinned in `server/requirements.txt` (websockets, pynput + its platform deps, qrcode)
and `relay/requirements.txt` (websockets, qrcode). The web UI and extension have no dependencies.

---

## License

[MIT](LICENSE) © 2026 Rajan Gupta.

Third-party dependencies keep their own licenses: websockets, qrcode, evdev and colorama (BSD),
six (MIT), pynput and python-xlib (LGPL; installed separately, unmodified), and ZXing /
zxing-android-embedded (Apache-2.0), which is bundled into the Android APK. If you distribute the
APK, include ZXing's Apache-2.0 notice; the extension and web UI bundle no third-party code.
