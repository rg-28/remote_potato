#!/usr/bin/env bash
# Creates a self-signed TLS certificate for the relay on your LAN, valid for this computer's
# mDNS name (<hostname>.local), localhost and its current LAN IP. Writes relay/certs/{cert,key}.pem.
# Browsers show a one-time warning for it (Firefox on the laptop, Chrome on the phone).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/relay/certs"
mkdir -p "$OUT"

NAME="$(hostname -s | tr '[:upper:]' '[:lower:]').local"
IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}' | head -n1)"
SAN="DNS:$NAME,DNS:localhost,IP:127.0.0.1"
[ -n "$IP" ] && SAN="$SAN,IP:$IP"

openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=$NAME" \
  -addext "subjectAltName=$SAN" -keyout "$OUT/key.pem" -out "$OUT/cert.pem" 2>/dev/null
chmod 600 "$OUT/key.pem"
echo "Wrote $OUT/cert.pem (valid for $SAN)"
