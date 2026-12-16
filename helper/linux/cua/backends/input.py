"""Unified input injection: uinput on Wayland, XTest on native X11.

Falls back to uinput whenever XTest is unavailable or the session is Wayland
(COSMIC XWayland does not honor XTest pointer/keyboard injection reliably).
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from .. import clipboard
from ..util import CuaError, log
from .uinput import UinputManager, uinput, EVDEV_KEYS, MODIFIER_EVDEV
from .x11 import x11


class InputManager:
    def __init__(self) -> None:
        self._should_abort: Callable[[], bool] | None = None
        self._lock = threading.RLock()
        self.target_backend = "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"
        self._use_uinput_pref = bool(os.environ.get("WAYLAND_DISPLAY"))
        self._wtype = shutil.which("wtype")
        self._desired_output_rect: list[int] | None = None
        self._monitors_provider = None
        self._cursor_provider = None
        self.pointer_move_ms = 200

    # ------------------------------------------------------------- properties
    @property
    def should_abort(self):
        return self._should_abort

    @should_abort.setter
    def should_abort(self, fn):
        self._should_abort = fn

    @property
    def hooks_installed(self) -> bool:
        # No portable unprivileged physical-input monitor is available; the
        # takeover guard fails open like the Windows helper when hooks fail.
        return False

    @property
    def ms_since_physical(self) -> float:
        return float("inf")

    def install_physical_monitor(self) -> None:
        return

    def uninstall_physical_monitor(self) -> None:
        return

    def set_monitors_provider(self, fn) -> None:
        self._monitors_provider = fn

    def set_cursor_provider(self, fn) -> None:
        self._cursor_provider = fn

    def set_active_output_rect(self, rect: list[int]) -> None:
        if rect and len(rect) == 4 and rect[2] > 0 and rect[3] > 0:
            self._desired_output_rect = list(rect)
            uinput.output_rect = list(rect)

    def _monitor_rects(self) -> list[list[int]]:
        try:
            if self._monitors_provider is not None:
                return [m["bounds"] for m in self._monitors_provider()]
        except Exception:
            pass
        return []

    def _probe_cursor(self):
        if self._cursor_provider is None:
            return None
        try:
            return self._cursor_provider()
        except Exception:
            return None

    def _prepare_pointer(self, force: bool = False) -> None:
        """Switch the compositor's active output to the target window output."""
        if not self._use_uinput() or not self._desired_output_rect:
            return
        rects = self._monitor_rects()
        try:
            uinput.switch_output(self._desired_output_rect, rects, force=force, cursor_provider=self._probe_cursor)
        except Exception:
            pass

    def _uinput_jump_exact(self, x: int, y: int) -> None:
        cur = self._probe_cursor()
        if cur is not None:
            # Relative pointer motion is 1:1 and independent of the compositor's
            # active output; use real cursor feedback to land exactly on target.
            uinput._ensure_devices()
            for _attempt in range(6):
                cx, cy = int(cur[0]), int(cur[1])
                dx, dy = int(x) - cx, int(y) - cy
                if dx == 0 and dy == 0:
                    break
                # Send in bounded chunks so very large jumps stay reliable.
                while dx != 0 or dy != 0:
                    sx = max(-500, min(500, dx))
                    sy = max(-500, min(500, dy))
                    uinput._relative_step(sx, sy, 1, sleep_ms=0)
                    dx -= sx
                    dy -= sy
                moved = None
                for _w in range(20):
                    time.sleep(0.005)
                    moved = self._probe_cursor()
                    if moved is not None and (int(moved[0]), int(moved[1])) != (cx, cy):
                        break
                cur = moved if moved is not None else (x, y)
                if abs(int(cur[0]) - int(x)) <= 1 and abs(int(cur[1]) - int(y)) <= 1:
                    break
            uinput.last_pointer = [int(x), int(y)]
            return
        # Fallback when no cursor session is available: absolute mapping.
        self._prepare_pointer()
        uinput.move_to(x, y)

    def _smooth_duration(self, dist: float) -> int:
        max_ms = int(getattr(self, "pointer_move_ms", 200) or 0)
        if max_ms <= 0 or dist < 2.5:
            return 0
        dur = max_ms * (min(1.0, dist / 650.0) ** 0.6)
        return int(max(40, min(max_ms, dur)))

    @staticmethod
    def _trajectory(x0: int, y0: int, x: int, y: int, steps: int) -> list[tuple[int, int]]:
        """Eased, slightly curved pointer path ending exactly at (x, y)."""
        dx, dy = float(x - x0), float(y - y0)
        dist = math.hypot(dx, dy)
        pts: list[tuple[int, int]] = []
        if dist <= 0.01:
            return [(int(x), int(y))]
        perp_x, perp_y = -dy / dist, dx / dist
        curve = -min(16.0, dist * 0.03)
        last_x, last_y = x0, y0
        for i in range(1, steps + 1):
            t = i / steps
            s = t * t * (3.0 - 2.0 * t)  # smoothstep ease-in-out
            arc = curve * math.sin(math.pi * s)
            px = x0 + dx * s + perp_x * arc
            py = y0 + dy * s + perp_y * arc
            ix, iy = int(round(px)), int(round(py))
            if i == steps:
                ix, iy = int(x), int(y)
            if (ix, iy) != (last_x, last_y):
                pts.append((ix, iy))
                last_x, last_y = ix, iy
        if last_x != int(x) or last_y != int(y):
            pts.append((int(x), int(y)))
        return pts

    def _verified_uinput_move(self, x: int, y: int) -> None:
        """Move the virtual pointer to (x, y), gliding smoothly by default."""
        cur = self._probe_cursor()
        if cur is None:
            self._prepare_pointer()
            uinput.move_to(x, y)
            return
        x0, y0 = int(cur[0]), int(cur[1])
        dist = math.hypot(int(x) - x0, int(y) - y0)
        dur_ms = self._smooth_duration(dist)
        if dur_ms <= 0:
            self._uinput_jump_exact(x, y)
            return
        uinput._ensure_devices()
        steps = max(6, min(60, int(round(dur_ms / 9.0))))
        interval = dur_ms / steps / 1000.0
        pts = self._trajectory(x0, y0, int(x), int(y), steps)
        last_x, last_y = x0, y0
        for (px, py) in pts:
            ddx, ddy = px - last_x, py - last_y
            if ddx or ddy:
                uinput._relative_step(ddx, ddy, 1, sleep_ms=0)
                last_x, last_y = px, py
            time.sleep(interval)
        # Verify final position; correct residual if the compositor clamped.
        moved = None
        for _w in range(20):
            time.sleep(0.005)
            moved = self._probe_cursor()
            if moved is not None and abs(int(moved[0]) - int(x)) <= 1 and abs(int(moved[1]) - int(y)) <= 1:
                break
        if moved is not None and (abs(int(moved[0]) - int(x)) > 1 or abs(int(moved[1]) - int(y)) > 1):
            self._uinput_jump_exact(x, y)
        uinput.last_pointer = [int(x), int(y)]

    def _xtest_smooth_to(self, x: int, y: int) -> None:
        if uinput.last_pointer is not None:
            x0, y0 = int(uinput.last_pointer[0]), int(uinput.last_pointer[1])
        else:
            x0, y0 = x11.cursor_pos()
        dist = math.hypot(int(x) - x0, int(y) - y0)
        dur_ms = self._smooth_duration(dist)
        if dur_ms > 0:
            steps = max(6, min(60, int(round(dur_ms / 9.0))))
            interval = dur_ms / steps / 1000.0
            for (px, py) in self._trajectory(x0, y0, int(x), int(y), steps):
                x11.xtest_motion(px, py)
                x11._flush()
                time.sleep(interval)
        x11.xtest_motion(int(x), int(y))
        x11._flush()
        uinput.last_pointer = [int(x), int(y)]

    def set_target_backend(self, backend: str) -> None:
        if backend:
            self.target_backend = backend

    def warm_up(self) -> None:
        """Initialise input devices in the background for low first-call latency."""
        try:
            if self._use_uinput_pref and uinput.available():
                uinput.warm_up()
        except Exception:
            pass

    def _use_uinput(self) -> bool:
        if self._use_uinput_pref:
            return uinput.available()
        # On X11 with working XTest, prefer XTest; otherwise use uinput.
        return (not x11.ready) and uinput.available()

    def _use_xtest(self) -> bool:
        return x11.ready and getattr(x11, "_xtest", False) and not self._use_uinput_pref

    # ------------------------------------------------------------------ keys
    @staticmethod
    def try_parse_key_name(name: str) -> bool:
        n = (name or "").strip().lower()
        if not n:
            return False
        return n in EVDEV_KEYS or len(n) == 1 or n.startswith("0x")

    def press_hotkey(self, chord: str) -> None:
        if self._use_uinput():
            uinput.press_chord(chord)
            return
        if self._use_xtest():
            x11.press_hotkey(chord)
            return
        raise CuaError("INPUT_FAILED", "Keyboard input is unavailable (no /dev/uinput or XTest).")

    def press_key_expression(self, expr: str) -> None:
        if self._use_uinput():
            uinput.press_key_expression(expr)
            return
        if self._use_xtest():
            x11.press_key_expression(expr)
            return
        raise CuaError("INPUT_FAILED", "Keyboard input is unavailable (no /dev/uinput or XTest).")

    def key_down(self, name: str, extended: bool = False) -> None:
        if self._use_uinput():
            kc, sh = uinput.resolve_key(name)
            uinput.key_event(kc, True)
            return
        if self._use_xtest():
            kc, sh = x11.resolve_named_key(name)
            x11.xtest_key(kc, True)
            x11._flush()
            return
        raise CuaError("INPUT_FAILED", "Keyboard input is unavailable.")

    def key_up(self, name: str, extended: bool = False) -> None:
        if self._use_uinput():
            kc, sh = uinput.resolve_key(name)
            uinput.key_event(kc, False)
            return
        if self._use_xtest():
            kc, sh = x11.resolve_named_key(name)
            x11.xtest_key(kc, False)
            x11._flush()
            return
        raise CuaError("INPUT_FAILED", "Keyboard input is unavailable.")

    def _wtype_type(self, text: str) -> bool:
        if not self._wtype:
            return False
        try:
            r = subprocess.run(
                [self._wtype, "--", text],
                capture_output=True,
                timeout=10,
            )
            if r.returncode == 0:
                return True
            # Some wtype versions accept text only through '-'
            r = subprocess.run(
                [self._wtype, "-"],
                input=text.encode("utf-8"),
                capture_output=True,
                timeout=10,
            )
            return r.returncode == 0
        except Exception:
            return False

    def type_text(self, text: str, delay_ms: int = 20) -> None:
        if not text:
            return
        with self._lock:
            if self._use_uinput():
                if uinput.can_type(text):
                    uinput.type_text(text, delay_ms=delay_ms, should_abort=self._should_abort)
                    return
                # Unsupported characters (e.g. Unicode not in the layout):
                # try wtype for native Wayland targets, else clipboard paste.
                if self.target_backend == "wayland" and self._wtype_type(text):
                    return
                ok, _ = self.try_paste_text(text)
                if ok:
                    return
                # Last resort: type what we can, substituting unsupported chars.
                cmap = uinput._char_map()
                for ch in text:
                    if self._should_abort and self._should_abort():
                        raise CuaError("HALTED", "Emergency stop interrupted typing.")
                    if ch in ("\r", "\n", "\t") or ch in cmap:
                        uinput.type_text(ch, delay_ms=delay_ms, should_abort=self._should_abort)
                    else:
                        ok, _ = self.try_paste_text(ch)
                        if not ok:
                            raise CuaError("INPUT_FAILED", f"Cannot type character {ch!r} with the current keyboard layout.")
                return
            if self._use_xtest():
                x11.type_text(text, delay_ms=delay_ms, should_abort=self._should_abort)
                return
            # Wayland without uinput
            if self.target_backend == "wayland" and self._wtype_type(text):
                return
            ok, reason = self.try_paste_text(text)
            if ok:
                return
            raise CuaError("INPUT_FAILED", f"Keyboard input is unavailable ({reason}).")

    # -------------------------------------------------------------- clipboard
    def try_paste_text(self, text: str) -> tuple[bool, str]:
        if not text:
            return False, ""
        ok, prev, reason = clipboard.get_text()
        if not ok:
            return False, reason
        if not clipboard.set_text(text):
            return False, "could not set clipboard"
        paste_ok = True
        try:
            self.press_hotkey("ctrl+v")
        except Exception:
            paste_ok = False
        time.sleep(min(0.9, max(0.38, (260 + len(text) // 8) / 1000.0)))
        restored = False
        for _ in range(10):
            if clipboard.restore(prev):
                restored = True
                break
            time.sleep(0.025)
        if not restored:
            log("warning: clipboard restore failed after paste-assisted typing")
        if not paste_ok:
            return False, "paste keystroke failed"
        if restored:
            return True, "clipboard paste; previous clipboard restored"
        return True, "clipboard paste; WARNING previous clipboard restore failed"

    # ------------------------------------------------------------------ mouse
    def cursor_pos(self) -> tuple[int, int]:
        cur = self._probe_cursor()
        if cur is not None:
            return int(cur[0]), int(cur[1])
        if uinput.last_pointer is not None:
            return int(uinput.last_pointer[0]), int(uinput.last_pointer[1])
        if x11.ready:
            return x11.cursor_pos()
        return (0, 0)

    def move_to(self, x: int, y: int) -> None:
        with self._lock:
            if self._use_uinput():
                self._verified_uinput_move(x, y)
                return
            if self._use_xtest():
                self._xtest_smooth_to(x, y)
                return
            raise CuaError("INPUT_FAILED", "Pointer input is unavailable (no /dev/uinput or XTest).")

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        with self._lock:
            if self._use_uinput():
                self._verified_uinput_move(x, y)
                time.sleep(0.02)
                for i in range(max(1, count)):
                    b = "right" if button == "right" else "middle" if button == "middle" else "left"
                    uinput.button(b, True)
                    time.sleep(0.02)
                    uinput.button(b, False)
                    if i != count - 1:
                        time.sleep(0.07)
                return
            if self._use_xtest():
                self._xtest_smooth_to(x, y)
                time.sleep(0.025)
                bcode = 3 if button == "right" else 2 if button == "middle" else 1
                for i in range(max(1, count)):
                    x11.xtest_button(bcode, True)
                    x11.xtest_button(bcode, False)
                    x11._flush()
                    if i != count - 1:
                        time.sleep(0.07)
                uinput.last_pointer = [int(x), int(y)]
                return
            raise CuaError("INPUT_FAILED", "Pointer input is unavailable (no /dev/uinput or XTest).")

    def scroll_at(self, x: int, y: int, vertical_notches: int, horizontal_notches: int = 0) -> None:
        with self._lock:
            if self._use_uinput():
                self._verified_uinput_move(x, y)
                time.sleep(0.015)
                rem = int(vertical_notches)
                while rem != 0:
                    step = (1 if rem > 0 else -1) * min(abs(rem), 3)
                    uinput._write(uinput._mouse_fd, uinput._sync_events((2, 8, step)))
                    rem -= step
                    time.sleep(0.025)
                rem = int(horizontal_notches)
                while rem != 0:
                    step = (1 if rem > 0 else -1) * min(abs(rem), 3)
                    uinput._write(uinput._mouse_fd, uinput._sync_events((2, 6, step)))
                    rem -= step
                    time.sleep(0.025)
                return
            if self._use_xtest():
                self._xtest_smooth_to(x, y)
                time.sleep(0.015)
                rem = int(vertical_notches)
                while rem != 0:
                    step = (1 if rem > 0 else -1) * min(abs(rem), 3)
                    btn = 4 if step > 0 else 5
                    for _ in range(abs(step)):
                        x11.xtest_button(btn, True)
                        x11.xtest_button(btn, False)
                    x11._flush()
                    rem -= step
                    time.sleep(0.025)
                rem = int(horizontal_notches)
                while rem != 0:
                    step = (1 if rem > 0 else -1) * min(abs(rem), 3)
                    btn = 7 if step > 0 else 6
                    for _ in range(abs(step)):
                        x11.xtest_button(btn, True)
                        x11.xtest_button(btn, False)
                    x11._flush()
                    rem -= step
                    time.sleep(0.025)
                uinput.last_pointer = [int(x), int(y)]
                return
            raise CuaError("INPUT_FAILED", "Pointer input is unavailable (no /dev/uinput or XTest).")

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left", duration_ms: int = 300) -> None:
        with self._lock:
            if self._use_uinput():
                self._verified_uinput_move(x1, y1)
                time.sleep(0.03)
                uinput.button(button, True)
                prev_x, prev_y = int(x1), int(y1)
                try:
                    steps = min(60, max(4, int(duration_ms / 15)))
                    for i in range(1, steps + 1):
                        t = i / steps
                        e = 2 * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 2) / 2
                        x = int(round(x1 + (x2 - x1) * e))
                        y = int(round(y1 + (y2 - y1) * e))
                        dx, dy = x - prev_x, y - prev_y
                        if dx or dy:
                            uinput._relative_step(dx, dy, 1, sleep_ms=0)
                        prev_x, prev_y = x, y
                        time.sleep(max(0.008, duration_ms / steps / 1000.0))
                finally:
                    uinput.button(button, False)
                uinput.last_pointer = [int(x2), int(y2)]
                return
            if self._use_xtest():
                self._xtest_smooth_to(x1, y1)
                time.sleep(0.03)
                bcode = 3 if button == "right" else 2 if button == "middle" else 1
                x11.xtest_button(bcode, True)
                try:
                    steps = min(60, max(4, int(duration_ms / 15)))
                    for i in range(1, steps + 1):
                        t = i / steps
                        e = 2 * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 2) / 2
                        x = int(round(x1 + (x2 - x1) * e))
                        y = int(round(y1 + (y2 - y1) * e))
                        x11.xtest_motion(x, y)
                        x11._flush()
                        time.sleep(max(0.008, duration_ms / steps / 1000.0))
                        uinput.last_pointer = [x, y]
                finally:
                    x11.xtest_button(bcode, False)
                    x11._flush()
                return
            raise CuaError("INPUT_FAILED", "Pointer input is unavailable (no /dev/uinput or XTest).")

    def release_all(self) -> None:
        try:
            if uinput.available():
                uinput.release_all()
        except Exception:
            pass
        try:
            if x11.ready:
                x11.release_all()
        except Exception:
            pass


input_manager = InputManager()
