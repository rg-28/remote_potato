"""Input-injection backends.

Every backend exposes the same small interface using *logical* key names
(see KEYS below), so profiles never deal with platform specifics:

    tap(key, modifiers=())     press + release a key, optionally with modifiers held
    mouse_move(dx, dy)         relative pointer motion
    mouse_click(button)        "left" | "right" | "middle"
    scroll(dy)                 wheel clicks, positive = down
    close()

Backends:
    pynput   Windows (SendInput) and Linux/X11 (XTest). Default.
    uinput   Linux kernel virtual device via python-evdev. Works on Wayland and X11,
             needs write access to /dev/uinput.
    ydotool  Linux, shells out to `ydotool` (v1.x, needs ydotoold running). Works on Wayland.
    dryrun   Logs actions only; for testing and troubleshooting.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time

log = logging.getLogger(__name__)

KEYS = (
    "media_play_pause", "media_volume_up", "media_volume_down", "media_volume_mute",
    "media_next", "media_previous",
    "space", "up", "down", "left", "right", "shift",
    "f", "m", "n", "p", "j", "k", "l",
)

# Linux input-event-codes.h values, shared by the uinput and ydotool backends.
LINUX_KEYCODES = {
    "media_play_pause": 164,   # KEY_PLAYPAUSE
    "media_volume_up": 115,    # KEY_VOLUMEUP
    "media_volume_down": 114,  # KEY_VOLUMEDOWN
    "media_volume_mute": 113,  # KEY_MUTE
    "media_next": 163,         # KEY_NEXTSONG
    "media_previous": 165,     # KEY_PREVIOUSSONG
    "space": 57, "up": 103, "down": 108, "left": 105, "right": 106,
    "shift": 42,               # KEY_LEFTSHIFT
    "f": 33, "m": 50, "n": 49, "p": 25, "j": 36, "k": 37, "l": 38,
}
LINUX_BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}  # BTN_LEFT/RIGHT/MIDDLE
EV_SYN, EV_KEY, EV_REL = 0x00, 0x01, 0x02
REL_X, REL_Y, REL_WHEEL = 0x00, 0x01, 0x08


class BackendUnavailable(RuntimeError):
    pass


class Backend:
    name = "base"

    def tap(self, key: str, modifiers: tuple[str, ...] = ()) -> None:
        raise NotImplementedError

    def mouse_move(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def mouse_click(self, button: str = "left") -> None:
        raise NotImplementedError

    def scroll(self, dy: int) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class DryRunBackend(Backend):
    """Records actions instead of injecting them. Used by tests and --backend dryrun."""

    name = "dryrun"

    def __init__(self):
        self.actions: list[tuple] = []

    def tap(self, key, modifiers=()):
        if key not in KEYS:
            raise KeyError(key)
        self.actions.append(("tap", key, tuple(modifiers)))
        log.info("dryrun: tap %s%s", "+".join(modifiers) + "+" if modifiers else "", key)

    def mouse_move(self, dx, dy):
        self.actions.append(("move", dx, dy))
        log.debug("dryrun: move %d,%d", dx, dy)

    def mouse_click(self, button="left"):
        self.actions.append(("click", button))
        log.info("dryrun: click %s", button)

    def scroll(self, dy):
        self.actions.append(("scroll", dy))
        log.info("dryrun: scroll %d", dy)


class PynputBackend(Backend):
    name = "pynput"

    def __init__(self):
        try:
            from pynput import keyboard, mouse
        except Exception as exc:  # pynput raises ImportError subclasses with platform details
            raise BackendUnavailable(
                f"pynput could not start ({exc}). On Linux this needs an X11 session "
                f"(DISPLAY set); on Wayland use --backend uinput or ydotool."
            ) from exc
        self._kb = keyboard.Controller()
        self._mouse = mouse.Controller()
        K = keyboard.Key
        self._keys = {
            "media_play_pause": K.media_play_pause,
            "media_volume_up": K.media_volume_up,
            "media_volume_down": K.media_volume_down,
            "media_volume_mute": K.media_volume_mute,
            "media_next": K.media_next,
            "media_previous": K.media_previous,
            "space": K.space, "up": K.up, "down": K.down, "left": K.left, "right": K.right,
            "shift": K.shift,
        }
        for ch in "fmnpjkl":
            # Plain chars would go through XSendEvent on X11 (synthetic; ignored by many apps,
            # browsers included) and KEYEVENTF_UNICODE on Windows (no real key code, so site
            # shortcuts may not fire). A vk makes pynput use XTest / real virtual-key events.
            if sys.platform.startswith("linux"):
                self._keys[ch] = keyboard.KeyCode.from_vk(ord(ch))  # X keysym of a-z == ASCII
            elif sys.platform == "win32":
                self._keys[ch] = keyboard.KeyCode.from_vk(ord(ch.upper()))  # VK_A..VK_Z
            else:
                self._keys[ch] = ch
        self._buttons = {"left": mouse.Button.left, "right": mouse.Button.right,
                         "middle": mouse.Button.middle}

    def tap(self, key, modifiers=()):
        mods = [self._keys[m] for m in modifiers]
        k = self._keys[key]
        for m in mods:
            self._kb.press(m)
        try:
            self._kb.press(k)
            self._kb.release(k)
        finally:
            for m in reversed(mods):
                self._kb.release(m)

    def mouse_move(self, dx, dy):
        self._mouse.move(dx, dy)

    def mouse_click(self, button="left"):
        self._mouse.click(self._buttons[button])

    def scroll(self, dy):
        # pynput: positive dy scrolls up; our protocol uses positive = down (like a touchpad).
        self._mouse.scroll(0, -dy)


class UinputBackend(Backend):
    name = "uinput"

    def __init__(self, evdev_module=None):
        if evdev_module is None:
            try:
                import evdev as evdev_module
            except ImportError as exc:
                raise BackendUnavailable("python-evdev is not installed (pip install evdev)") from exc
        caps = {
            EV_KEY: sorted(set(LINUX_KEYCODES.values()) | set(LINUX_BUTTONS.values())),
            EV_REL: [REL_X, REL_Y, REL_WHEEL],
        }
        try:
            self._dev = evdev_module.UInput(caps, name="remote-potato")
        except (OSError, PermissionError) as exc:
            raise BackendUnavailable(
                f"cannot open /dev/uinput ({exc}). See README > Linux > Wayland for the udev rule."
            ) from exc
        # Give the compositor / X server a moment to pick up the new device.
        time.sleep(0.3)

    def _key(self, code, value):
        self._dev.write(EV_KEY, code, value)
        self._dev.syn()

    def tap(self, key, modifiers=()):
        mods = [LINUX_KEYCODES[m] for m in modifiers]
        code = LINUX_KEYCODES[key]
        for m in mods:
            self._key(m, 1)
        self._key(code, 1)
        self._key(code, 0)
        for m in reversed(mods):
            self._key(m, 0)

    def mouse_move(self, dx, dy):
        if dx:
            self._dev.write(EV_REL, REL_X, dx)
        if dy:
            self._dev.write(EV_REL, REL_Y, dy)
        self._dev.syn()

    def mouse_click(self, button="left"):
        code = LINUX_BUTTONS[button]
        self._key(code, 1)
        self._key(code, 0)

    def scroll(self, dy):
        # REL_WHEEL: positive = up, so invert.
        self._dev.write(EV_REL, REL_WHEEL, -dy)
        self._dev.syn()

    def close(self):
        self._dev.close()


class YdotoolBackend(Backend):
    """Shells out to ydotool >= 1.0 (key codes syntax). Requires ydotoold to be running."""

    name = "ydotool"
    _CLICK = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}

    def __init__(self, run=None, binary=None):
        self._bin = binary or shutil.which("ydotool")
        if not self._bin:
            raise BackendUnavailable("ydotool not found in PATH")
        self._run = run or self._default_run

    @staticmethod
    def _default_run(args):
        proc = subprocess.run(args, capture_output=True, text=True, timeout=3)
        if proc.returncode != 0:
            log.warning("ydotool failed (%s): %s", proc.returncode, proc.stderr.strip()[:200])

    def tap(self, key, modifiers=()):
        mods = [LINUX_KEYCODES[m] for m in modifiers]
        code = LINUX_KEYCODES[key]
        seq = [f"{m}:1" for m in mods] + [f"{code}:1", f"{code}:0"] + [f"{m}:0" for m in reversed(mods)]
        self._run([self._bin, "key", *seq])

    def mouse_move(self, dx, dy):
        self._run([self._bin, "mousemove", "-x", str(dx), "-y", str(dy)])

    def mouse_click(self, button="left"):
        self._run([self._bin, "click", self._CLICK[button]])

    def scroll(self, dy):
        self._run([self._bin, "mousemove", "--wheel", "-x", "0", "-y", str(-dy)])


def is_wayland() -> bool:
    return sys.platform.startswith("linux") and (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))
    )


def create_backend(name: str = "auto") -> Backend:
    """Instantiate a backend by name; "auto" picks the best one for this session."""
    factories = {
        "pynput": PynputBackend,
        "uinput": UinputBackend,
        "ydotool": YdotoolBackend,
        "dryrun": DryRunBackend,
    }
    if name != "auto":
        if name not in factories:
            raise BackendUnavailable(f"unknown backend {name!r}")
        return factories[name]()

    if is_wayland():
        errors = []
        for candidate in ("uinput", "ydotool"):
            try:
                return factories[candidate]()
            except BackendUnavailable as exc:
                errors.append(f"{candidate}: {exc}")
        log.warning(
            "Wayland session detected but no Wayland-capable backend is usable:\n  %s\n"
            "Falling back to pynput, which only reaches XWayland windows and may not "
            "deliver media keys. See README > Wayland.", "\n  ".join(errors))
    return PynputBackend()
