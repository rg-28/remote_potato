# Remote Potato protocol

All messages are JSON objects in WebSocket **text** frames. Every message has a `t` (type) field.
Unknown fields are ignored. Numbers are clamped server-side to the ranges below.

## Endpoints

| Server | Endpoint | Who | Auth |
|---|---|---|---|
| Local server (Mode A) | `GET /ws?token=PIN` | phone | PIN, checked during the handshake (401 if missing or wrong, 429 when locked out, 403 for non-LAN clients or a foreign `Origin`, 503 when full) |
| Local server | `GET /auth?token=PIN` | phone UI | 204 / 401 / 429. Lets the UI explain why a WebSocket failed. Counts toward the lockout. |
| Relay (Mode B) | `GET /ws/ext` | extension | none. The first message must be `register` |
| Relay | `GET /ws/phone?code=CODE` | phone | pairing code (404 unknown, 429 locked out) |
| Relay | `GET /pair-check?code=CODE` | phone UI | 204 / 404 / 429 |
| Relay | `GET /qr.svg?code=CODE` | extension popup | QR code for the phone link `PUBLIC_URL/CODE` |
| Relay | `GET /CODE` | phone | short link: 302 redirect to `/?code=CODE` |
| both | `GET /info.json` | phone UI | `{"mode": "local" \| "relay"}` |
| both | `GET /`, `/app.js`, … | phone | the shared web UI |

The phone UI picks its mode from its own URL: `?token=` means the local server, `?code=` means the relay.
`&server=wss://host` overrides which host it connects to.

Limits: 1 KB per message (2 KB extension → relay). Phone commands: 15/s with a burst of 30.
Mouse commands (Mode A only): 120/s. Error replies are throttled to 1 per second.

## Phone → server/relay

```jsonc
{"t": "cmd", "cmd": "play_pause"}          // also: play, pause, volume_up, volume_down, mute, next, prev, fullscreen
{"t": "cmd", "cmd": "skip"}                // Mode B: press the site's visible Skip Ad / Skip Intro / Skip Recap button
{"t": "cmd", "cmd": "seek", "delta": -10}  // seconds, ±3600, non-zero
{"t": "cmd", "cmd": "seek_to", "value": 95.5}   // absolute seconds (Mode B)
{"t": "cmd", "cmd": "set_volume", "value": 40}  // 0..100
{"t": "cmd", "cmd": "mouse_move", "dx": 4, "dy": -2}      // Mode A only, ±500
{"t": "cmd", "cmd": "mouse_click", "button": "left"}      // left | right | middle
{"t": "cmd", "cmd": "scroll", "dy": 2}                    // wheel clicks, positive = down
{"t": "profile", "profile": "media" | "browser"}          // Mode A only, broadcast to all phones
{"t": "ping"}                                             // -> {"t": "pong"}
```

## Server/relay → phone

```jsonc
{"t": "hello", "mode": "local", "profile": "media", "profiles": {...}, "caps": [...], "backend": "pynput"}
{"t": "hello", "mode": "relay", "caps": [...], "peer": true}   // peer = extension connected
{"t": "profile", "profile": "browser"}
{"t": "peer", "connected": false}
{"t": "status", "paused": false, "volume": 0.8, "muted": false, "time": 61.2, "duration": 5400,
 "title": "…", "site": "primevideo.com", "fullscreen": false, "canSkip": false,
 "artist": "…", "artwork": "https://…"}   // artwork: https image URLs only (the relay drops anything else)   // Mode B; Mode A sends only volume/muted (Linux)
{"t": "error", "code": "rate_limited" | "bad_json" | "bad_request" | "unknown_command" | "unknown_type"
                     | "unsupported" | "no_peer" | "no_video" | "no_tab" | "no_skip" | "failed" | "busy"
                     | "replaced" | "room_closed", "detail": "…"}
```

`caps` lists the commands the other side supports, plus feature flags: `mouse` and `profile` (Mode A),
`status` (Mode B sends player state). The UI hides controls that aren't in `caps`.

Close codes: `4000` means another phone took over this pairing code (the UI stops reconnecting).
`4004` means the pairing code no longer exists.

## Extension ↔ relay

```jsonc
// extension -> relay
{"t": "register", "code": "K7M2QX", "secret": "…", "version": 1}  // code/secret optional: reclaim a previous code
{"t": "status", ...same fields as above...}   // sanitised by the relay, max 10/s
{"t": "error", "code": "no_video" | "no_tab" | "failed" | "unsupported" | "no_skip"}   // forwarded to the phone
{"t": "new_code"}                              // rotate code; the current phone is disconnected
{"t": "ping"}

// relay -> extension
{"t": "registered", "code": "K7M2QX", "secret": "…", "phoneUrl": "https://relay/K7M2QX", "peer": false}
{"t": "cmd", "cmd": "seek", "delta": 10}     // validated phone command (no mouse commands)
{"t": "peer", "connected": true}
```

The `secret` lets an MV3 service worker that was suspended and restarted get the **same** code back.
If the relay itself restarted, it re-creates the room with that code and secret, as long as the code is free.
When the extension disconnects, the relay waits 5 s before telling the phone (`peer: false`), so a quick
service-worker restart is invisible. Rooms are deleted 10 minutes after the extension disconnects.
