#!/usr/bin/env bash
# Runs the Mode B relay locally (for testing on your LAN, or behind your own HTTPS proxy).
#   scripts/start-relay.sh [--port 8080] [--public-url https://remote.example.com]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/relay/.venv"
REQ="$ROOT/relay/requirements.txt"
if [ ! -x "$VENV/bin/python" ]; then
  "${PYTHON:-python3}" -m venv "$VENV" || { echo "On Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
fi
want="$(sha256sum "$REQ" 2>/dev/null || shasum -a 256 "$REQ")"; want="${want%% *}"
if [ "$(cat "$VENV/.requirements.sha" 2>/dev/null)" != "$want" ]; then
  "$VENV/bin/python" -m pip install --disable-pip-version-check -q -r "$REQ"
  echo "$want" > "$VENV/.requirements.sha"
fi
exec "$VENV/bin/python" "$ROOT/relay/relay.py" "$@"
