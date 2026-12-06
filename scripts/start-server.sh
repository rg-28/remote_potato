#!/usr/bin/env bash
# One-command start for Mode A on Linux (and macOS). Extra args go to the server, e.g.:
#   scripts/start-server.sh --profile browser
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/server/.venv"
REQ="$ROOT/server/requirements.txt"
PY="${PYTHON:-python3}"

if [ ! -x "$VENV/bin/python" ]; then
  echo "Creating virtualenv in server/.venv ..."
  "$PY" -m venv "$VENV" || {
    echo "Could not create a venv. On Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
fi

want="$(sha256sum "$REQ" 2>/dev/null || shasum -a 256 "$REQ")"; want="${want%% *}"
if [ "$(cat "$VENV/.requirements.sha" 2>/dev/null)" != "$want" ]; then
  echo "Installing dependencies ..."
  "$VENV/bin/python" -m pip install --disable-pip-version-check -q -r "$REQ" || {
    echo "pip install failed. If 'evdev' failed to build: sudo apt install gcc python3-dev" >&2; exit 1; }
  echo "$want" > "$VENV/.requirements.sha"
fi

cd "$ROOT/server"
exec "$VENV/bin/python" -m remote_server "$@"
