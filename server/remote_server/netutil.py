"""Small networking and security helpers."""

from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
import socket
import time

TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


def new_token(length: int = 8) -> str:
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(length))


def normalize_token(token: str) -> str:
    return token.strip().upper().replace("-", "").replace(" ", "")


def tokens_match(given: str | None, expected: str) -> bool:
    if not given:
        return False
    return hmac.compare_digest(normalize_token(given).encode(), expected.encode())


def lan_ip() -> str:
    """Best guess at this machine's LAN address (the interface with the default route)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # UDP connect sends no packets; it only selects the outgoing interface.
        s.connect(("10.254.254.254", 1))
        ip = s.getsockname()[0]
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ipaddress.ip_address(ip).is_private and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def parse_ip(addr: str):
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def is_lan_client(addr: str, extra_networks=()) -> bool:
    """True for loopback, RFC1918/ULA, link-local, or an explicitly allowed network."""
    try:
        ip = parse_ip(addr)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_private:
        return True
    return any(ip in net for net in extra_networks)


class TokenBucket:
    """Classic token bucket: `rate` tokens/second, holding at most `burst`."""

    def __init__(self, rate: float, burst: float, clock=time.monotonic):
        self.rate = rate
        self.burst = burst
        self.tokens = burst
        self._clock = clock
        self._last = clock()

    def allow(self, cost: float = 1.0) -> bool:
        now = self._clock()
        self.tokens = min(self.burst, self.tokens + (now - self._last) * self.rate)
        self._last = now
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False


class FailureTracker:
    """Locks out an IP after too many failed auth attempts within a window."""

    def __init__(self, max_failures: int = 5, window: float = 300, lockout: float = 300,
                 clock=time.monotonic):
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def is_locked(self, key: str) -> bool:
        until = self._locked_until.get(key)
        if until is None:
            return False
        if self._clock() >= until:
            del self._locked_until[key]
            return False
        return True

    def record_failure(self, key: str) -> None:
        now = self._clock()
        recent = [t for t in self._failures.get(key, []) if now - t < self.window]
        recent.append(now)
        if len(recent) >= self.max_failures:
            self._locked_until[key] = now + self.lockout
            recent = []
        self._failures[key] = recent
        if len(self._failures) > 10_000:  # bound memory if something scans us
            self._failures.clear()

    def record_success(self, key: str) -> None:
        self._failures.pop(key, None)


class _QuietHandshakeFailures(logging.Filter):
    """websockets logs a full traceback for every connection that closes before sending a
    complete HTTP request: browsers' speculative pre-connects, TLS clients hitting a plain
    port, port scanners. Reduce those to one debug line."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg == "opening handshake failed" and record.exc_info:
            exc = record.exc_info[1]
            cause = exc.__cause__ if exc is not None else None
            logging.getLogger(record.name).debug("dropped incomplete connection: %s", cause or exc)
            return False
        return True


def quiet_handshake_failures() -> None:
    logger = logging.getLogger("websockets.server")
    if not any(isinstance(f, _QuietHandshakeFailures) for f in logger.filters):
        logger.addFilter(_QuietHandshakeFailures())
