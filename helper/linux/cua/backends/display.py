"""Unified Linux window system: X11/XWayland + Wayland cua-wl + AT-SPI frames."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from typing import Any

import cairo

from .. import paths
from ..models import ElementInfo, WindowInfo
from ..policy import PolicyService
from ..util import CuaError, log, rect_intersect
from ..vision import Image, bgra_from_raw, is_nearly_uniform
from .atspi import AtspiService
from .input import input_manager
from .wl import CuaWlClient
from .x11 import x11


def _union_rect(rects: list[list[int]]) -> list[int]:
    if not rects:
        return [0, 0, 0, 0]
    x1 = min(r[0] for r in rects)
    y1 = min(r[1] for r in rects)
    x2 = max(r[0] + r[2] for r in rects)
    y2 = max(r[1] + r[3] for r in rects)
    return [x1, y1, x2 - x1, y2 - y1]


def _output_label(outs: list[dict[str, Any]], rect: list[int]) -> str:
    cx = rect[0] + rect[2] // 2
    cy = rect[1] + rect[3] // 2
    for o in outs:
        if o["x"] <= cx < o["x"] + o["width"] and o["y"] <= cy < o["y"] + o["height"]:
            return str(o.get("name") or "")
    return ""


def _monitor_rect_for(outputs: list[dict[str, Any]], name: str) -> list[int] | None:
    for o in outputs:
        if o.get("name") == name:
            return [int(o["x"]), int(o["y"]), int(o["width"]), int(o["height"])]
    return None


class WindowSystem:
    def __init__(self) -> None:
        self.wl = CuaWlClient()
        self.x11 = x11
        self.atspi = AtspiService()
        self.input = input_manager
        self._atspi_ids: dict[str, int] = {}
        self._lock = threading.RLock()
        self.atspi.set_fallback_callbacks(self._atspi_click_center, self.activate_window_by_id)
        self.input.set_monitors_provider(self.monitors)
        self.input.set_cursor_provider(self._cursor_info)

    def _cursor_info(self):
        d = self._wl_list()
        if not d:
            return None
        c = d.get("cursor")
        if isinstance(c, dict) and "x" in c and "y" in c:
            return (int(c["x"]), int(c["y"]))
        return None

    # ---------------------------------------------------------- basic helpers
    def _wl_list(self) -> dict[str, Any] | None:
        try:
            d = self.wl.list()
            if d and d.get("ok"):
                return d
        except Exception:
            pass
        return None

    @property
    def wayland_available(self) -> bool:
        return self._wl_list() is not None

    def monitors(self) -> list[dict[str, Any]]:
        d = self._wl_list()
        out: list[dict[str, Any]] = []
        if d and d.get("outputs"):
            seen_primary = False
            for i, o in enumerate(d["outputs"]):
                if int(o.get("width") or 0) <= 0 or int(o.get("height") or 0) <= 0:
                    continue
                primary = False
                if not seen_primary and (int(o.get("x", 0)) == 0 and int(o.get("y", 0)) == 0 or i == 0):
                    primary = True
                    seen_primary = True
                bounds = [int(o["x"]), int(o["y"]), int(o["width"]), int(o["height"])]
                out.append(
                    {
                        "handle": int(o.get("global", i + 1)),
                        "device": str(o.get("name") or f"WAYLAND-{i}"),
                        "primary": primary,
                        "bounds": bounds,
                        "workArea": list(bounds),
                    }
                )
        if not out and x11.ready:
            out = x11.monitors()
        if not out:
            out = [
                {
                    "handle": 1,
                    "device": "screen",
                    "primary": True,
                    "bounds": [0, 0, 1920, 1080],
                    "workArea": [0, 0, 1920, 1080],
                }
            ]
        return out

    def virtual_screen(self) -> list[int]:
        return _union_rect([m["bounds"] for m in self.monitors()])

    def cursor_pos(self) -> tuple[int, int]:
        return self.input.cursor_pos()

    # ------------------------------------------------------ window enumeration
    def _match_x11_to_wl(self, xw: dict[str, Any], toplevels: list[dict[str, Any]], used: set[int]) -> dict[str, Any] | None:
        xtitle = (xw.get("title") or "").strip()
        xcls = (xw.get("className") or "").lower()
        xr = xw["rect"]
        best = None
        best_score = -1
        for t in toplevels:
            if t["id"] in used:
                continue
            if not t.get("has_geometry"):
                continue
            ttitle = (t.get("title") or "").strip()
            if xtitle and ttitle and xtitle != ttitle:
                continue
            if not xtitle and ttitle:
                continue
            score = 0
            if xtitle == ttitle and xtitle:
                score += 60
            # Geometry: cosmic may add server-side titlebar above X11 client.
            if abs(int(t["x"]) - xr[0]) <= 3 and abs(int(t["width"]) - xr[2]) <= 3:
                score += 40
                th = int(t["height"])
                ty = int(t["y"])
                if th >= xr[3] and th - xr[3] <= 100:
                    if ty <= xr[1] <= ty + (th - xr[3]) + 3:
                        score += 30
                elif abs(th - xr[3]) <= 3 and abs(ty - xr[1]) <= 3:
                    score += 30
            aid = (t.get("app_id") or "").lower()
            if xcls and (xcls == aid or xcls in aid or aid in xcls):
                score += 10
            if score > best_score:
                best_score = score
                best = t
        if best is not None and best_score >= 40:
            return best
        return None

    def _match_frame_to_toplevel(
        self, t: dict[str, Any], frames: list[dict[str, Any]], used: set[int]
    ) -> dict[str, Any] | None:
        title = (t.get("title") or "").strip()
        app_id = (t.get("app_id") or "").lower()
        best = None
        best_score = -1
        for i, f in enumerate(frames):
            if i in used:
                continue
            ftitle = (f.get("title") or "").strip()
            score = 0
            if title and ftitle == title:
                score += 100
            elif title and ftitle and (title in ftitle or ftitle in title):
                score += 30
            aname = (f.get("app_name") or "").lower()
            if app_id:
                short = app_id.split(".")[-1]
                if aname == app_id or aname == short or aname in app_id or short in aname:
                    score += 25
            if score > best_score:
                best_score = score
                best = (i, f)
        if best is not None and best_score >= 30:
            return best
        return None

    def _resolve_app_for_pid(self, pid: int, fallback: str = "") -> str:
        if pid:
            try:
                app = x11.resolve_process_app(pid)
                if app:
                    return app
            except Exception:
                pass
        return fallback

    def _build_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        wl_data = self._wl_list()
        toplevels = list(wl_data.get("toplevels", [])) if wl_data else []
        outputs = list(wl_data.get("outputs", [])) if wl_data else []
        frames = self.atspi.list_frames() if self.atspi.available else []
        xwins = self.x11.list_windows(include_hidden=include_hidden) if self.x11.ready else []

        matched_wl_ids: set[int] = set()
        matched_frame_idx: set[int] = set()
        windows: list[WindowInfo] = []

        # 1) X11 / XWayland windows
        for xw in xwins:
            t = self._match_x11_to_wl(xw, toplevels, matched_wl_ids)
            wl_id = 0
            out_name = ""
            if t is not None:
                matched_wl_ids.add(t["id"])
                wl_id = int(t["id"])
                out_name = str(t.get("output") or "")
            rect = list(xw["rect"])
            bounds = list(xw["bounds"])
            if not out_name:
                out_name = _output_label(outputs, rect)
            minimized = bool(xw.get("minimized", False))
            maximized = bool(xw.get("maximized", False))
            if t is not None:
                st = t.get("states") or []
                if "minimized" in st:
                    minimized = True
                if "maximized" in st:
                    maximized = True
            fr_match = None
            # Match AT-SPI frame for app identity fallback if pid missing
            pid = int(xw.get("pid") or 0)
            app = xw.get("app") or ""
            if not app or app in ("unknown", "python3") or app.endswith(".py"):
                m = self._match_frame_to_toplevel(
                    {"title": xw.get("title"), "app_id": xw.get("className") or app}, frames, matched_frame_idx
                )
                if m is not None:
                    matched_frame_idx.add(m[0])
                    fr_match = m[1]
                    if not pid:
                        pid = int(fr_match.get("pid") or 0)
                    app = self._resolve_app_for_pid(pid, app) or app
            win = WindowInfo(
                id=int(xw["id"]),
                app=app or "unknown",
                title=xw.get("title") or "",
                pid=pid,
                className=xw.get("className") or "",
                rect=rect,
                bounds=bounds,
                minimized=minimized,
                maximized=maximized,
                foreground=False,
                visible=bool(xw.get("visible", True)),
                effect="allow",
                backend="x11",
                x11_id=int(xw["id"]),
                wl_id=wl_id,
                atspi_frame=fr_match["frame"] if fr_match else None,
                atspi_pid=pid,
            )
            if t is not None:
                win.className = win.className or str(t.get("app_id") or "")
            windows.append(win)

        # 2) Native Wayland toplevels not matched to X11 windows
        for t in toplevels:
            if int(t["id"]) in matched_wl_ids:
                continue
            if not include_hidden and not t.get("has_geometry"):
                continue
            x, y = int(t.get("x", 0)), int(t.get("y", 0))
            w, h = int(t.get("width", 0)), int(t.get("height", 0))
            if w < 20 or h < 20:
                if not include_hidden:
                    continue
            st = t.get("states") or []
            app_id = str(t.get("app_id") or "")
            frame_match = self._match_frame_to_toplevel(t, frames, matched_frame_idx)
            pid = 0
            app = ""
            fr = None
            if frame_match is not None:
                matched_frame_idx.add(frame_match[0])
                fr = frame_match[1]
                pid = int(fr.get("pid") or 0)
                app = self._resolve_app_for_pid(pid, app_id.lower())
            if not app:
                app = app_id.lower() or "unknown"
            out_name = str(t.get("output") or "")
            if not out_name:
                out_name = _output_label(outputs, [x, y, w, h])
            win = WindowInfo(
                id=int(t["id"]),
                app=app,
                title=str(t.get("title") or ""),
                pid=pid,
                className=app_id,
                rect=[x, y, w, h],
                bounds=[x, y, w, h],
                minimized="minimized" in st,
                maximized="maximized" in st,
                foreground=False,
                visible=True,
                effect="allow",
                backend="wayland",
                x11_id=0,
                wl_id=int(t["id"]),
                atspi_frame=fr["frame"] if fr else None,
                atspi_pid=pid,
            )
            windows.append(win)

        # 3) Fallback: AT-SPI frames when neither X11 nor Wayland windows exist
        if not windows and frames:
            for i, f in enumerate(frames):
                if not f.get("title"):
                    continue
                ext = self.atspi._frame_extents_screen(f["frame"]) or [0, 0, 0, 0]
                key = f"{f.get('pid')}:{f.get('app_name')}:{f.get('title')}"
                wid = self._atspi_ids.get(key)
                if wid is None:
                    wid = 2_000_000_000_000 + (abs(hash(key)) % 1_000_000_000)
                    self._atspi_ids[key] = wid
                pid = int(f.get("pid") or 0)
                app = self._resolve_app_for_pid(pid, (f.get("app_name") or "").lower())
                windows.append(
                    WindowInfo(
                        id=wid,
                        app=app or "unknown",
                        title=str(f.get("title") or ""),
                        pid=pid,
                        className=str(f.get("app_name") or ""),
                        rect=ext,
                        bounds=ext,
                        effect="allow",
                        backend="atspi",
                        atspi_frame=f["frame"],
                        atspi_pid=pid,
                    )
                )

        # Foreground determination
        fg_wid: int | None = None
        if wl_data and toplevels:
            active = None
            for t in toplevels:
                if "activated" in (t.get("states") or []):
                    active = t
                    break
            if active is not None:
                aid = int(active["id"])
                for w in windows:
                    if w.wl_id == aid:
                        fg_wid = w.id
                        break
                if fg_wid is None:
                    # Active toplevel was filtered out (e.g. tiny); ignore.
                    pass
        if fg_wid is None and self.x11.ready:
            fx = self.x11.foreground_window()
            if fx:
                for w in windows:
                    if w.x11_id == fx:
                        fg_wid = w.id
                        break
        for w in windows:
            w.foreground = fg_wid is not None and w.id == fg_wid

        # Attach output hints on a side map (not serialized)
        for w in windows:
            out_name = ""
            if w.wl_id:
                for t in toplevels:
                    if int(t["id"]) == w.wl_id:
                        out_name = str(t.get("output") or "")
                        break
            if not out_name:
                out_name = _output_label(outputs, w.rect)
            if not hasattr(w, "_output"):
                setattr(w, "_output", out_name)
        return windows

    def list_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        with self._lock:
            return self._build_windows(include_hidden=include_hidden)

    def foreground_window_info(self) -> WindowInfo | None:
        for w in self.list_windows(include_hidden=True):
            if w.foreground:
                return w
        return None

    def describe_window(
        self,
        wid: int,
        policy: PolicyService,
        approved: list[str] | None = None,
    ) -> WindowInfo | None:
        for w in self.list_windows(include_hidden=True):
            if w.id == wid:
                eff, rule = policy.evaluate(w.app, "observe", approved)
                w.effect = eff
                w.ruleReason = rule.reason if rule is not None else None
                return w
        return None

    def describe_raw(self, wid: int) -> WindowInfo | None:
        for w in self.list_windows(include_hidden=True):
            if w.id == wid:
                return w
        return None

    # --------------------------------------------------------------- actions
    def _output_rect_for_window(self, win: WindowInfo) -> list[int]:
        out_name = getattr(win, "_output", "")
        d = self._wl_list()
        outputs = d.get("outputs", []) if d else []
        r = _monitor_rect_for(outputs, out_name)
        if r:
            return r
        for m in self.monitors():
            b = m["bounds"]
            cx = win.bounds[0] + win.bounds[2] // 2
            cy = win.bounds[1] + win.bounds[3] // 2
            if b[0] <= cx < b[0] + b[2] and b[1] <= cy < b[1] + b[3]:
                return list(b)
        ms = self.monitors()
        return list(ms[0]["bounds"]) if ms else [0, 0, 1920, 1080]

    def _window_output_name(self, win: WindowInfo) -> str:
        d = self._wl_list()
        toplevels = d.get("toplevels", []) if d else []
        outputs = d.get("outputs", []) if d else []
        if win.wl_id:
            for t in toplevels:
                if int(t["id"]) == win.wl_id:
                    if t.get("output"):
                        return str(t["output"])
        return _output_label(outputs, win.bounds)

    def activate_window(self, win: WindowInfo, wait_ms: int = 500) -> bool:
        try:
            self.input.set_active_output_rect(self._output_rect_for_window(win))
        except Exception:
            pass
        d = self._wl_list()
        used_wl = False
        if win.wl_id and d is not None:
            if self.wl.action("activate", win.wl_id):
                used_wl = True
        if not used_wl and win.x11_id and self.x11.ready:
            self.x11.activate_window(win.x11_id)
        deadline = time.monotonic() + max(0.05, wait_ms / 1000.0)
        while True:
            info = self.describe_raw(win.id)
            if info is not None and info.foreground:
                try:
                    self.input.set_active_output_rect(self._output_rect_for_window(info))
                except Exception:
                    pass
                return True
            fg = self.foreground_window_info()
            if fg is not None and win.pid and fg.pid == win.pid:
                try:
                    self.input.set_active_output_rect(self._output_rect_for_window(fg))
                except Exception:
                    pass
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.025)
        # X11 fallback verification uses _NET_ACTIVE_WINDOW directly.
        if win.x11_id and self.x11.ready:
            fgx = self.x11.foreground_window()
            if fgx == win.x11_id:
                return True
            fg = self.foreground_window_info()
            if fg is not None and win.pid and fg.pid == win.pid:
                return True
        return False

    def activate_window_by_id(self, wid: int, wait_ms: int = 500) -> bool:
        win = self.describe_raw(wid)
        if win is None:
            return False
        return self.activate_window(win, wait_ms=wait_ms)

    def window_close(self, win: WindowInfo) -> bool:
        if win.wl_id and self._wl_list() is not None:
            self.wl.action("close", win.wl_id)
        elif win.x11_id and self.x11.ready:
            self.x11.close_window(win.x11_id)
        else:
            return False
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            if self.describe_raw(win.id) is None:
                return True
            # For X11 closing, window may vanish from X11 list
            if win.x11_id and self.x11.ready and not self.x11.exists(win.x11_id):
                return True
            time.sleep(0.04)
        return True

    def window_minimize(self, win: WindowInfo) -> bool:
        if win.wl_id and self._wl_list() is not None:
            return self.wl.action("minimize", win.wl_id)
        if win.x11_id and self.x11.ready:
            return self.x11.minimize_window(win.x11_id)
        return False

    def window_maximize(self, win: WindowInfo) -> bool:
        # Focus first best-effort, matching Windows behaviour (ignore failure).
        try:
            self.activate_window(win, wait_ms=250)
        except Exception:
            pass
        if win.wl_id and self._wl_list() is not None:
            return self.wl.action("maximize", win.wl_id)
        if win.x11_id and self.x11.ready:
            return self.x11.maximize_window(win.x11_id)
        return False

    def window_restore(self, win: WindowInfo) -> bool:
        ok = False
        if win.wl_id and self._wl_list() is not None:
            ok = self.wl.action("unmaximize", win.wl_id) or ok
            ok = self.wl.action("unminimize", win.wl_id) or ok
            self.wl.action("activate", win.wl_id)
        if win.x11_id and self.x11.ready:
            ok = self.x11.restore_window(win.x11_id) or ok
        return ok

    def _point_on_screen(self, x: int, y: int) -> bool:
        d = self._wl_list()
        outputs = d.get("outputs", []) if d else []
        if not outputs:
            vs = self.virtual_screen()
            return vs[0] <= x < vs[0] + vs[2] and vs[1] <= y < vs[1] + vs[3]
        for o in outputs:
            ox, oy, ow, oh = int(o["x"]), int(o["y"]), int(o["width"]), int(o["height"])
            if ox <= x < ox + ow and oy <= y < oy + oh:
                return True
        return False

    def _wait_bounds(self, wid: int, old: list[int], timeout: float = 0.6) -> list[int]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ww = self.describe_raw(wid)
            if ww is not None and list(ww.bounds) != old:
                time.sleep(0.06)
                ww2 = self.describe_raw(wid)
                return list(ww2.bounds) if ww2 is not None else list(ww.bounds)
            time.sleep(0.025)
        ww = self.describe_raw(wid)
        return list(ww.bounds) if ww is not None else old

    def _wayland_drag_titlebar(self, wid: int, b: list[int], dx: int, dy: int) -> list[int] | None:
        if dx == 0 and dy == 0:
            return b
        y_off = min(18, max(9, b[3] // 12))
        candidates = [
            (b[0] + b[2] // 2, b[1] + y_off),
            (b[0] + max(24, int(b[2] * 0.28)), b[1] + min(16, y_off)),
            (b[0] + max(24, int(b[2] * 0.72)), b[1] + min(16, y_off)),
        ]
        for sx, sy in candidates:
            if not self._point_on_screen(sx, sy) or not self._point_on_screen(sx + dx, sy + dy):
                continue
            self.input.set_target_backend("wayland")
            self.input.drag(int(sx), int(sy), int(sx + dx), int(sy + dy), "left", 320)
            nb = self._wait_bounds(wid, b)
            if nb != b:
                return nb
        return None

    def _wayland_drag_corner(self, wid: int, b: list[int], dx: int, dy: int) -> list[int] | None:
        if dx == 0 and dy == 0:
            return b
        # COSMIC exposes an invisible resize border just outside the visible
        # frame; offset 2px hit it for both GTK3 and GTK4 CSD windows. Fall
        # back to offset 0 when the window touches a screen edge.
        for off in (2, 0):
            ax = b[0] + b[2] + off
            ay = b[1] + b[3] + off
            if not self._point_on_screen(ax, ay) or not self._point_on_screen(ax + dx, ay + dy):
                continue
            self.input.set_target_backend("wayland")
            self.input.drag(int(ax), int(ay), int(ax + dx), int(ay + dy), "left", 320)
            nb = self._wait_bounds(wid, b)
            if nb != b:
                return nb
        return None

    def window_move_resize(self, win: WindowInfo, x: int, y: int, w: int, h: int) -> bool:
        if win.x11_id and self.x11.ready:
            return self.x11.move_resize(win.x11_id, x, y, w, h)
        if not win.wl_id:
            raise CuaError("WINDOW_MOVE_FAILED", "The window does not support moving or resizing.")
        cur = self.describe_raw(win.id)
        if cur is None:
            raise CuaError("WINDOW_CLOSED", "The target window closed.")
        if not self.activate_window(cur, 450):
            raise CuaError("WINDOW_MOVE_FAILED", f"Could not bring {cur.app} to the foreground for moving/resizing.")
        self.input.set_target_backend("wayland")
        # 1) Move via titlebar drag (repeat for residual correction).
        b = list((self.describe_raw(win.id) or cur).bounds)
        moved_any = False
        for _attempt in range(3):
            cw = self.describe_raw(win.id)
            if cw is None:
                raise CuaError("WINDOW_CLOSED", "The target window closed.")
            b = list(cw.bounds)
            dx, dy = int(x) - b[0], int(y) - b[1]
            if abs(dx) <= 1 and abs(dy) <= 1:
                break
            nb = self._wayland_drag_titlebar(win.id, b, dx, dy)
            if nb is None or nb == b:
                if not moved_any:
                    raise CuaError(
                        "WINDOW_MOVE_FAILED",
                        "Could not move the native Wayland window via titlebar drag (no draggable decoration or target off-screen).",
                    )
                break
            moved_any = True
        # 2) Resize via bottom-right corner drag.
        resized_any = False
        for _attempt in range(3):
            cw = self.describe_raw(win.id)
            if cw is None:
                raise CuaError("WINDOW_CLOSED", "The target window closed.")
            b = list(cw.bounds)
            dx = (int(x) + int(w)) - (b[0] + b[2])
            dy = (int(y) + int(h)) - (b[1] + b[3])
            if abs(dx) <= 1 and abs(dy) <= 1:
                break
            nb = self._wayland_drag_corner(win.id, b, dx, dy)
            if nb is None or nb == b:
                if not resized_any and (abs(dx) > 1 or abs(dy) > 1):
                    raise CuaError(
                        "WINDOW_MOVE_FAILED",
                        "Could not resize the native Wayland window via corner drag (app minimum size or target off-screen).",
                    )
                break
            resized_any = True
            # If an axis was asked to shrink but did not move at all, the app
            # likely enforces a minimum size; don't waste more drag attempts.
            if (
                (dx < -1 and nb[2] == b[2])
                or (dy < -1 and nb[3] == b[3])
                or (dx < -1 and int(w) < b[2] and nb[2] > int(w))
                or (dy < -1 and int(h) < b[3] and nb[3] > int(h))
            ):
                break
        final = self.describe_raw(win.id)
        if final is None:
            raise CuaError("WINDOW_CLOSED", "The target window closed.")
        return True

    # --------------------------------------------------------------- capture
    def _scale_image_to(self, img: Image, tw: int, th: int) -> Image:
        if img.width == tw and img.height == th:
            return img
        out_buf = bytearray(tw * th * 4)
        out_surf = cairo.ImageSurface.create_for_data(out_buf, cairo.FORMAT_RGB24, tw, th, tw * 4)
        src_buf = bytearray(img.data)
        src_surf = cairo.ImageSurface.create_for_data(src_buf, cairo.FORMAT_RGB24, img.width, img.height, img.width * 4)
        cr = cairo.Context(out_surf)
        cr.save()
        cr.scale(tw / img.width, th / img.height)
        cr.set_source_surface(src_surf, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint()
        cr.restore()
        out_surf.flush()
        return Image(bytes(out_buf), tw, th)

    def _capture_via_wl_outputs(self, region: list[int]) -> Image:
        d = self._wl_list()
        if not d:
            raise CuaError("CAPTURE_FAILED", "Wayland capture is unavailable.")
        rx, ry, rw, rh = region
        if rw < 1 or rh < 1:
            raise CuaError("BAD_REGION", "Requested capture region is empty.")
        canvas = bytearray(rw * rh * 4)
        covered = False
        outputs = d.get("outputs", [])
        for o in outputs:
            ox, oy, ow, oh = int(o["x"]), int(o["y"]), int(o["width"]), int(o["height"])
            inter = rect_intersect([ox, oy, ow, oh], region)
            if inter[2] <= 0 or inter[3] <= 0:
                continue
            tmp = os.path.join(paths.tmp_dir(), f"cap-{os.getpid()}-{time.monotonic_ns()}.raw")
            try:
                info = self.wl.capture_output(str(o["name"]), tmp)
                if not info:
                    continue
                with open(tmp, "rb") as f:
                    raw = f.read()
                img = Image(
                    bgra_from_raw(raw, int(info["width"]), int(info["height"]), int(info["stride"]), str(info["format"])),
                    int(info["width"]),
                    int(info["height"]),
                )
                # Map buffer pixels into logical output geometry.
                if img.width != ow or img.height != oh:
                    img = self._scale_image_to(img, ow, oh)
                # Copy intersection rows into canvas.
                for y in range(inter[1], inter[1] + inter[3]):
                    src_row = ((y - oy) * img.width + (inter[0] - ox)) * 4
                    dst_row = ((y - ry) * rw + (inter[0] - rx)) * 4
                    canvas[dst_row : dst_row + inter[2] * 4] = img.data[src_row : src_row + inter[2] * 4]
                covered = True
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        if not covered:
            raise CuaError("CAPTURE_FAILED", "No outputs intersect the capture region.")
        # If some areas are not covered by outputs, canvas stays opaque black.
        return Image(bytes(canvas), rw, rh)

    def capture_window(self, win: WindowInfo) -> tuple[Image, list[int], str]:
        # Refresh geometry/flags for the window.
        cur = self.describe_raw(win.id) or win
        bounds = list(cur.bounds)
        vs = self.virtual_screen()
        preview = rect_intersect(bounds, vs)
        if bounds[2] < 2 or bounds[3] < 2 or preview[2] < 2 or preview[3] < 2:
            raise CuaError("WINDOW_OFFSCREEN", f"Window frame {bounds} is not visible on screen.")
        if cur.minimized:
            raise CuaError("WINDOW_MINIMIZED", "Window is minimized; restore it or observe AX only.")
        # 1) X11 direct window capture (fast, independent of occlusion).
        if cur.backend == "x11" and cur.x11_id and self.x11.ready:
            try:
                img = self.x11.capture_window(cur.x11_id)
                if img.width >= 2 and img.height >= 2:
                    region = [int(bounds[0]), int(bounds[1]), int(img.width), int(img.height)]
                    return img, region, "screen" if cur.foreground else "printwindow"
            except Exception as exc:
                log(f"x11 capture failed: {exc}")
        # 2) Wayland toplevel capture.
        d = self._wl_list()
        if cur.wl_id and d is not None:
            tmp = os.path.join(paths.tmp_dir(), f"capw-{os.getpid()}-{time.monotonic_ns()}.raw")
            try:
                info = self.wl.capture_toplevel(cur.wl_id, tmp)
                if info:
                    with open(tmp, "rb") as f:
                        raw = f.read()
                    img = Image(
                        bgra_from_raw(raw, int(info["width"]), int(info["height"]), int(info["stride"]), str(info["format"])),
                        int(info["width"]),
                        int(info["height"]),
                    )
                    if not is_nearly_uniform(img):
                        region = [int(bounds[0]), int(bounds[1]), int(img.width), int(img.height)]
                        return img, region, "screen" if cur.foreground else "printwindow"
            except Exception as exc:
                log(f"wayland toplevel capture failed: {exc}")
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        # 3) Screen-crop fallback.
        if d is not None:
            try:
                img = self._capture_via_wl_outputs(preview)
                return img, preview, "screen" if cur.foreground else "screen-fallback"
            except Exception as exc:
                log(f"wayland screen crop failed: {exc}")
        if self.x11.ready:
            try:
                img = self.x11.capture_root(preview[0], preview[1], preview[2], preview[3])
                return img, preview, "screen" if cur.foreground else "screen-fallback"
            except Exception as exc:
                log(f"x11 screen crop failed: {exc}")
        raise CuaError("CAPTURE_FAILED", "No working screen capture method is available.")

    # --------------------------------------------------------- atspi fallback
    def _atspi_click_center(self, el: ElementInfo) -> bool:
        nat = el.native or {}
        win_id = int(nat.get("win_id", 0))
        if win_id:
            win = self.describe_raw(win_id)
            if win is not None:
                self.activate_window(win, wait_ms=500)
        x, y, w, h = el.rect
        if w < 2 or h < 2:
            return False
        cx = int(x + w // 2)
        cy = int(y + h // 2)
        try:
            self.input.click_at(cx, cy, "left", 1)
            return True
        except Exception:
            return False


ws = WindowSystem()
