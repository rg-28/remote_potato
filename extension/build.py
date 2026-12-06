"""Builds browser-specific packages from src/.

    python build.py                                  -> dist/chrome/, dist/firefox/ + .zip files
    python build.py --relay wss://remote.example.com -> same, with your relay as the default

Chrome/Edge can also load src/ directly ("Load unpacked"); Firefox needs dist/firefox
because it uses background.scripts instead of a service worker.
"""

import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
DIST = HERE / "dist"
GECKO_ID = "remote-potato@example.org"


def chrome_manifest(base: dict) -> dict:
    return base


def firefox_manifest(base: dict) -> dict:
    m = json.loads(json.dumps(base))
    m.pop("minimum_chrome_version", None)
    m["background"] = {"scripts": ["background.js"]}
    m["browser_specific_settings"] = {"gecko": {"id": GECKO_ID, "strict_min_version": "121.0"}}
    return m


DEFAULT_RELAY = "wss://localhost:8080"
DEFAULT_RELAY_LINE = f"const DEFAULTS = {{ relayUrl: '{DEFAULT_RELAY}', enabled: true, autoStartRelay: true }};"


def build(target: str, transform, relay: str | None = None) -> Path:
    out = DIST / target
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SRC, out, ignore=shutil.ignore_patterns(".*", "manifest.json"))
    manifest = transform(json.loads((SRC / "manifest.json").read_text()))
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    if relay:
        bg = out / "background.js"
        text = bg.read_text()
        if DEFAULT_RELAY_LINE not in text:
            raise SystemExit("background.js DEFAULTS line changed; update build.py")
        bg.write_text(text.replace(DEFAULT_RELAY_LINE, DEFAULT_RELAY_LINE.replace(DEFAULT_RELAY, relay)))
    zip_path = DIST / f"remote-potato-{target}-{manifest['version']}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(out).as_posix())
    return zip_path


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--relay", help="default relay URL baked into the build (ws:// or wss://)")
    args = p.parse_args()
    if args.relay and not args.relay.startswith(("ws://", "wss://")):
        p.error("--relay must start with ws:// or wss://")
    if args.relay and "'" in args.relay:
        p.error("invalid relay URL")
    DIST.mkdir(exist_ok=True)
    for target, fn in (("chrome", chrome_manifest), ("firefox", firefox_manifest)):
        print("built", build(target, fn, args.relay).relative_to(HERE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
