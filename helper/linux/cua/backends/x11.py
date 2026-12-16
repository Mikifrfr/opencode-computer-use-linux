"""X11 backend using ctypes (libX11, libXtst, libXrandr).

Works on native X11 sessions and on XWayland inside Wayland sessions.
Every Xlib call sets explicit ctypes argtypes/restype to keep pointers safe.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import threading
import time
from typing import Any

from ..util import CuaError, log
from ..vision import Image, bgra_from_raw

# Xlib constants
IsViewable = 2
IsUnmapped = 0
ZPixmap = 2
AnyPropertyType = 0
PropModeReplace = 0
CurrentTime = 0
SubstructureRedirectMask = 0x1C00000  # SubstructureRedirect | SubstructureNotify
ClientMessage = 33
NoEventMask = 0
KeyPress = 2
KeyRelease = 3
ButtonPress = 4
ButtonRelease = 5
MotionNotify = 6
MappingNotify = 34
RevertToParent = 2


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("class_", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data_l", ctypes.c_long * 5),
        ("data_b", ctypes.c_char * 20),
        ("data_s", ctypes.c_short * 10),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", _XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
        ("f", ctypes.c_void_p * 6),
    ]


class _XRRMonitorInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_ulong),
        ("primary", ctypes.c_int),
        ("automatic", ctypes.c_int),
        ("noutput", ctypes.c_int),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("mwidth", ctypes.c_int),
        ("mheight", ctypes.c_int),
        ("outputs", ctypes.POINTER(ctypes.c_ulong)),
    ]


# Keysym mapping for named keys (matches helper/Input.cs KeyMap vocabulary).
NAMED_KEYS: dict[str, str] = {
    "backspace": "BackSpace", "back": "BackSpace", "bksp": "BackSpace",
    "tab": "Tab",
    "enter": "Return", "return": "Return",
    "shift": "Shift_L",
    "ctrl": "Control_L", "control": "Control_L",
    "alt": "Alt_L", "menu": "Alt_L",
    "pause": "Pause", "break": "Pause",
    "capslock": "Caps_Lock", "caps": "Caps_Lock",
    "esc": "Escape", "escape": "Escape",
    "space": "space", "spacebar": "space",
    "pageup": "Prior", "pgup": "Prior",
    "pagedown": "Next", "pgdn": "Next",
    "end": "End", "home": "Home",
    "left": "Left", "leftarrow": "Left", "arrowleft": "Left",
    "up": "Up", "uparrow": "Up", "arrowup": "Up",
    "right": "Right", "rightarrow": "Right", "arrowright": "Right",
    "down": "Down", "downarrow": "Down", "arrowdown": "Down",
    "printscreen": "Print", "prtsc": "Print", "prtscr": "Print",
    "insert": "Insert", "ins": "Insert",
    "delete": "Delete", "del": "Delete",
    "decimal": "KP_Decimal",
    "win": "Super_L", "lwin": "Super_L", "windows": "Super_L", "super": "Super_L", "meta": "Super_L",
    "rwin": "Super_R",
    "apps": "Menu", "contextmenu": "Menu",
    "numlock": "Num_Lock", "scrolllock": "Scroll_Lock",
    "add": "KP_Add", "subtract": "KP_Subtract", "multiply": "KP_Multiply", "divide": "KP_Divide",
    ";": "semicolon", "semicolon": "semicolon",
    "=": "equal", "equals": "equal", "plus": "plus",
    ",": "comma", "comma": "comma",
    "-": "minus", "minus": "minus",
    ".": "period", "period": "period", "dot": "period",
    "/": "slash", "slash": "slash",
    "`": "grave", "backtick": "grave", "grave": "grave",
    "[": "bracketleft", "leftbracket": "bracketleft", "lbracket": "bracketleft",
    "\\": "backslash", "backslash": "backslash",
    "]": "bracketright", "rightbracket": "bracketright", "rbracket": "bracketright",
    "'": "apostrophe", "quote": "apostrophe", "apostrophe": "apostrophe",
}
for _i in range(1, 25):
    NAMED_KEYS[f"f{_i}"] = f"F{_i}"
for _i in range(10):
    NAMED_KEYS[f"num{_i}"] = f"KP_{_i}"
    NAMED_KEYS[f"numpad{_i}"] = f"KP_{_i}"

MODIFIER_NAMES = {
    "ctrl": "Control_L", "control": "Control_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "altgr": "ISO_Level3_Shift",
    "win": "Super_L", "super": "Super_L", "meta": "Super_L", "windows": "Super_L", "lwin": "Super_L",
    "rwin": "Super_R",
}

PUNCT_KEYSYMS = {
    "+": "plus", "!": "exclam", "@": "at", "#": "numbersign", "$": "dollar",
    "%": "percent", "^": "asciicircum", "&": "ampersand", "*": "asterisk",
    "(": "parenleft", ")": "parenright", "_": "underscore", "?": "question",
    ":": "colon", '"': "quotedbl", "<": "less", ">": "greater", "{": "braceleft",
    "}": "braceright", "|": "bar", "~": "asciitilde",
}


class X11Backend:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ready = False
        self._init_error: str | None = None
        self.dpy = None
        self.root = 0
        self.screen = 0
        self.X = None
        self.XT = None
        self.XR = None
        self._atom_cache: dict[str, int] = {}
        self._error_ptr = None
        self._last_error = [0, 0]
        self._keymap: list[list[int]] | None = None
        self._min_keycode = 8
        self._max_keycode = 255
        self._per_keycode = 4
        self._spare_keycode: int | None = None
        self._spare_orig: list[int] | None = None
        self._mod_keycodes: dict[str, int] = {}
        try:
            self._load()
        except Exception as exc:
            self._init_error = str(exc)

    # ------------------------------------------------------------------ setup
    def _load(self) -> None:
        if not os.environ.get("DISPLAY"):
            raise RuntimeError("DISPLAY is not set")
        X = ctypes.CDLL("libX11.so.6")
        self.X = X
        X.XOpenDisplay.restype = ctypes.c_void_p
        X.XOpenDisplay.argtypes = [ctypes.c_char_p]
        dpy = X.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("cannot open X display")
        self.dpy = dpy

        def fn(name, restype, argtypes):
            f = getattr(X, name)
            f.restype = restype
            f.argtypes = argtypes
            return f

        self._f = {}
        P = ctypes.c_void_p
        U = ctypes.c_ulong
        I = ctypes.c_int
        self._f["XDefaultRootWindow"] = fn("XDefaultRootWindow", U, [P])
        self.root = self._f["XDefaultRootWindow"](dpy)
        self.screen = 0
        self._f["XInternAtom"] = fn("XInternAtom", U, [P, ctypes.c_char_p, I])
        self._f["XGetAtomName"] = fn("XGetAtomName", ctypes.c_char_p, [P, U])
        self._f["XFree"] = fn("XFree", I, [P])
        self._f["XGetWindowProperty"] = fn(
            "XGetWindowProperty",
            I,
            [P, U, U, ctypes.c_long, ctypes.c_long, I, U,
             ctypes.POINTER(U), ctypes.POINTER(I), ctypes.POINTER(U),
             ctypes.POINTER(U), ctypes.POINTER(P)],
        )
        self._f["XGetWindowAttributes"] = fn("XGetWindowAttributes", I, [P, U, ctypes.POINTER(_XWindowAttributes)])
        self._f["XQueryTree"] = fn(
            "XQueryTree",
            I,
            [P, U, ctypes.POINTER(U), ctypes.POINTER(U), ctypes.POINTER(ctypes.POINTER(U)), ctypes.POINTER(ctypes.c_uint)],
        )
        self._f["XTranslateCoordinates"] = fn(
            "XTranslateCoordinates", I,
            [P, U, U, I, I, ctypes.POINTER(I), ctypes.POINTER(I), ctypes.POINTER(U)],
        )
        self._f["XSendEvent"] = fn("XSendEvent", I, [P, U, I, ctypes.c_long, ctypes.POINTER(_XEvent)])
        self._f["XMapRaised"] = fn("XMapRaised", I, [P, U])
        self._f["XRaiseWindow"] = fn("XRaiseWindow", I, [P, U])
        self._f["XSetInputFocus"] = fn("XSetInputFocus", I, [P, U, I, U])
        self._f["XGetInputFocus"] = fn("XGetInputFocus", I, [P, ctypes.POINTER(U), ctypes.POINTER(I)])
        self._f["XIconifyWindow"] = fn("XIconifyWindow", I, [P, U, I])
        self._f["XMoveResizeWindow"] = fn("XMoveResizeWindow", I, [P, U, I, I, ctypes.c_uint, ctypes.c_uint])
        self._f["XFlush"] = fn("XFlush", I, [P])
        self._f["XSync"] = fn("XSync", I, [P, I])
        self._f["XQueryPointer"] = fn(
            "XQueryPointer", I,
            [P, U, ctypes.POINTER(U), ctypes.POINTER(U), ctypes.POINTER(I), ctypes.POINTER(I),
             ctypes.POINTER(I), ctypes.POINTER(I), ctypes.POINTER(ctypes.c_uint)],
        )
        self._f["XGetImage"] = fn("XGetImage", P, [P, U, I, I, ctypes.c_uint, ctypes.c_uint, U, I])
        self._f["XDestroyImage"] = fn("XDestroyImage", I, [P])
        self._f["XStringToKeysym"] = fn("XStringToKeysym", U, [ctypes.c_char_p])
        self._f["XKeysymToKeycode"] = fn("XKeysymToKeycode", ctypes.c_ubyte, [P, U])
        self._f["XDisplayKeycodes"] = fn("XDisplayKeycodes", I, [P, ctypes.POINTER(I), ctypes.POINTER(I)])
        self._f["XGetKeyboardMapping"] = fn(
            "XGetKeyboardMapping", ctypes.POINTER(U),
            [P, ctypes.c_ubyte, I, ctypes.POINTER(I)],
        )
        self._f["XChangeKeyboardMapping"] = fn(
            "XChangeKeyboardMapping", I,
            [P, I, I, ctypes.POINTER(U), I],
        )
        self._f["XKeysymToString"] = fn("XKeysymToString", ctypes.c_char_p, [U])
        self._f["XSetErrorHandler"] = fn("XSetErrorHandler", P, [P])
        self._f["XGetGeometry"] = fn(
            "XGetGeometry", I,
            [P, U, ctypes.POINTER(U), ctypes.POINTER(I), ctypes.POINTER(I),
             ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
             ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)],
        )

        # Error handler that records and ignores X errors (Xlib default exits).
        def _err_handler(display, event):
            try:
                self._last_error[0] += 1
            except Exception:
                pass
            return 0

        self._err_cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(_err_handler)
        self._f["XSetErrorHandler"](ctypes.cast(self._err_cb, ctypes.c_void_p))

        try:
            XT = ctypes.CDLL("libXtst.so.6")
            self.XT = XT
            XT.XTestFakeKeyEvent.restype = I
            XT.XTestFakeKeyEvent.argtypes = [P, ctypes.c_uint, I, U]
            XT.XTestFakeButtonEvent.restype = I
            XT.XTestFakeButtonEvent.argtypes = [P, ctypes.c_uint, I, U]
            XT.XTestFakeMotionEvent.restype = I
            XT.XTestFakeMotionEvent.argtypes = [P, I, I, I, U]
            self._xtest = True
        except Exception as exc:
            self._xtest = False
            log(f"libXtst unavailable: {exc}")

        self._xrandr = None
        try:
            XR = ctypes.CDLL("libXrandr.so.2")
            XR.XRRGetMonitors.restype = ctypes.POINTER(_XRRMonitorInfo)
            XR.XRRGetMonitors.argtypes = [P, U, I, ctypes.POINTER(I)]
            XR.XRRFreeMonitors.restype = None
            XR.XRRFreeMonitors.argtypes = [ctypes.POINTER(_XRRMonitorInfo)]
            self.XR = XR
            self._xrandr = True
        except Exception:
            self._xrandr = False

        self._ready = True

    @property
    def ready(self) -> bool:
        return self._ready

    # --------------------------------------------------------------- helpers
    def atom(self, name: str) -> int:
        if name in self._atom_cache:
            return self._atom_cache[name]
        a = int(self._f["XInternAtom"](self.dpy, name.encode("utf-8"), 0))
        self._atom_cache[name] = a
        return a

    def _get_property_raw(self, win: int, name: str) -> tuple[int, int, int, Any]:
        """Returns (actual_type, format, nitems, raw bytes or list[int])."""
        a = self.atom(name)
        if not a:
            return 0, 0, 0, None
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        prop = ctypes.c_void_p()
        status = self._f["XGetWindowProperty"](
            self.dpy, win, a, 0, 65536, 0, AnyPropertyType,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop),
        )
        if status != 0 or not prop.value:
            if prop.value:
                self._f["XFree"](prop)
            return 0, 0, 0, None
        try:
            n = int(nitems.value)
            fmt = int(actual_format.value)
            at = int(actual_type.value)
            if n == 0:
                return at, fmt, 0, None
            if fmt == 8:
                raw = ctypes.string_at(prop.value, n)
            elif fmt == 32:
                arr = (ctypes.c_ulong * n).from_address(prop.value)
                raw = [int(arr[i]) & 0xFFFFFFFF for i in range(n)]
            else:
                raw = ctypes.string_at(prop.value, n * (fmt // 8))
            return at, fmt, n, raw
        finally:
            self._f["XFree"](prop)

    def get_prop_bytes(self, win: int, name: str) -> bytes | None:
        at, fmt, n, raw = self._get_property_raw(win, name)
        if raw is None:
            return None
        if fmt == 8:
            return bytes(raw)
        return None

    def get_prop_utf8(self, win: int, name: str) -> str | None:
        raw = self.get_prop_bytes(win, name)
        if not raw:
            return None
        try:
            s = raw.decode("utf-8", errors="replace")
        except Exception:
            s = raw.decode("latin-1", errors="replace")
        return s.replace("\x00", "")

    def get_prop_str(self, win: int, name: str) -> str | None:
        raw = self.get_prop_bytes(win, name)
        if not raw:
            return None
        return raw.replace(b"\x00", b"").decode("latin-1", errors="replace")

    def get_prop_list(self, win: int, name: str) -> list[int]:
        at, fmt, n, raw = self._get_property_raw(win, name)
        if raw is None or fmt != 32:
            return []
        return list(raw)

    def get_prop_cardinal(self, win: int, name: str) -> int | None:
        vals = self.get_prop_list(win, name)
        return vals[0] if vals else None

    def attrs(self, win: int) -> _XWindowAttributes | None:
        a = _XWindowAttributes()
        r = self._f["XGetWindowAttributes"](self.dpy, win, ctypes.byref(a))
        if not r:
            return None
        return a

    def exists(self, win: int) -> bool:
        if not win:
            return False
        return self.attrs(win) is not None

    def translate(self, win: int, x: int = 0, y: int = 0) -> tuple[int, int]:
        tx = ctypes.c_int()
        ty = ctypes.c_int()
        child = ctypes.c_ulong()
        self._f["XTranslateCoordinates"](
            self.dpy, win, self.root, x, y,
            ctypes.byref(tx), ctypes.byref(ty), ctypes.byref(child),
        )
        return int(tx.value), int(ty.value)

    # ------------------------------------------------------------- process/app
    @staticmethod
    def resolve_process_app(pid: int) -> str:
        if not pid or pid <= 0:
            return ""
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            argv = [a.decode("utf-8", errors="replace") for a in raw.split(b"\x00") if a]
        except Exception:
            argv = []
        exe_base = ""
        try:
            exe_base = os.path.basename(os.readlink(f"/proc/{pid}/exe"))
        except Exception:
            pass
        comm = ""
        try:
            with open(f"/proc/{pid}/comm", "r", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
        except Exception:
            pass
        def is_interp(name: str) -> bool:
            n = name.lower()
            return bool(
                re.fullmatch(r"python\d*(\.\d+)*", n)
                or re.fullmatch(r"node\d*", n)
                or n in ("sh", "bash", "dash", "zsh", "fish", "env", "bwrap", "flatpak", "snap")
            )
        a0 = os.path.basename(argv[0]) if argv else ""
        cand = ""
        if a0 and not is_interp(a0) and not a0.startswith("-"):
            cand = a0
        elif exe_base and not is_interp(exe_base):
            cand = exe_base
        elif len(argv) > 1:
            cand = os.path.basename(argv[1])
        elif exe_base:
            cand = exe_base
        else:
            cand = comm
        cand = cand.strip().lower()
        if cand.endswith(".py") and not cand.startswith("cua-fixture"):
            # Prefer the launcher name (argv[0]) when the interpreter runs a .py script.
            if a0 and not is_interp(a0):
                cand = a0.strip().lower()
        return cand

    # ------------------------------------------------------------ enumeration
    def _window_info_raw(self, win: int, include_hidden: bool = False) -> dict[str, Any] | None:
        a = self.attrs(win)
        if a is None:
            return None
        if a.override_redirect:
            return None
        if not include_hidden and a.map_state != IsViewable:
            return None
        if a.width <= 0 or a.height <= 0:
            return None
        title = self.get_prop_utf8(win, "_NET_WM_NAME") or self.get_prop_str(win, "WM_NAME") or ""
        if not include_hidden and not title.strip():
            return None
        cls_raw = self.get_prop_bytes(win, "WM_CLASS")
        cls_name = ""
        if cls_raw:
            parts = [p.decode("utf-8", errors="replace") for p in cls_raw.split(b"\x00") if p]
            cls_name = parts[-1] if parts else ""
        pid = self.get_prop_cardinal(win, "_NET_WM_PID") or 0
        # Window types to skip (desktop chrome, tooltips, notifications, menus)
        types = self.get_prop_list(win, "_NET_WM_WINDOW_TYPE")
        type_atoms = {
            "dock": self.atom("_NET_WM_WINDOW_TYPE_DOCK"),
            "desktop": self.atom("_NET_WM_WINDOW_TYPE_DESKTOP"),
            "tooltip": self.atom("_NET_WM_WINDOW_TYPE_TOOLTIP"),
            "notification": self.atom("_NET_WM_WINDOW_TYPE_NOTIFICATION"),
            "menu": self.atom("_NET_WM_WINDOW_TYPE_MENU"),
            "dropdown": self.atom("_NET_WM_WINDOW_TYPE_DROPDOWN_MENU"),
            "popup": self.atom("_NET_WM_WINDOW_TYPE_POPUP_MENU"),
            "dnd": self.atom("_NET_WM_WINDOW_TYPE_DND"),
            "splash": self.atom("_NET_WM_WINDOW_TYPE_SPLASH"),
        }
        skip_types = {v for k, v in type_atoms.items() if k in ("dock", "desktop", "tooltip", "notification", "menu", "dropdown", "popup", "dnd") and v}
        if any(t in skip_types for t in types):
            return None
        state = self.get_prop_list(win, "_NET_WM_STATE")
        hidden_atom = self.atom("_NET_WM_STATE_HIDDEN")
        maxv = self.atom("_NET_WM_STATE_MAXIMIZED_VERT")
        maxh = self.atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        focused_atom = self.atom("_NET_WM_STATE_FOCUSED")
        minimized = hidden_atom in state or (a.map_state == IsUnmapped and include_hidden)
        maximized = maxv in state and maxh in state
        x, y = self.translate(win, 0, 0)
        rect = [x, y, int(a.width), int(a.height)]
        # Get frame extents if a reparenting WM is present.
        fe = self.get_prop_list(win, "_NET_FRAME_EXTENTS")
        bounds = list(rect)
        if len(fe) >= 4:
            left, right, top, bottom = fe[:4]
            bounds = [x - left, y - top, int(a.width) + left + right, int(a.height) + top + bottom]
        app = self.resolve_process_app(pid) or (cls_name.lower() if cls_name else "unknown")
        return {
            "id": int(win),
            "x11_id": int(win),
            "title": title,
            "className": cls_name,
            "pid": int(pid),
            "rect": rect,
            "bounds": bounds,
            "minimized": bool(minimized),
            "maximized": bool(maximized),
            "visible": a.map_state == IsViewable,
            "focused": focused_atom in state,
            "app": app,
            "state_atoms": state,
            "map_state": a.map_state,
            "depth": a.depth,
        }

    def list_windows(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        if not self._ready:
            return []
        with self._lock:
            # Prefer _NET_CLIENT_LIST when present (XWayland sets it), else tree.
            clients = self.get_prop_list(self.root, "_NET_CLIENT_LIST")
            # Also include _NET_CLIENT_LIST_STACKING if available
            stack = self.get_prop_list(self.root, "_NET_CLIENT_LIST_STACKING")
            ids: list[int] = []
            if stack:
                ids = list(dict.fromkeys(stack))
            elif clients:
                ids = list(dict.fromkeys(clients))
            if not ids:
                r = ctypes.c_ulong()
                p = ctypes.c_ulong()
                ch = ctypes.POINTER(ctypes.c_ulong)()
                n = ctypes.c_uint()
                if self._f["XQueryTree"](self.dpy, self.root, ctypes.byref(r), ctypes.byref(p), ctypes.byref(ch), ctypes.byref(n)):
                    raw = [int(ch[i]) for i in range(n.value)]
                    if ch:
                        self._f["XFree"](ch)
                    ids = list(reversed(raw))
            out: list[dict[str, Any]] = []
            seen: set[int] = set()
            for w in ids:
                if w in seen or not w:
                    continue
                seen.add(w)
                info = self._window_info_raw(w, include_hidden=include_hidden)
                if info:
                    out.append(info)
            # Append any viewable root children not listed (e.g. popups/dialogs)
            for w in self._root_children():
                if w in seen or not w:
                    continue
                info = self._window_info_raw(w, include_hidden=include_hidden)
                if info:
                    seen.add(w)
                    out.append(info)
            return out

    def _root_children(self) -> list[int]:
        r = ctypes.c_ulong()
        p = ctypes.c_ulong()
        ch = ctypes.POINTER(ctypes.c_ulong)()
        n = ctypes.c_uint()
        if not self._f["XQueryTree"](self.dpy, self.root, ctypes.byref(r), ctypes.byref(p), ctypes.byref(ch), ctypes.byref(n)):
            return []
        raw = [int(ch[i]) for i in range(n.value)]
        if ch:
            self._f["XFree"](ch)
        return list(reversed(raw))

    def foreground_window(self) -> int:
        if not self._ready:
            return 0
        with self._lock:
            active = self.get_prop_cardinal(self.root, "_NET_ACTIVE_WINDOW")
            if active and self.exists(active):
                return int(active)
            focus = ctypes.c_ulong()
            revert = ctypes.c_int()
            self._f["XGetInputFocus"](self.dpy, ctypes.byref(focus), ctypes.byref(revert))
            w = int(focus.value)
            # Climb the tree until a mapped top-level-ish window.
            for _ in range(16):
                if not w or w == self.root or w == 1:
                    break
                a = self.attrs(w)
                if a is None:
                    break
                if a.map_state == IsViewable and a.width > 20 and a.height > 20:
                    return w
                # find parent
                rr = ctypes.c_ulong()
                par = ctypes.c_ulong()
                ch = ctypes.POINTER(ctypes.c_ulong)()
                n = ctypes.c_uint()
                if not self._f["XQueryTree"](self.dpy, w, ctypes.byref(rr), ctypes.byref(par), ctypes.byref(ch), ctypes.byref(n)):
                    break
                if ch:
                    self._f["XFree"](ch)
                w = int(par.value)
            return 0

    def cursor_pos(self) -> tuple[int, int]:
        if not self._ready:
            return (0, 0)
        with self._lock:
            rr = ctypes.c_ulong()
            cr = ctypes.c_ulong()
            rx = ctypes.c_int()
            ry = ctypes.c_int()
            wx = ctypes.c_int()
            wy = ctypes.c_int()
            mask = ctypes.c_uint()
            ok = self._f["XQueryPointer"](
                self.dpy, self.root, ctypes.byref(rr), ctypes.byref(cr),
                ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask),
            )
            if ok:
                return (int(rx.value), int(ry.value))
            return (0, 0)

    # --------------------------------------------------------------- monitors
    def monitors(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self._ready:
            return out
        with self._lock:
            if self._xrandr and self.XR is not None:
                n = ctypes.c_int()
                ptr = self.XR.XRRGetMonitors(self.dpy, self.root, 1, ctypes.byref(n))
                if ptr:
                    try:
                        for i in range(n.value):
                            m = ptr[i]
                            name = ""
                            try:
                                nm_ptr = self._f["XGetAtomName"](self.dpy, m.name)
                                if nm_ptr:
                                    name = nm_ptr.decode("utf-8", errors="replace") if isinstance(nm_ptr, bytes) else str(nm_ptr)
                            except Exception:
                                name = ""
                            out.append(
                                {
                                    "handle": int(m.name),
                                    "device": name or f"X11-{i}",
                                    "primary": bool(m.primary),
                                    "bounds": [int(m.x), int(m.y), int(m.width), int(m.height)],
                                    "workArea": [int(m.x), int(m.y), int(m.width), int(m.height)],
                                }
                            )
                    finally:
                        self.XR.XRRFreeMonitors(ptr)
            if not out:
                a = self.attrs(self.root)
                if a is not None:
                    out.append(
                        {
                            "handle": 1,
                            "device": "X11",
                            "primary": True,
                            "bounds": [0, 0, int(a.width), int(a.height)],
                            "workArea": [0, 0, int(a.width), int(a.height)],
                        }
                    )
        return out

    # ----------------------------------------------------------------- actions
    def _send_client_message(self, win: int, msg_type: str, data: list[int]) -> None:
        ev = _XEvent()
        ctypes.memset(ctypes.byref(ev), 0, ctypes.sizeof(ev))
        ev.xclient.type = ClientMessage
        ev.xclient.serial = 0
        ev.xclient.send_event = 1
        ev.xclient.display = self.dpy
        ev.xclient.window = win
        ev.xclient.message_type = self.atom(msg_type)
        ev.xclient.format = 32
        for i, v in enumerate(data[:5]):
            ev.xclient.data_l[i] = int(v) & 0xFFFFFFFF
        self._f["XSendEvent"](self.dpy, self.root, 0, SubstructureRedirectMask | 0x20000, ctypes.byref(ev))
        self._f["XFlush"](self.dpy)

    def activate_window(self, win: int) -> bool:
        if not self._ready or not win:
            return False
        with self._lock:
            if not self.exists(win):
                return False
            self._send_client_message(
                win,
                "_NET_ACTIVE_WINDOW",
                [2, CurrentTime, 0, 0, 0],
            )
            try:
                self._f["XMapRaised"](self.dpy, win)
                self._f["XSetInputFocus"](self.dpy, win, RevertToParent, CurrentTime)
                self._f["XSync"](self.dpy, 0)
            except Exception:
                pass
            return True

    def close_window(self, win: int) -> bool:
        if not self._ready or not self.exists(win):
            return False
        with self._lock:
            protocols = self.get_prop_list(win, "WM_PROTOCOLS")
            delete_atom = self.atom("WM_DELETE_WINDOW")
            if not protocols or delete_atom in protocols:
                self._send_client_message(win, "WM_PROTOCOLS", [delete_atom, CurrentTime, 0, 0, 0])
            else:
                self._send_client_message(win, "WM_PROTOCOLS", [delete_atom, CurrentTime, 0, 0, 0])
            return True

    def minimize_window(self, win: int) -> bool:
        if not self._ready or not self.exists(win):
            return False
        with self._lock:
            self._f["XIconifyWindow"](self.dpy, win, self.screen)
            self._f["XFlush"](self.dpy)
            return True

    def maximize_window(self, win: int) -> bool:
        if not self._ready or not self.exists(win):
            return False
        with self._lock:
            maxv = self.atom("_NET_WM_STATE_MAXIMIZED_VERT")
            maxh = self.atom("_NET_WM_STATE_MAXIMIZED_HORZ")
            self._send_client_message(win, "_NET_WM_STATE", [1, maxv, maxh, 2, 0])
            return True

    def restore_window(self, win: int) -> bool:
        if not self._ready or not self.exists(win):
            return False
        with self._lock:
            maxv = self.atom("_NET_WM_STATE_MAXIMIZED_VERT")
            maxh = self.atom("_NET_WM_STATE_MAXIMIZED_HORZ")
            self._send_client_message(win, "_NET_WM_STATE", [0, maxv, maxh, 2, 0])
            self._f["XMapRaised"](self.dpy, win)
            self._f["XFlush"](self.dpy)
            return True

    def move_resize(self, win: int, x: int, y: int, w: int, h: int) -> bool:
        if not self._ready or not self.exists(win):
            return False
        with self._lock:
            self._f["XMoveResizeWindow"](self.dpy, win, int(x), int(y), int(w), int(h))
            self._f["XSync"](self.dpy, 0)
            return True

    # ----------------------------------------------------------------- capture
    def capture_window(self, win: int) -> Image:
        """Capture an X11 window's pixels with XGetImage."""
        with self._lock:
            if not self._ready:
                raise CuaError("CAPTURE_FAILED", "X11 display is not available")
            a = self.attrs(win)
            if a is None:
                raise CuaError("WINDOW_CLOSED", "Window no longer exists.")
            w, h = int(a.width), int(a.height)
            if w < 1 or h < 1:
                raise CuaError("WINDOW_OFFSCREEN", "Window has an empty size.")
            img_ptr = self._f["XGetImage"](self.dpy, win, 0, 0, w, h, 0xFFFFFFFF, ZPixmap)
            if not img_ptr:
                raise CuaError("CAPTURE_FAILED", "XGetImage failed.")
            try:
                xi = ctypes.cast(img_ptr, ctypes.POINTER(_XImage)).contents
                bpl = int(xi.bytes_per_line)
                bpp = int(xi.bits_per_pixel)
                data = ctypes.string_at(xi.data, bpl * int(xi.height))
                raw_w, raw_h = int(xi.width), int(xi.height)
            finally:
                try:
                    self._f["XDestroyImage"](img_ptr)
                except Exception:
                    pass
            # X11 masks: standard 32-bit BGRX little-endian.
            if bpp == 32:
                return Image(bgra_from_raw(data, raw_w, raw_h, bpl, "bgrx"), raw_w, raw_h)
            if bpp == 24:
                # convert 24bpp BGR rows (bpl padded) to 32-bit BGRA
                n = raw_w * raw_h
                out = bytearray(n * 4)
                for y in range(raw_h):
                    row = data[y * bpl : y * bpl + raw_w * 3]
                    ro = y * raw_w * 4
                    out[ro : ro + raw_w * 4][0::4] = row[0::3]
                    out[ro : ro + raw_w * 4][1::4] = row[1::3]
                    out[ro : ro + raw_w * 4][2::4] = row[2::3]
                    out[ro : ro + raw_w * 4][3::4] = b"\xff" * raw_w
                return Image(bytes(out), raw_w, raw_h)
            if bpp == 16:
                # RGB565 -> BGRA
                out = bytearray(raw_w * raw_h * 4)
                for y in range(raw_h):
                    for x in range(raw_w):
                        lo = data[y * bpl + x * 2]
                        hi = data[y * bpl + x * 2 + 1]
                        v = lo | (hi << 8)
                        r = ((v >> 11) & 0x1F) * 255 // 31
                        g = ((v >> 5) & 0x3F) * 255 // 63
                        b = (v & 0x1F) * 255 // 31
                        o = (y * raw_w + x) * 4
                        out[o] = b
                        out[o + 1] = g
                        out[o + 2] = r
                        out[o + 3] = 255
                return Image(bytes(out), raw_w, raw_h)
            raise CuaError("CAPTURE_FAILED", f"Unsupported X11 image format ({bpp}bpp)")

    def capture_root(self, x: int, y: int, w: int, h: int) -> Image:
        """Capture a region of the X root window (native X11 sessions)."""
        with self._lock:
            if not self._ready:
                raise CuaError("CAPTURE_FAILED", "X11 display is not available")
            img_ptr = self._f["XGetImage"](self.dpy, self.root, int(x), int(y), int(w), int(h), 0xFFFFFFFF, ZPixmap)
            if not img_ptr:
                raise CuaError("CAPTURE_FAILED", "Root capture failed.")
            try:
                xi = ctypes.cast(img_ptr, ctypes.POINTER(_XImage)).contents
                bpl = int(xi.bytes_per_line)
                data = ctypes.string_at(xi.data, bpl * int(xi.height))
                raw_w, raw_h = int(xi.width), int(xi.height)
            finally:
                try:
                    self._f["XDestroyImage"](img_ptr)
                except Exception:
                    pass
            return bgra_from_raw(data, raw_w, raw_h, bpl, "bgrx")

    # ------------------------------------------------------------------- input
    def _flush(self) -> None:
        self._f["XFlush"](self.dpy)

    def sync(self) -> None:
        self._f["XSync"](self.dpy, 0)

    def xtest_key(self, keycode: int, press: bool) -> None:
        if not getattr(self, "_xtest", False):
            raise CuaError("INPUT_FAILED", "XTest extension is not available.")
        self.XT.XTestFakeKeyEvent(self.dpy, int(keycode), 1 if press else 0, 0)

    def xtest_button(self, button: int, press: bool) -> None:
        if not getattr(self, "_xtest", False):
            raise CuaError("INPUT_FAILED", "XTest extension is not available.")
        self.XT.XTestFakeButtonEvent(self.dpy, int(button), 1 if press else 0, 0)

    def xtest_motion(self, x: int, y: int) -> None:
        if not getattr(self, "_xtest", False):
            raise CuaError("INPUT_FAILED", "XTest extension is not available.")
        self.XT.XTestFakeMotionEvent(self.dpy, -1, int(x), int(y), 0)

    def refresh_keymap(self) -> None:
        min_k = ctypes.c_int()
        max_k = ctypes.c_int()
        self._f["XDisplayKeycodes"](self.dpy, ctypes.byref(min_k), ctypes.byref(max_k))
        self._min_keycode = int(min_k.value)
        self._max_keycode = int(max_k.value)
        per = ctypes.c_int()
        ptr = self._f["XGetKeyboardMapping"](
            self.dpy, ctypes.c_ubyte(self._min_keycode),
            self._max_keycode - self._min_keycode + 1, ctypes.byref(per),
        )
        if not ptr:
            self._keymap = None
            return
        n = self._max_keycode - self._min_keycode + 1
        p = int(per.value)
        self._per_keycode = p
        map_ = []
        for i in range(n):
            map_.append([int(ptr[i * p + j]) for j in range(p)])
        self._f["XFree"](ptr)
        self._keymap = map_
        self._spare_keycode = None
        self._spare_orig = None
        self._mod_keycodes.clear()
        for name in ("Control_L", "Shift_L", "Alt_L", "Super_L", "Super_R", "ISO_Level3_Shift"):
            ks = self.keysym(name)
            kc = int(self._f["XKeysymToKeycode"](self.dpy, ks))
            if kc:
                self._mod_keycodes[name] = kc

    def keysym(self, name_or_char: str) -> int:
        if len(name_or_char) == 1 and ord(name_or_char) < 0x100:
            return ord(name_or_char)
        ks = self._f["XStringToKeysym"](name_or_char.encode("utf-8"))
        return int(ks or 0)

    def _ensure_keymap(self) -> None:
        if self._keymap is None:
            self.refresh_keymap()

    def lookup_keysym(self, keysym: int) -> tuple[int, bool] | None:
        """Find (keycode, needs_shift) for a keysym in the current keymap."""
        self._ensure_keymap()
        if not self._keymap:
            return None
        for idx, syms in enumerate(self._keymap):
            kc = self._min_keycode + idx
            if not syms:
                continue
            if syms[0] == keysym and syms[0] != 0:
                return kc, False
            if len(syms) > 1 and syms[1] == keysym and syms[1] != 0:
                return kc, True
        return None

    def keysym_to_keycode(self, keysym: int) -> tuple[int, bool]:
        hit = self.lookup_keysym(keysym)
        if hit:
            return hit
        kc = int(self._f["XKeysymToKeycode"](self.dpy, keysym))
        if kc:
            return kc, False
        raise CuaError("BAD_KEY", f"No keycode available for keysym 0x{keysym:x}.")

    def _find_spare(self) -> int:
        self._ensure_keymap()
        assert self._keymap is not None
        if self._spare_keycode is not None:
            return self._spare_keycode
        # Prefer a keycode whose entire mapping is zero.
        for kc in range(self._max_keycode, self._min_keycode - 1, -1):
            syms = self._keymap[kc - self._min_keycode]
            if all(s == 0 for s in syms):
                self._spare_keycode = kc
                self._spare_orig = list(syms)
                return kc
        # Otherwise reuse a high keycode and remember its previous mapping.
        kc = self._max_keycode
        self._spare_keycode = kc
        self._spare_orig = list(self._keymap[kc - self._min_keycode])
        return kc

    def _set_keycode_keysym(self, kc: int, keysym: int) -> None:
        per = max(1, self._per_keycode)
        arr = (ctypes.c_ulong * per)()
        arr[0] = keysym
        for j in range(1, per):
            arr[j] = 0
        self._f["XChangeKeyboardMapping"](self.dpy, int(kc), per, arr, 1)
        self.sync()

    def _restore_spare(self, kc: int) -> None:
        orig = self._spare_orig or [0]
        per = max(1, self._per_keycode, len(orig))
        arr = (ctypes.c_ulong * per)()
        for j in range(min(len(orig), per)):
            arr[j] = orig[j]
        self._f["XChangeKeyboardMapping"](self.dpy, int(kc), per, arr, 1)
        self.sync()

    def _tap_keycode(self, kc: int, shift: bool = False, ctrl: bool = False, alt: bool = False) -> None:
        mods = []
        if shift:
            mods.append("Shift_L")
        if ctrl:
            mods.append("Control_L")
        if alt:
            mods.append("Alt_L")
        pressed = []
        if self._keymap is None:
            self._ensure_keymap()
        for m in mods:
            mkc = self._mod_meta(m)
            if mkc:
                self.xtest_key(mkc, True)
                pressed.append(mkc)
        self.xtest_key(kc, True)
        self.xtest_key(kc, False)
        for mkc in reversed(pressed):
            self.xtest_key(mkc, False)
        self._flush()

    def _mod_meta(self, name: str) -> int:
        if name in self._mod_keycodes:
            return self._mod_keycodes[name]
        ks = self.keysym(name)
        kc = int(self._f["XKeysymToKeycode"](self.dpy, ks))
        self._mod_keycodes[name] = kc
        return kc

    def resolve_named_key(self, name: str) -> tuple[int, bool]:
        """Resolve a key name/char to (keycode, needs_shift)."""
        n = name.strip()
        if not n:
            raise CuaError("BAD_KEY", "Empty key name.")
        lower = n.lower()
        if lower in NAMED_KEYS:
            sym_name = NAMED_KEYS[lower]
            ks = self.keysym(sym_name)
            if not ks:
                raise CuaError("BAD_KEY", f"Unknown key name: '{n}'.")
            return self.keysym_to_keycode(ks)
        if len(n) == 1:
            ch = n
            if ch in PUNCT_KEYSYMS:
                ks = self.keysym(PUNCT_KEYSYMS[ch])
                return self.keysym_to_keycode(ks)
            ks = ord(ch) if ord(ch) < 0x100 else (0x01000000 | ord(ch))
            return self.keysym_to_keycode(ks)
        if lower.startswith("0x"):
            try:
                kc = int(lower, 16)
            except ValueError:
                raise CuaError("BAD_KEY", f"Unknown key name: '{n}'.")
            if kc < 0 or kc > 255:
                raise CuaError("BAD_KEY", f"Unknown key name: '{n}'.")
            return kc, False
        # Allow X11 keysym names as a convenience (e.g. "Return", "BackSpace")
        ks = self.keysym(n)
        if ks:
            return self.keysym_to_keycode(ks)
        raise CuaError("BAD_KEY", f"Unknown key name: '{n}'. Valid examples: ctrl, shift, alt, enter, tab, esc, f1-f12, letters, digits.")

    def press_hotkey(self, chord: str) -> None:
        chord = chord.strip()
        if not chord:
            raise CuaError("BAD_KEY", "Empty key chord.")
        tokens = chord.split("+")
        # Handle literal '+' as the final key ("ctrl++", "+").
        if len(tokens) >= 2 and tokens[-1] == "" and tokens[-2] == "":
            tokens = tokens[:-2]
            tokens.append("+")
        elif chord == "+":
            tokens = ["+"]
        tokens = [t.strip() for t in tokens if t.strip() != "" or False]
        # (empty interior tokens are ignored unless reconstructed above)
        tokens = [t for t in tokens if t != ""]
        if not tokens:
            raise CuaError("BAD_KEY", "Empty key chord.")
        *mods, key = tokens
        mod_keycodes: list[int] = []
        for m in mods:
            ml = m.lower()
            if ml not in MODIFIER_NAMES:
                raise CuaError("BAD_KEY", f"'{m}' is not a modifier in chord '{chord}'.")
            mkc = self._mod_meta(MODIFIER_NAMES[ml])
            if mkc:
                mod_keycodes.append(mkc)
        # Resolve final key; remap a spare keycode if it needs a shift level we
        # cannot reach directly or is not in the keymap.
        key_ks = self._key_to_keysym(key)
        hit = self.lookup_keysym(key_ks)
        remapped = False
        need_shift = False
        if hit:
            kc, need_shift = hit
        else:
            kc = self._find_spare()
            self._set_keycode_keysym(kc, key_ks)
            remapped = True
        for mkc in mod_keycodes:
            self.xtest_key(mkc, True)
        if need_shift:
            sk = self._mod_meta("Shift_L")
            if sk:
                self.xtest_key(sk, True)
        self.xtest_key(kc, True)
        self.xtest_key(kc, False)
        if need_shift:
            sk = self._mod_meta("Shift_L")
            if sk:
                self.xtest_key(sk, False)
        for mkc in reversed(mod_keycodes):
            self.xtest_key(mkc, False)
        self._flush()
        if remapped:
            time.sleep(0.01)
            self._restore_spare(kc)

    def _key_to_keysym(self, key: str) -> int:
        n = key.strip()
        lower = n.lower()
        if lower in NAMED_KEYS:
            ks = self.keysym(NAMED_KEYS[lower])
            if ks:
                return ks
            raise CuaError("BAD_KEY", f"Unknown key name: '{key}'.")
        if len(n) == 1:
            ch = n
            if ch in PUNCT_KEYSYMS:
                ks = self.keysym(PUNCT_KEYSYMS[ch])
                if ks:
                    return ks
            return ord(ch) if ord(ch) < 0x100 else (0x01000000 | ord(ch))
        if lower.startswith("0x"):
            try:
                kc = int(lower, 16)
            except ValueError:
                raise CuaError("BAD_KEY", f"Unknown key name: '{key}'.")
            self._ensure_keymap()
            if self._keymap and self._min_keycode <= kc <= self._max_keycode:
                syms = self._keymap[kc - self._min_keycode]
                if syms and syms[0]:
                    return syms[0]
            raise CuaError("BAD_KEY", f"Unknown key name: '{key}'.")
        ks = self.keysym(n)
        if ks:
            return ks
        raise CuaError("BAD_KEY", f"Unknown key name: '{key}'. Valid examples: ctrl, shift, alt, enter, tab, esc, f1-f12, letters, digits.")

    def press_key_expression(self, expr: str) -> None:
        expr = (expr or "").strip()
        if not expr:
            raise CuaError("BAD_KEY", "Empty key expression.")
        if " " in expr and "+" not in expr:
            parts = expr.split()
            for i, p in enumerate(parts):
                self.press_hotkey(p)
                if i != len(parts) - 1:
                    time.sleep(0.03)
        else:
            self.press_hotkey(expr)

    def _type_char(self, ch: str) -> None:
        if ch == "\r":
            return
        if ch == "\n":
            kc, _ = self.resolve_named_key("enter")
            self._tap_keycode(kc)
            return
        if ch == "\t":
            kc, _ = self.resolve_named_key("tab")
            self._tap_keycode(kc)
            return
        cp = ord(ch)
        ks = cp if cp < 0x100 else (0x01000000 | cp)
        hit = self.lookup_keysym(ks)
        if hit:
            kc, need_shift = hit
            self._tap_keycode(kc, shift=need_shift)
            return
        kc = self._find_spare()
        self._set_keycode_keysym(kc, ks)
        self.xtest_key(kc, True)
        self.xtest_key(kc, False)
        self._flush()
        time.sleep(0.012)
        self._restore_spare(kc)

    def type_text(self, text: str, delay_ms: int = 20, should_abort=None) -> None:
        if not text:
            return
        with self._lock:
            for ch in text:
                if should_abort and should_abort():
                    raise CuaError("HALTED", "Emergency stop interrupted typing.")
                self._type_char(ch)
                if delay_ms > 0:
                    time.sleep(delay_ms / 1000.0)

    def release_all(self) -> None:
        if not self._ready:
            return
        try:
            with self._lock:
                for name in ("Shift_L", "Control_L", "Alt_L", "Super_L", "Super_R"):
                    kc = self._mod_meta(name)
                    if kc:
                        self.xtest_key(kc, False)
                for btn in (1, 2, 3):
                    self.xtest_button(btn, False)
                self._flush()
        except Exception:
            pass


x11 = X11Backend()
