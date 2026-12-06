"""Native-messaging host: lets the browser extension start the relay together with the browser.

The browser launches this process when the extension calls
runtime.connectNative("com.remotepotato.relay") and ends it when that port closes (the browser
quits, or the option is switched off). The relay runs inside this process, so nothing is left
behind. Register it once with scripts/install-native-host.sh (or .ps1), which also fixes the
relay options passed on the command line here.

Messages, both directions: 4-byte native-endian length + UTF-8 JSON.
    host -> extension  {"t": "relay", "state": "running" | "already-running" | "failed",
                        "port": 8080, "publicUrl": "https://rg.local:8080", "error": "..."}
    extension -> host  {"t": "ping"} -> {"t": "pong"};  {"t": "status"} -> the "relay" message again
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import ssl
import struct
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import relay as relay_mod  # noqa: E402

HOST_NAME = "com.remotepotato.relay"
MAX_MESSAGE = 1 << 20


def default_log_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "remote-potato" / "relay.log"


def read_message(stream) -> dict | None:
    """Read one framed message; None on EOF or a malformed frame."""
    header = stream.read(4)
    if len(header) < 4:
        return None
    (length,) = struct.unpack("=I", header)
    if length > MAX_MESSAGE:
        return None
    data = stream.read(length)
    if len(data) < length:
        return None
    try:
        msg = json.loads(data)
    except ValueError:
        return {}
    return msg if isinstance(msg, dict) else {}


class Writer:
    def __init__(self, stream):
        self._stream = stream
        self._lock = threading.Lock()

    def send(self, msg: dict) -> None:
        data = json.dumps(msg).encode()
        with self._lock:
            try:
                self._stream.write(struct.pack("=I", len(data)) + data)
                self._stream.flush()
            except (BrokenPipeError, OSError):
                pass  # browser already gone


def port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


async def run(args, stdin, out: Writer) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    state = {"t": "relay", "state": "starting", "port": args.port, "publicUrl": args.public_url}

    def report(**patch) -> None:
        state.update(patch)
        out.send(state)

    def reader() -> None:
        while (msg := read_message(stdin)) is not None:
            if msg.get("t") == "ping":
                out.send({"t": "pong"})
            elif msg.get("t") == "status":
                out.send(state)
        loop.call_soon_threadsafe(stop.set)  # browser closed the port

    threading.Thread(target=reader, name="native-stdin", daemon=True).start()

    if port_in_use(args.port):
        # Started by hand, or by another browser: use it, don't fight over the port.
        logging.info("port %d already in use; assuming a relay is running", args.port)
        report(state="already-running")
        await stop.wait()
        return 0

    ssl_context = None
    if args.cert:
        try:
            ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_context.load_cert_chain(args.cert, args.key)
        except (OSError, ssl.SSLError) as exc:
            report(state="failed", error=f"TLS certificate: {exc}")
            return 1

    relay = relay_mod.Relay(Path(args.web_dir), public_url=args.public_url)
    ready = loop.create_future()
    server = asyncio.create_task(relay.serve(args.host, args.port, ready=ready, ssl_context=ssl_context))
    await asyncio.wait({ready, server}, return_when=asyncio.FIRST_COMPLETED)
    if not ready.done():
        exc = server.exception() if server.done() else None
        report(state="failed", error=str(exc) or "relay did not start")
        return 1

    logging.info("relay running on %s:%d (public url %s)", args.host, args.port, args.public_url)
    report(state="running")
    stopper = asyncio.create_task(stop.wait())
    await asyncio.wait({server, stopper}, return_when=asyncio.FIRST_COMPLETED)
    if server.done() and server.exception():
        report(state="failed", error=str(server.exception()))
    server.cancel()
    stopper.cancel()
    logging.info("browser disconnected; relay stopped")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--public-url")
    p.add_argument("--web-dir", default=str(HERE.parent / "web"))
    p.add_argument("--log-file", type=Path, default=default_log_file())
    # Browsers append their own arguments (manifest path / extension id / parent window): ignore them.
    args, _unknown = p.parse_known_args(argv)

    args.log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=args.log_file, level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)

    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # stdout belongs to the protocol; stray prints must not corrupt it
    out = Writer(stdout)
    try:
        code = asyncio.run(run(args, stdin, out))
    except Exception as exc:  # noqa: BLE001 - report anything to the extension, then fail
        logging.exception("native host crashed")
        out.send({"t": "relay", "state": "failed", "error": str(exc)})
        code = 1
    # The stdin reader thread may still be blocked in read(); a normal interpreter shutdown would
    # then abort trying to lock stdin. Everything is flushed, so leave immediately.
    logging.shutdown()
    os._exit(code)


if __name__ == "__main__":
    main()
