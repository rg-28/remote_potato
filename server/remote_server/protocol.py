"""Message validation for the phone -> server protocol (see docs/PROTOCOL.md)."""

from __future__ import annotations

import math

SIMPLE_COMMANDS = frozenset({
    "play_pause", "play", "pause",
    "volume_up", "volume_down", "mute",
    "next", "prev", "fullscreen",
    "skip",  # press the site's Skip Ad / Skip Intro button (extension only)
})
ALL_COMMANDS = SIMPLE_COMMANDS | {"seek", "seek_to", "set_volume", "mouse_move", "mouse_click", "scroll"}
MOUSE_COMMANDS = frozenset({"mouse_move", "mouse_click", "scroll"})
MOUSE_BUTTONS = ("left", "right", "middle")


class ProtocolError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _number(msg: dict, key: str, lo: float, hi: float, default=None) -> float:
    value = msg.get(key, default)
    # bool is a subclass of int; reject it explicitly.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProtocolError("bad_request", f"'{key}' must be a number")
    return min(hi, max(lo, float(value)))


def parse_command(msg: dict) -> dict:
    """Validate a {"t": "cmd", ...} message and return a normalised copy.

    Raises ProtocolError on anything unexpected; values are clamped to sane ranges.
    """
    cmd = msg.get("cmd")
    if not isinstance(cmd, str) or cmd not in ALL_COMMANDS:
        raise ProtocolError("unknown_command", str(cmd)[:32])
    if cmd in SIMPLE_COMMANDS:
        return {"cmd": cmd}
    if cmd == "seek":
        delta = _number(msg, "delta", -3600, 3600)
        if delta == 0:
            raise ProtocolError("bad_request", "'delta' must be non-zero")
        return {"cmd": cmd, "delta": delta}
    if cmd == "seek_to":
        return {"cmd": cmd, "value": _number(msg, "value", 0, 24 * 3600)}
    if cmd == "set_volume":
        return {"cmd": cmd, "value": round(_number(msg, "value", 0, 100))}
    if cmd == "mouse_move":
        return {"cmd": cmd, "dx": round(_number(msg, "dx", -500, 500)),
                "dy": round(_number(msg, "dy", -500, 500))}
    if cmd == "scroll":
        return {"cmd": cmd, "dy": round(_number(msg, "dy", -50, 50))}
    # mouse_click
    button = msg.get("button", "left")
    if button not in MOUSE_BUTTONS:
        raise ProtocolError("bad_request", "'button' must be left, right or middle")
    return {"cmd": cmd, "button": button}
