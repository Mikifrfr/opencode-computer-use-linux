"""Virtual keyboard/mouse via Linux /dev/uinput.

Works on Wayland (COSMIC) and X11 when /dev/uinput is writable by the user
(common on desktop distros via uaccess ACLs). Absolute pointer coordinates
are mapped relative to the compositor's active output, matching how
COSMIC/Wayland maps absolute pointer devices.
"""

from __future__ import annotations

import atexit
import fcntl
import os
import struct
import threading
import time
from typing import Any, Callable

from ..util import CuaError, log

UINPUT_PATH = "/dev/uinput"


def _iow(t: int, nr: int, size: int) -> int:
    return (1 << 30) | (size << 16) | (t << 8) | nr


def _io(t: int, nr: int) -> int:
    return (t << 8) | nr


_UI = ord("U")
UI_DEV_SETUP = _iow(_UI, 3, 92)
UI_DEV_CREATE = _io(_UI, 1)
UI_DEV_DESTROY = _io(_UI, 2)
UI_SET_EVBIT = _iow(_UI, 100, 4)
UI_SET_KEYBIT = _iow(_UI, 101, 4)
UI_SET_RELBIT = _iow(_UI, 102, 4)
UI_SET_ABSBIT = _iow(_UI, 103, 4)
UI_SET_PROPBIT = _iow(_UI, 110, 4)
UI_ABS_SETUP = _iow(_UI, 4, 28)

EV_SYN = 0
EV_KEY = 1
EV_REL = 2
EV_ABS = 3
SYN_REPORT = 0
ABS_X = 0
ABS_Y = 1
REL_X = 0
REL_Y = 1
REL_HWHEEL = 6
REL_WHEEL = 8
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112

# Linux evdev key codes for named keys.
EVDEV_KEYS: dict[str, int] = {
    "esc": 1, "escape": 1,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "minus": 12, "-": 12,
    "equal": 13, "=": 13,
    "backspace": 14, "back": 14, "bksp": 14,
    "tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "leftbracket": 26, "[": 26,
    "rightbracket": 27, "]": 27,
    "enter": 28, "return": 28,
    "ctrl": 29, "control": 29,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "semicolon": 39, ";": 39,
    "apostrophe": 40, "'": 40,
    "grave": 41, "`": 41, "backtick": 41,
    "shift": 42,
    "backslash": 43, "\\": 43,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "comma": 51, ",": 51,
    "period": 52, ".": 52, "dot": 52,
    "slash": 53, "/": 53,
    "rightshift": 54,
    "kpasterisk": 55,
    "alt": 56, "menu": 56,
    "space": 57, "spacebar": 57,
    "capslock": 58, "caps": 58,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68,
    "numlock": 69,
    "scrolllock": 70,
    "kp7": 71, "kp8": 72, "kp9": 73,
    "kpminus": 74,
    "kp4": 75, "kp5": 76, "kp6": 77,
    "kpplus": 78,
    "kp1": 79, "kp2": 80, "kp3": 81,
    "kp0": 82, "kpdecimal": 83,
    "zenkakuhankaku": 85,
    "102nd": 86,
    "f11": 87, "f12": 88,
    "kpenter": 96,
    "rightctrl": 97,
    "kpdivide": 98, "divide": 98,
    "sysrq": 99, "printscreen": 99, "prtsc": 99, "prtscr": 99,
    "rightalt": 100,
    "home": 102,
    "up": 103, "uparrow": 103, "arrowup": 103,
    "pageup": 104, "pgup": 104,
    "left": 105, "leftarrow": 105, "arrowleft": 105,
    "right": 106, "rightarrow": 106, "arrowright": 106,
    "end": 107,
    "down": 108, "downarrow": 108, "arrowdown": 108,
    "pagedown": 109, "pgdn": 109,
    "insert": 110, "ins": 110,
    "delete": 111, "del": 111,
    "mute": 113, "volumedown": 114, "volumeup": 115, "power": 116,
    "kpequal": 117,
    "pause": 119, "break": 119,
    "kpplusminus": 118,
    "kpcomma": 121,
    "leftmeta": 125, "win": 125, "lwin": 125, "windows": 125, "super": 125, "meta": 125,
    "rightmeta": 126, "rwin": 126,
    "compose": 127,
    "stop": 128, "again": 129, "props": 130, "undo": 131, "front": 132, "copy": 133,
    "open": 134, "paste": 135, "find": 136, "cut": 137,
    "volumeup2": 115,
    "num0": 82, "num1": 79, "num2": 80, "num3": 81, "num4": 75, "num5": 76,
    "num6": 77, "num7": 71, "num8": 72, "num9": 73,
    "numpad0": 82, "numpad1": 79, "numpad2": 80, "numpad3": 81, "numpad4": 75,
    "numpad5": 76, "numpad6": 77, "numpad7": 71, "numpad8": 72, "numpad9": 73,
    "add": 78, "subtract": 74, "multiply": 55,
    "decimal": 83,
    "apps": 127, "contextmenu": 127,
    "f13": 183, "f14": 184, "f15": 185, "f16": 186, "f17": 187, "f18": 188,
    "f19": 189, "f20": 190, "f21": 191, "f22": 192, "f23": 193, "f24": 194,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    EVDEV_KEYS[_c.upper()] = EVDEV_KEYS[_c]

MODIFIER_EVDEV = {
    "ctrl": 29, "control": 29,
    "shift": 42,
    "alt": 56,
    "altgr": 100,
    "win": 125, "super": 125, "meta": 125, "windows": 125, "lwin": 125,
    "rwin": 126,
}


def _event(ev_type: int, code: int, value: int) -> bytes:
    # struct input_event on 64-bit: struct timeval (2 x long) + __u16 type + __u16 code + __s32 value
    return struct.pack("@qqHHi", 0, 0, ev_type, code, int(value))


class UinputManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._kbd_fd: int | None = None
        self._mouse_fd: int | None = None
        self._rel_fd: int | None = None
        self._checked = False
        self._ok = False
        self._active_output_rect: list[int] | None = None
        self._char_map_cache: dict[str, tuple[int, bool]] | None = None
        self._char_map_time = 0.0
        self.output_rect: list[int] = [0, 0, 1920, 1080]
        self.last_pointer: list[int] | None = None
        atexit.register(self.close)

    def available(self) -> bool:
        if self._checked and self._ok:
            return True
        if self._checked and not self._ok:
            # Retry occasionally in case permissions change
            return False
        self._checked = True
        try:
            fd = os.open(UINPUT_PATH, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            self._ok = True
        except Exception:
            self._ok = False
        return self._ok

    def _setup_device(self, name: str, keyboard: bool, relative: bool = False) -> int | None:
        try:
            fd = os.open(UINPUT_PATH, os.O_WRONLY | os.O_NONBLOCK)
        except Exception as exc:
            log(f"uinput open failed: {exc}")
            return None
        try:
            fcntl.ioctl(
                fd,
                UI_DEV_SETUP,
                struct.pack("@HHHH80sI", 0x03, 0x1234, 0x5678, 1, name.encode("utf-8")[:79].ljust(80, b"\0"), 0),
            )
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_SYN)
            if keyboard:
                for k in range(1, 256):
                    try:
                        fcntl.ioctl(fd, UI_SET_KEYBIT, k)
                    except Exception:
                        break
            elif relative:
                fcntl.ioctl(fd, UI_SET_EVBIT, EV_REL)
                for b in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):
                    fcntl.ioctl(fd, UI_SET_KEYBIT, b)
                for r in (REL_X, REL_Y, REL_HWHEEL, REL_WHEEL):
                    fcntl.ioctl(fd, UI_SET_RELBIT, r)
                try:
                    fcntl.ioctl(fd, UI_SET_PROPBIT, 1)  # INPUT_PROP_POINTER
                except Exception:
                    pass
            else:
                fcntl.ioctl(fd, UI_SET_EVBIT, EV_ABS)
                fcntl.ioctl(fd, UI_SET_EVBIT, EV_REL)
                for b in (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE):
                    fcntl.ioctl(fd, UI_SET_KEYBIT, b)
                for a in (ABS_X, ABS_Y):
                    fcntl.ioctl(fd, UI_SET_ABSBIT, a)
                    fcntl.ioctl(
                        fd,
                        UI_ABS_SETUP,
                        struct.pack("@Hxxiiiiii", a, 0, 0, 65535, 0, 0, 0),
                    )
                for r in (REL_X, REL_Y, REL_HWHEEL, REL_WHEEL, 11, 12):
                    try:
                        fcntl.ioctl(fd, UI_SET_RELBIT, r)
                    except Exception:
                        pass
                try:
                    fcntl.ioctl(fd, UI_SET_PROPBIT, 1)  # INPUT_PROP_POINTER
                except Exception:
                    pass
            fcntl.ioctl(fd, UI_DEV_CREATE)
            return fd
        except Exception as exc:
            log(f"uinput setup failed ({name}): {exc}")
            try:
                os.close(fd)
            except Exception:
                pass
            return None

    def _ensure_devices(self) -> bool:
        with self._lock:
            if self._kbd_fd is not None and self._mouse_fd is not None and self._rel_fd is not None:
                return True
            if not self.available():
                return False
            if self._kbd_fd is None:
                self._kbd_fd = self._setup_device("opencode-computer-use keyboard", True)
            if self._mouse_fd is None:
                self._mouse_fd = self._setup_device("opencode-computer-use pointer", False)
            if self._rel_fd is None:
                self._rel_fd = self._setup_device("opencode-computer-use relative pointer", False, relative=True)
            if self._kbd_fd is None or self._mouse_fd is None or self._rel_fd is None:
                return False
            time.sleep(0.35)
            return True

    def warm_up(self) -> None:
        """Create virtual devices ahead of the first input call (called in background)."""
        try:
            if self.available():
                self._ensure_devices()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            for attr in ("_kbd_fd", "_mouse_fd", "_rel_fd"):
                fd = getattr(self, attr)
                if fd is not None:
                    try:
                        fcntl.ioctl(fd, UI_DEV_DESTROY)
                    except Exception:
                        pass
                    try:
                        os.close(fd)
                    except Exception:
                        pass
                    setattr(self, attr, None)

    # ---------------------------------------------------------------- keyboard
    def _write(self, fd: int, data: bytes) -> None:
        try:
            os.write(fd, data)
        except BlockingIOError:
            time.sleep(0.002)
            try:
                os.write(fd, data)
            except Exception:
                pass
        except Exception:
            pass

    def _sync_events(self, *events: tuple[int, int, int]) -> bytes:
        out = b"".join(_event(*e) for e in events)
        return out + _event(EV_SYN, SYN_REPORT, 0)

    def key_event(self, evdev_code: int, press: bool) -> None:
        if not self._ensure_devices():
            raise CuaError("INPUT_FAILED", "Virtual keyboard input is unavailable (/dev/uinput is not writable).")
        self._write(self._kbd_fd, self._sync_events((EV_KEY, evdev_code, 1 if press else 0)))

    def tap_key(self, evdev_code: int, shift: bool = False, ctrl: bool = False, alt: bool = False, meta: bool = False) -> None:
        if not self._ensure_devices():
            raise CuaError("INPUT_FAILED", "Virtual keyboard input is unavailable (/dev/uinput is not writable).")
        evs: list[tuple[int, int, int]] = []
        mods = []
        if ctrl:
            mods.append(29)
        if shift:
            mods.append(42)
        if alt:
            mods.append(56)
        if meta:
            mods.append(125)
        for m in mods:
            evs.append((EV_KEY, m, 1))
        evs.append((EV_KEY, evdev_code, 1))
        evs.append((EV_KEY, evdev_code, 0))
        for m in reversed(mods):
            evs.append((EV_KEY, m, 0))
        self._write(self._kbd_fd, self._sync_events(*evs))

    def press_chord(self, chord: str) -> None:
        chord = chord.strip()
        if not chord:
            raise CuaError("BAD_KEY", "Empty key chord.")
        tokens = chord.split("+")
        if len(tokens) >= 2 and tokens[-1] == "" and tokens[-2] == "":
            tokens = tokens[:-2] + ["+"]
        elif chord == "+":
            tokens = ["+"]
        tokens = [t.strip() for t in tokens if t.strip() != "" or (t == "+")]
        tokens = [t for t in tokens if t != ""]
        if not tokens:
            raise CuaError("BAD_KEY", "Empty key chord.")
        *mods, key = tokens
        mod_codes: list[int] = []
        for m in mods:
            ml = m.lower()
            if ml not in MODIFIER_EVDEV:
                raise CuaError("BAD_KEY", f"'{m}' is not a modifier in chord '{chord}'.")
            mod_codes.append(MODIFIER_EVDEV[ml])
        key_code, needs_shift = self.resolve_key(key)
        evs: list[tuple[int, int, int]] = []
        for m in mod_codes:
            evs.append((EV_KEY, m, 1))
        if needs_shift:
            evs.append((EV_KEY, 42, 1))
        evs.append((EV_KEY, key_code, 1))
        evs.append((EV_KEY, key_code, 0))
        if needs_shift:
            evs.append((EV_KEY, 42, 0))
        for m in reversed(mod_codes):
            evs.append((EV_KEY, m, 0))
        self._write(self._kbd_fd, self._sync_events(*evs))

    def press_key_expression(self, expr: str) -> None:
        expr = (expr or "").strip()
        if not expr:
            raise CuaError("BAD_KEY", "Empty key expression.")
        if " " in expr and "+" not in expr:
            parts = expr.split()
            for i, p in enumerate(parts):
                self.press_chord(p)
                if i != len(parts) - 1:
                    time.sleep(0.03)
        else:
            self.press_chord(expr)

    def _build_char_map(self) -> dict[str, tuple[int, bool]]:
        try:
            from .x11 import x11

            x11.refresh_keymap()
            mapping = x11._keymap
            min_k = x11._min_keycode
        except Exception:
            mapping = None
            min_k = 8
        cmap: dict[str, tuple[int, bool]] = {}
        if mapping:
            for idx, syms in enumerate(mapping):
                kc = min_k + idx
                ev = kc - 8
                if ev < 1 or ev > 247:
                    continue
                for level in (0, 1):
                    if level >= len(syms):
                        continue
                    ks = syms[level]
                    ch = self._keysym_to_char(ks)
                    if ch and ch not in cmap:
                        cmap[ch] = (ev, level == 1)
        # Always allow basic fallback US-layout mapping for letters/digits.
        us = {
            "a": 30, "b": 48, "c": 46, "d": 32, "e": 18, "f": 33, "g": 34, "h": 35,
            "i": 23, "j": 36, "k": 37, "l": 38, "m": 50, "n": 49, "o": 24, "p": 25,
            "q": 16, "r": 19, "s": 31, "t": 20, "u": 22, "v": 47, "w": 17, "x": 45,
            "y": 21, "z": 44,
            "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
            " ": 57, "-": 12, "=": 13, "[": 26, "]": 27, ";": 39, "'": 40, "`": 41,
            "\\": 43, ",": 51, ".": 52, "/": 53,
        }
        for ch, ev in us.items():
            if ch not in cmap:
                cmap[ch] = (ev, False)
        shift_syms = {
            "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7",
            "*": "8", "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]",
            ":": ";", '"': "'", "~": "`", "|": "\\", "<": ",", ">": ".", "?": "/",
        }
        for ch, base in shift_syms.items():
            if ch not in cmap and base in cmap:
                ev, sh = cmap[base]
                if not sh:
                    cmap[ch] = (ev, True)
        for ch in "abcdefghijklmnopqrstuvwxyz":
            if ch.upper() not in cmap and ch in cmap:
                ev, sh = cmap[ch]
                if not sh:
                    cmap[ch.upper()] = (ev, True)
        return cmap

    def _char_map(self) -> dict[str, tuple[int, bool]]:
        now = time.monotonic()
        if self._char_map_cache is None or now - self._char_map_time > 10.0:
            self._char_map_cache = self._build_char_map()
            self._char_map_time = now
        return self._char_map_cache

    @staticmethod
    def _keysym_to_char(ks: int) -> str | None:
        if ks == 0:
            return None
        if 0x20 <= ks <= 0x7E or 0xA0 <= ks <= 0xFF:
            return chr(ks)
        if 0x0100 <= ks <= 0x017F:
            return chr(ks)
        if 0x01000000 <= ks <= 0x0110FFFF:
            cp = ks & 0xFFFFFF
            if cp >= 0x20:
                return chr(cp)
        return None

    def can_type(self, text: str) -> bool:
        cmap = self._char_map()
        for ch in text:
            if ch in ("\r", "\n", "\t"):
                continue
            if ch not in cmap:
                return False
        return True

    def type_text(self, text: str, delay_ms: int = 20, should_abort: Callable[[], bool] | None = None) -> None:
        if not text:
            return
        if not self._ensure_devices():
            raise CuaError("INPUT_FAILED", "Virtual keyboard input is unavailable (/dev/uinput is not writable).")
        cmap = self._char_map()
        for ch in text:
            if should_abort and should_abort():
                raise CuaError("HALTED", "Emergency stop interrupted typing.")
            if ch == "\r":
                continue
            if ch == "\n":
                self._write(self._kbd_fd, self._sync_events((EV_KEY, 28, 1), (EV_KEY, 28, 0)))
                time.sleep(delay_ms / 1000.0)
                continue
            if ch == "\t":
                self._write(self._kbd_fd, self._sync_events((EV_KEY, 15, 1), (EV_KEY, 15, 0)))
                time.sleep(delay_ms / 1000.0)
                continue
            entry = cmap.get(ch)
            if entry is None:
                # Last-resort: try evdev map for named characters.
                raise CuaError("INPUT_FAILED", f"Cannot type character {ch!r} with the current keyboard layout.")
            ev, shift = entry
            if shift:
                self._write(
                    self._kbd_fd,
                    self._sync_events(
                        (EV_KEY, 42, 1), (EV_KEY, ev, 1), (EV_KEY, ev, 0), (EV_KEY, 42, 0)
                    ),
                )
            else:
                self._write(self._kbd_fd, self._sync_events((EV_KEY, ev, 1), (EV_KEY, ev, 0)))
            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

    def _resolve_key_evdev(self, name: str) -> tuple[int, bool]:
        n = name.strip()
        if not n:
            raise CuaError("BAD_KEY", "Empty key name.")
        lower = n.lower()
        if lower in EVDEV_KEYS:
            return EVDEV_KEYS[lower], False
        if len(n) == 1:
            cmap = self._char_map()
            if n in cmap:
                return cmap[n]
        if lower.startswith("0x"):
            try:
                kc = int(lower, 16)
            except ValueError:
                raise CuaError("BAD_KEY", f"Unknown key name: '{n}'.")
            if 1 <= kc - 8 <= 247:
                return kc - 8, False
            if 1 <= kc <= 247:
                return kc, False
            raise CuaError("BAD_KEY", f"Unknown key name: '{n}'.")
        raise CuaError("BAD_KEY", f"Unknown key name: '{n}'. Valid examples: ctrl, shift, alt, enter, tab, esc, f1-f12, letters, digits.")

    def resolve_key(self, name: str) -> tuple[int, bool]:
        """Resolve a key name/char to (evdev_code, needs_shift)."""
        n = name.strip()
        if not n:
            raise CuaError("BAD_KEY", "Empty key name.")
        lower = n.lower()
        if lower in EVDEV_KEYS and len(n) > 1:
            return EVDEV_KEYS[lower], False
        if len(n) == 1:
            cmap = self._char_map()
            if n in cmap:
                return cmap[n]
            if lower in EVDEV_KEYS:
                return EVDEV_KEYS[lower], False
        return self._resolve_key_evdev(n)

    def release_all(self) -> None:
        if self._kbd_fd is not None:
            evs = []
            for k in (42, 54, 29, 97, 56, 100, 125, 126):
                evs.append((EV_KEY, k, 0))
            try:
                self._write(self._kbd_fd, self._sync_events(*evs))
            except Exception:
                pass
        if self._mouse_fd is not None:
            try:
                self._write(
                    self._mouse_fd,
                    self._sync_events((EV_KEY, BTN_LEFT, 0), (EV_KEY, BTN_RIGHT, 0), (EV_KEY, BTN_MIDDLE, 0)),
                )
            except Exception:
                pass

    # ------------------------------------------------------------------- mouse
    def _abs_coords(self, x: int, y: int) -> tuple[int, int]:
        ox, oy, ow, oh = self.output_rect
        if ow <= 0:
            ow = 1
        if oh <= 0:
            oh = 1
        lx = (x - ox) / ow
        ly = (y - oy) / oh
        lx = 0.0 if lx < 0 else 1.0 if lx > 1 else lx
        ly = 0.0 if ly < 0 else 1.0 if ly > 1 else ly
        return int(lx * 65535), int(ly * 65535)

    def _relative_step(self, dx: int, dy: int, steps: int, sleep_ms: float = 2.0) -> None:
        if not self._ensure_devices():
            return
        evs = []
        if dx:
            evs.append((EV_REL, REL_X, int(dx)))
        if dy:
            evs.append((EV_REL, REL_Y, int(dy)))
        if not evs:
            return
        frame = self._sync_events(*evs)
        for _ in range(steps):
            try:
                os.write(self._rel_fd, frame)
            except Exception:
                break
            if sleep_ms > 0:
                time.sleep(sleep_ms / 1000.0)

    @staticmethod
    def _rect_contains(rect: list[int], x: int, y: int) -> bool:
        return rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]

    def switch_output(
        self,
        target_rect: list[int],
        monitor_rects: list[list[int]],
        force: bool = False,
        cursor_provider=None,
    ) -> bool:
        """Make the compositor's active output the one containing target_rect.

        COSMIC maps absolute pointer devices relative to the seat's active
        output. Relative motion switches the active output when the pointer
        crosses into another output. With a cursor provider (from the cua-wl
        cursor session) we step the cursor until it is inside the target
        output and verify the absolute mapping afterwards.
        """
        if not monitor_rects:
            return False
        target = [int(v) for v in target_rect]
        if not force and self._active_output_rect == target:
            return True
        rects: list[list[int]] = []
        for r in monitor_rects:
            rr = [int(r[0]), int(r[1]), int(r[2]), int(r[3])]
            if rr not in rects:
                rects.append(rr)
        if not rects:
            return False
        if target not in rects:
            cx = target[0] + target[2] // 2
            cy = target[1] + target[3] // 2
            for r in rects:
                if r[0] <= cx < r[0] + r[2] and r[1] <= cy < r[1] + r[3]:
                    target = r
                    break
        if not self._ensure_devices():
            return False
        rects.sort(key=lambda r: (r[0], r[1]))
        if cursor_provider is not None:
            cur = None
            try:
                cur = cursor_provider()
            except Exception:
                cur = None
            if cur is None:
                cursor_provider = None
        if cursor_provider is not None:
            tx = target[0] + target[2] // 2
            ty = target[1] + target[3] // 2
            for _ in range(40):
                cur = cursor_provider()
                if cur is not None and self._rect_contains(target, int(cur[0]), int(cur[1])):
                    break
                cx = int(cur[0]) if cur is not None else target[0] - 400
                cy = int(cur[1]) if cur is not None else ty
                # Aim for a point inside the target output (clamp y into it).
                aim_y = min(max(cy, target[1] + 20), target[1] + target[3] - 20)
                dx = tx - cx
                dy = aim_y - cy
                sx = 0 if dx == 0 else (300 if dx > 0 else -300)
                if abs(dx) < abs(sx):
                    sx = dx
                sy = 0 if dy == 0 else (300 if dy > 0 else -300)
                if abs(dy) < abs(sy):
                    sy = dy
                if sx == 0 and sy == 0:
                    break
                before = (cx, cy)
                self._relative_step(int(sx), int(sy), 1, sleep_ms=0)
                # Wait for the compositor cursor session to report the move.
                for _w in range(12):
                    time.sleep(0.008)
                    cur2 = cursor_provider()
                    if cur2 is not None and (int(cur2[0]), int(cur2[1])) != before:
                        break
            self._active_output_rect = target
            self.output_rect = list(target)
            return True
        # Fallback without cursor feedback: sweep left then right.
        leftmost = rects[0]
        self._relative_step(-120, 0, 70, sleep_ms=1.2)
        if target != leftmost:
            raw = (target[0] - leftmost[0]) + max(200, target[2] // 2)
            steps = max(1, int(raw / 100) + 6)
            self._relative_step(100, 0, steps, sleep_ms=1.2)
        self._active_output_rect = target
        self.output_rect = list(target)
        return True

    def move_to(self, x: int, y: int) -> None:
        if not self._ensure_devices():
            raise CuaError("INPUT_FAILED", "Virtual pointer input is unavailable (/dev/uinput is not writable).")
        ax, ay = self._abs_coords(x, y)
        self._write(
            self._mouse_fd,
            self._sync_events((EV_ABS, ABS_X, ax), (EV_ABS, ABS_Y, ay)),
        )
        self.last_pointer = [int(x), int(y)]

    def button(self, button: str, press: bool) -> None:
        if not self._ensure_devices():
            raise CuaError("INPUT_FAILED", "Virtual pointer input is unavailable (/dev/uinput is not writable).")
        code = BTN_RIGHT if button == "right" else BTN_MIDDLE if button == "middle" else BTN_LEFT
        self._write(self._mouse_fd, self._sync_events((EV_KEY, code, 1 if press else 0)))

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self.move_to(x, y)
        time.sleep(0.025)
        for i in range(max(1, count)):
            b = "right" if button == "right" else "middle" if button == "middle" else "left"
            self.button(b, True)
            time.sleep(0.02)
            self.button(b, False)
            if i != count - 1:
                time.sleep(0.07)

    def scroll_at(self, x: int, y: int, vertical_notches: int, horizontal_notches: int = 0) -> None:
        self.move_to(x, y)
        time.sleep(0.015)
        # Positive Linux REL_WHEEL = away from user = scroll up (same sign convention)
        rem = int(vertical_notches)
        while rem != 0:
            step = (1 if rem > 0 else -1) * min(abs(rem), 3)
            self._write(self._mouse_fd, self._sync_events((EV_REL, REL_WHEEL, step)))
            rem -= step
            time.sleep(0.025)
        rem = int(horizontal_notches)
        while rem != 0:
            step = (1 if rem > 0 else -1) * min(abs(rem), 3)
            self._write(self._mouse_fd, self._sync_events((EV_REL, REL_HWHEEL, step)))
            rem -= step
            time.sleep(0.025)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left", duration_ms: int = 300) -> None:
        self.move_to(x1, y1)
        time.sleep(0.03)
        self.button(button, True)
        try:
            steps = min(60, max(4, int(duration_ms / 15)))
            for i in range(1, steps + 1):
                t = i / steps
                e = 2 * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 2) / 2
                x = int(round(x1 + (x2 - x1) * e))
                y = int(round(y1 + (y2 - y1) * e))
                self.move_to(x, y)
                time.sleep(max(0.008, duration_ms / steps / 1000.0))
        finally:
            self.button(button, False)


uinput = UinputManager()
