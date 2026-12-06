"""Map protocol commands onto backend actions for the selectable control profiles."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys

from .backends import Backend

log = logging.getLogger(__name__)

PROFILES = {
    # System-wide media keys: work regardless of which window has focus
    # (as long as some app/OS component handles media keys).
    "media": {
        "play_pause": ("media_play_pause",),
        "volume_up": ("media_volume_up",),
        "volume_down": ("media_volume_down",),
        "mute": ("media_volume_mute",),
        "next": ("media_next",),
        "prev": ("media_previous",),
        "fullscreen": ("f",),
    },
    # Keyboard shortcuts understood by YouTube, Prime Video and most HTML5 players.
    # They go to the focused window, so the browser tab must be in front.
    "browser": {
        "play_pause": ("space",),
        "volume_up": ("up",),
        "volume_down": ("down",),
        "mute": ("m",),
        "next": ("media_next",),       # browsers route these to the page's Media Session
        "prev": ("media_previous",),
        "fullscreen": ("f",),
    },
}
PROFILE_LABELS = {"media": "media keys", "browser": "browser keys"}


class UnsupportedCommand(Exception):
    pass


class SystemVolume:
    """Absolute volume get/set. Subclasses are chosen per platform by detect()."""

    can_read = False

    def get(self):
        """Return (volume 0..1, muted) or None."""
        return None

    def set(self, percent: int) -> None:
        raise NotImplementedError

    @staticmethod
    def detect(backend: Backend):
        if sys.platform.startswith("linux"):
            if shutil.which("wpctl"):
                return WpctlVolume()
            if shutil.which("pactl"):
                return PactlVolume()
            return None
        if sys.platform == "win32":
            return KeyStepVolume(backend)
        return None


def _run(args) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=2, check=True).stdout


class WpctlVolume(SystemVolume):
    """PipeWire (default on Ubuntu 22.10+, Fedora 34+)."""

    can_read = True
    _SINK = "@DEFAULT_AUDIO_SINK@"

    def get(self):
        try:
            out = _run(["wpctl", "get-volume", self._SINK])
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"Volume:\s*([\d.]+)", out)
        return (min(1.0, float(m.group(1))), "MUTED" in out) if m else None

    def set(self, percent):
        _run(["wpctl", "set-volume", self._SINK, f"{percent / 100:.2f}"])


class PactlVolume(SystemVolume):
    """PulseAudio (or PipeWire's pulse shim)."""

    can_read = True
    _SINK = "@DEFAULT_SINK@"

    def get(self):
        try:
            vol = _run(["pactl", "get-sink-volume", self._SINK])
            mute = _run(["pactl", "get-sink-mute", self._SINK])
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"(\d+)%", vol)
        return (min(1.0, int(m.group(1)) / 100), "yes" in mute.lower()) if m else None

    def set(self, percent):
        _run(["pactl", "set-sink-volume", self._SINK, f"{percent}%"])


class KeyStepVolume(SystemVolume):
    """Windows without extra deps: each volume key press moves the master volume by 2%.

    Drive it to 0 then step up. Approximate, and shows the volume overlay.
    """

    def __init__(self, backend: Backend):
        self._backend = backend

    def set(self, percent):
        for _ in range(50):
            self._backend.tap("media_volume_down")
        for _ in range(round(percent / 2)):
            self._backend.tap("media_volume_up")


class Controller:
    """Executes validated commands (see protocol.parse_command) on a backend.

    Not thread-safe; the server calls it from a single worker thread.
    """

    def __init__(self, backend: Backend, profile: str = "media", arrow_seek_seconds: float = 10,
                 volume: SystemVolume | None = None):
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r}")
        self.backend = backend
        self.profile = profile
        self.arrow_seek_seconds = arrow_seek_seconds
        self.volume = volume

    @property
    def caps(self) -> list[str]:
        caps = ["play_pause", "volume_up", "volume_down", "mute", "seek", "next", "prev",
                "fullscreen", "mouse", "profile"]
        if self.volume is not None:
            caps.append("set_volume")
        return caps

    def set_profile(self, profile: str) -> None:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r}")
        self.profile = profile

    def handle(self, cmd: dict) -> None:
        name = cmd["cmd"]
        mapping = PROFILES[self.profile]
        if name in mapping:
            *mods, key = mapping[name]
            self.backend.tap(key, tuple(mods))
        elif name == "seek":
            # Neither profile has a "seek" media key; arrows work in YouTube, Prime Video,
            # VLC, mpv and most players. One press per arrow_seek_seconds.
            presses = max(1, round(abs(cmd["delta"]) / self.arrow_seek_seconds))
            key = "right" if cmd["delta"] > 0 else "left"
            for _ in range(min(presses, 30)):
                self.backend.tap(key)
        elif name == "set_volume":
            if self.volume is None:
                raise UnsupportedCommand(name)
            self.volume.set(cmd["value"])
        elif name == "mouse_move":
            self.backend.mouse_move(cmd["dx"], cmd["dy"])
        elif name == "mouse_click":
            self.backend.mouse_click(cmd["button"])
        elif name == "scroll":
            self.backend.scroll(cmd["dy"])
        else:
            # play / pause / seek_to need knowledge of player state that keys can't provide.
            raise UnsupportedCommand(name)

    def read_volume(self):
        if self.volume is not None and self.volume.can_read:
            return self.volume.get()
        return None
