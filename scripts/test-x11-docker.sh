#!/usr/bin/env bash
# Runs the pynput/X11 end-to-end test inside a throwaway container with Xvfb,
# so no real keys are pressed on your desktop.
set -euo pipefail
cd "$(dirname "$0")/.."
docker build -q -t remote-potato-x11-test -f - . <<'DOCKERFILE'
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends xvfb xauth xkb-data x11-xkb-utils gcc libc6-dev linux-libc-dev \
    && rm -rf /var/lib/apt/lists/*
COPY server/requirements.txt /app/server/requirements.txt
RUN pip install --no-cache-dir -r /app/server/requirements.txt
COPY server /app/server
COPY web /app/web
WORKDIR /app/server
DOCKERFILE
docker run --rm -e PYTHONUNBUFFERED=1 remote-potato-x11-test timeout -s INT 120 xvfb-run -a -s "-screen 0 1280x800x24" python tests/x11_e2e.py
