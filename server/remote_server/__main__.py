"""Entry point: python -m remote_server [options]"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import ssl
import sys
from pathlib import Path

from . import __version__
from .app import RemoteServer
from .backends import BackendUnavailable, create_backend, is_wayland
from .netutil import lan_ip, new_token, normalize_token
from .profiles import PROFILE_LABELS, PROFILES, Controller, SystemVolume

DEFAULT_WEB_DIR = Path(__file__).resolve().parents[2] / "web"


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="remote_server", description="Phone-as-remote, local server (Mode A).")
    p.add_argument("--host", help="address to bind (default: this machine's LAN IP). "
                                  "Use 0.0.0.0 to listen on all interfaces; non-LAN clients are still refused.")
    p.add_argument("--port", type=int, default=int(os.environ.get("REMOTE_POTATO_PORT", 8765)))
    p.add_argument("--profile", choices=sorted(PROFILES), default="media",
                   help="media = system-wide media keys; browser = space/arrows/f/m (default: media)")
    p.add_argument("--backend", choices=["auto", "pynput", "uinput", "ydotool", "dryrun"], default="auto",
                   help="input injection method (default: auto)")
    p.add_argument("--token", default=os.environ.get("REMOTE_POTATO_TOKEN"),
                   help="fixed PIN instead of a random one (also REMOTE_POTATO_TOKEN)")
    p.add_argument("--arrow-seek-seconds", type=float, default=10,
                   help="seconds one arrow-key press seeks in your player; -10/+10 buttons press "
                        "round(10 / this) times (default 10; YouTube uses 5)")
    p.add_argument("--allow-cidr", action="append", default=[], metavar="CIDR",
                   help="extra client network to accept, e.g. 100.64.0.0/10 for Tailscale (repeatable)")
    p.add_argument("--allow-origin", action="append", default=[], metavar="ORIGIN",
                   help="extra web Origin allowed to open the WebSocket (repeatable)")
    p.add_argument("--cert", help="TLS certificate (PEM) to serve https/wss")
    p.add_argument("--key", help="TLS private key (PEM)")
    p.add_argument("--web-dir", type=Path, default=DEFAULT_WEB_DIR, help=argparse.SUPPRESS)
    p.add_argument("--no-qr", action="store_true", help="don't print the QR code")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if bool(args.cert) != bool(args.key):
        p.error("--cert and --key must be given together")
    return args


def print_qr(url: str) -> None:
    try:
        import qrcode
    except ImportError:
        print("  (install 'qrcode' to get a QR code here)")
        return
    if sys.platform == "win32":
        try:
            import colorama
            colorama.just_fix_windows_console()
        except ImportError:
            pass
    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(url)
    qr.make(fit=True)
    try:
        qr.print_ascii(tty=sys.stdout.isatty(), invert=True)
    except (OSError, UnicodeEncodeError):
        print("  (terminal can't display the QR code; type the URL instead)")


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.INFO if args.verbose else logging.WARNING)

    try:
        backend = create_backend(args.backend)
    except BackendUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    # dryrun must not touch the real system volume either.
    volume = None if backend.name == "dryrun" else SystemVolume.detect(backend)
    controller = Controller(backend, args.profile, args.arrow_seek_seconds, volume)
    token = normalize_token(args.token) if args.token else new_token()
    networks = [ipaddress.ip_network(c, strict=False) for c in args.allow_cidr]

    host = args.host or lan_ip()
    url_host = lan_ip() if host in ("0.0.0.0", "::") else host
    scheme = "https" if args.cert else "http"
    url = f"{scheme}://{url_host}:{args.port}/?token={token}"

    ssl_context = None
    if args.cert:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(args.cert, args.key)

    server = RemoteServer(controller, token, args.web_dir, extra_networks=networks,
                          allowed_origins=args.allow_origin)

    session = "Wayland" if is_wayland() else ("X11" if sys.platform.startswith("linux") else sys.platform)
    print()
    print("  Remote Potato · Mode A (local server)")
    print(f"  backend : {backend.name} ({session})   profile: {PROFILE_LABELS[args.profile]}")
    print(f"  listen  : {host}:{args.port}")
    print()
    print("  On your phone (same Wi-Fi), open:")
    print(f"    {url}")
    print(f"  PIN: {token}")
    print()
    if not args.no_qr:
        print_qr(url)
    if url_host.startswith("127."):
        print("  warning: no LAN address found; the phone won't be able to reach 127.0.0.1.")
    print("  Ctrl+C to stop.\n")

    try:
        asyncio.run(server.serve(host, args.port, ssl_context))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        print(f"error: cannot listen on {host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
