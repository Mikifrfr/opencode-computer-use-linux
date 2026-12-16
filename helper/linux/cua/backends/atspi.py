"""AT-SPI2 accessibility backend (semantic tree + pattern operations).

Uses PyGObject's Atspi typelib.  AT-SPI works for native Wayland and X11/XWayland
applications that expose accessibility bridges (GTK, Qt, Electron/Chromium with
accessibility enabled, Firefox, etc.).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from ..models import ElementInfo
from ..sensitive import redact
from ..util import CuaError, log, rect_inflate, rect_intersect, rect_intersects

try:
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib
except Exception as _exc:  # pragma: no cover
    Atspi = None  # type: ignore
    GLib = None  # type: ignore
    _ATSPI_IMPORT_ERROR = str(_exc)
else:
    _ATSPI_IMPORT_ERROR = ""

ROLE_MAP = {
    "push button": "button",
    "button": "button",
    "toggle button": "button",
    "check box": "checkbox",
    "check menu item": "menuitem",
    "radio button": "radiobutton",
    "radio menu item": "menuitem",
    "combo box": "combobox",
    "list item": "listitem",
    "list": "list",
    "list box": "list",
    "menu": "menu",
    "menu item": "menuitem",
    "menu bar": "menubar",
    "tool bar": "toolbar",
    "tab": "tab",
    "page tab": "tab",
    "page tab list": "tab",
    "tab list": "tab",
    "frame": "window",
    "window": "window",
    "dialog": "window",
    "alert": "window",
    "file chooser": "window",
    "color chooser": "window",
    "font chooser": "window",
    "internal frame": "window",
    "notification": "window",
    "panel": "pane",
    "filler": "pane",
    "scroll pane": "pane",
    "viewport": "pane",
    "root pane": "pane",
    "layered pane": "pane",
    "split pane": "pane",
    "option pane": "pane",
    "drawing area": "pane",
    "embedded": "pane",
    "grouping": "group",
    "group": "group",
    "section": "group",
    "form": "group",
    "landmark": "group",
    "tree": "tree",
    "tree item": "treeitem",
    "table": "table",
    "tree table": "table",
    "table cell": "custom",
    "column header": "header",
    "row header": "header",
    "slider": "slider",
    "spin button": "spinner",
    "progress bar": "progressbar",
    "separator": "separator",
    "scroll bar": "scrollbar",
    "image": "image",
    "icon": "image",
    "canvas": "image",
    "link": "hyperlink",
    "hyperlink": "hyperlink",
    "status bar": "statusbar",
    "statusbar": "statusbar",
    "tool tip": "tooltip",
    "label": "text",
    "heading": "text",
    "paragraph": "text",
    "static": "text",
    "caption": "text",
    "math": "text",
    "mathml": "text",
    "comment": "text",
    "autotext": "text",
    "article": "document",
    "document web": "document",
    "document frame": "document",
    "document": "document",
    "terminal": "document",
    "entry": "edit",
    "password text": "edit",
    "text": "text",
}

FOCUS_RANK = {
    "window": 50, "titlebar": 50, "menubar": 45, "pane": 40, "group": 35,
    "custom": 35, "toolbar": 30, "menu": 25, "text": 15,
}


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


class AtspiService:
    def __init__(self) -> None:
        self._available = False
        self._checked = False
        self._click_center_cb: Callable[[ElementInfo], bool] | None = None
        self._activate_window_cb: Callable[[int], bool] | None = None

    @property
    def available(self) -> bool:
        if not self._checked:
            self._checked = True
            if Atspi is None:
                self._available = False
            else:
                try:
                    d = Atspi.get_desktop(0)
                    self._available = d is not None
                except Exception:
                    self._available = False
        return self._available

    def set_fallback_callbacks(self, click_center, activate_window) -> None:
        self._click_center_cb = click_center
        self._activate_window_cb = activate_window

    # ------------------------------------------------------------- app/frames
    def apps(self) -> list[Any]:
        if not self.available:
            return []
        try:
            d = Atspi.get_desktop(0)
            n = d.get_child_count()
            out = []
            for i in range(n):
                a = _safe(lambda i=i: d.get_child_at_index(i))
                if a is not None:
                    out.append(a)
            return out
        except Exception:
            return []

    def list_frames(self) -> list[dict[str, Any]]:
        """Return a flat list of AT-SPI top-level frame descriptors."""
        out: list[dict[str, Any]] = []
        if not self.available:
            return out
        for app in self.apps():
            pid = _safe(lambda: app.get_process_id(), 0) or 0
            app_name = _safe(lambda: app.get_name(), "") or ""
            n = _safe(lambda: app.get_child_count(), 0) or 0
            for i in range(min(n, 64)):
                fr = _safe(lambda: app.get_child_at_index(i))
                if fr is None:
                    continue
                role_raw = _safe(lambda: fr.get_role_name(), "") or ""
                if role_raw not in ("frame", "window", "dialog", "alert", "file chooser", "terminal", "document web", "panel"):
                    # Some apps put a panel around frames; still keep frame-like nodes.
                    if role_raw not in ("frame", "dialog", "window"):
                        continue
                title = _safe(lambda: fr.get_name(), "") or ""
                if role_raw == "panel" and not title:
                    continue
                out.append({"app": app, "frame": fr, "pid": pid, "app_name": app_name, "title": title, "role_raw": role_raw})
        return out

    def _frame_extents_screen(self, frame: Any) -> list[int] | None:
        try:
            e = Atspi.Component.get_extents(frame, Atspi.CoordType.SCREEN)
            return [int(e.x), int(e.y), int(e.width), int(e.height)]
        except Exception:
            return None

    def find_frame_for_window(self, win: Any) -> Any | None:
        if not self.available:
            return None
        title = (win.title or "").strip()
        pid = int(win.pid or 0)
        frames = self.list_frames()
        cands = []
        for f in frames:
            score = 0
            if title and f["title"].strip() == title:
                score += 100
            elif title and (title in f["title"] or f["title"] in title):
                score += 40
            if pid and f["pid"] == pid:
                score += 80
            if win.app:
                an = (f["app_name"] or "").lower()
                if win.app.lower() == an or win.app.lower() in an or an in win.app.lower():
                    score += 20
            if score > 0:
                cands.append((score, f))
        if not cands:
            # Last resort: match frame screen extents against window bounds.
            wx, wy, ww, wh = win.bounds
            for f in frames:
                ext = self._frame_extents_screen(f["frame"])
                if ext and abs(ext[2] - ww) <= 4 and abs(ext[3] - wh) <= 8 and ext[0] == wx and abs(ext[1] - wy) <= 40:
                    cands.append((10, f))
        if not cands:
            return None
        cands.sort(key=lambda t: -t[0])
        return cands[0][1]["frame"]

    # -------------------------------------------------------------- tree walk
    def _timeout_call(self, fn: Callable[[], Any], timeout_s: float, code: str, message: str) -> Any:
        result: dict[str, Any] = {}
        done = threading.Event()

        def runner():
            try:
                result["value"] = fn()
            except Exception as exc:
                result["error"] = exc
            finally:
                done.set()

        t = threading.Thread(target=runner, daemon=True, name="cua-atspi")
        t.start()
        if not done.wait(timeout_s):
            raise CuaError(code, message)
        if "error" in result:
            exc = result["error"]
            if isinstance(exc, CuaError):
                raise exc
            raise exc
        return result.get("value")

    def get_tree(
        self,
        win: Any,
        max_elements: int,
        text_limit: int,
        scope: list[int] | None,
        redact_secrets: bool,
        redact_emails: bool,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        if not self.available:
            return {"elements": [], "truncated": False, "total_seen": 0, "error": "UIA_UNAVAILABLE", "traversal_ms": 0}
        frame = getattr(win, "atspi_frame", None) or self.find_frame_for_window(win)
        if frame is None:
            return {
                "elements": [],
                "truncated": False,
                "total_seen": 0,
                "error": "UIA_UNAVAILABLE: AT-SPI frame not found for window",
                "traversal_ms": int(round((time.monotonic() - t0) * 1000)),
            }
        try:
            snap = self._timeout_call(
                lambda: self._build_tree(win, frame, max_elements, text_limit, scope, redact_secrets, redact_emails),
                5.0,
                "UIA_TIMEOUT",
                "AT-SPI provider did not respond within 5000ms.",
            )
        except CuaError as exc:
            return {
                "elements": [],
                "truncated": False,
                "total_seen": 0,
                "error": f"{exc.code}: {exc.message}",
                "traversal_ms": int(round((time.monotonic() - t0) * 1000)),
            }
        except Exception as exc:
            return {
                "elements": [],
                "truncated": False,
                "total_seen": 0,
                "error": f"UIA_ERROR: AT-SPI error: {exc}",
                "traversal_ms": int(round((time.monotonic() - t0) * 1000)),
            }
        snap["traversal_ms"] = int(round((time.monotonic() - t0) * 1000))
        return snap

    def _extents_window(self, acc: Any, win: Any, shadow: tuple[int, int] = (0, 0)) -> list[int]:
        # Preferred: window-relative extents + window origin (Wayland has no
        # reliable global AT-SPI coordinates). Some toolkits (GTK3 CSD) include
        # invisible shadow margins in their accessible frame; subtract the
        # detected margin so element rectangles align with captured pixels.
        wx, wy = int(win.bounds[0]), int(win.bounds[1])
        mx, my = shadow
        e = None
        try:
            e = Atspi.Component.get_extents(acc, Atspi.CoordType.WINDOW)
        except Exception:
            e = None
        if e is not None and (e.width > 0 or e.height > 0):
            x = wx + int(round(e.x)) - mx
            y = wy + int(round(e.y)) - my
            w = max(0, int(round(e.width)))
            h = max(0, int(round(e.height)))
            return [x, y, w, h]
        try:
            e = Atspi.Component.get_extents(acc, Atspi.CoordType.SCREEN)
            return [int(round(e.x)), int(round(e.y)), max(0, int(round(e.width))), max(0, int(round(e.height)))]
        except Exception:
            return [0, 0, 0, 0]

    def _build_tree(
        self,
        win: Any,
        frame: Any,
        max_elements: int,
        text_limit: int,
        scope: list[int] | None,
        redact_secrets: bool,
        redact_emails: bool,
    ) -> dict[str, Any]:
        expanded_scope = rect_inflate(scope, 8, 8) if scope else None
        collected: list[ElementInfo] = []
        visited = 0
        seen_nodes = 0
        max_nodes = 2500
        # Detect CSD shadow/border delta between the AT-SPI frame extents and
        # the compositor window geometry.
        shadow = (0, 0)
        try:
            fe = Atspi.Component.get_extents(frame, Atspi.CoordType.WINDOW)
            fw, fh = int(round(fe.width)), int(round(fe.height))
            ww, wh = int(win.bounds[2]), int(win.bounds[3])
            dx = (fw - ww) // 2
            dy = (fh - wh) // 2
            if 0 < dx <= 200 and 0 < dy <= 200:
                shadow = (dx, dy)
            elif dx > 0 or dy > 0:
                shadow = (max(0, dx), max(0, dy))
        except Exception:
            shadow = (0, 0)

        def visit(acc: Any, idx: int, is_root: bool, depth: int, parent_acc: Any, parent_idx: int):
            nonlocal visited, seen_nodes
            if depth > 40 or seen_nodes > max_nodes:
                return
            role_raw = _safe(lambda: acc.get_role_name(), "") or ""
            if role_raw == "redundant object":
                # Skip node but traverse children.
                n = _safe(lambda: acc.get_child_count(), 0) or 0
                for i in range(min(n, 256)):
                    ch = _safe(lambda i=i: acc.get_child_at_index(i))
                    if ch is not None:
                        visit(ch, i, False, depth + 1, acc, i)
                return
            visited += 1
            try:
                info = self._read_element(
                    acc, role_raw, is_root, win, text_limit, redact_secrets, redact_emails, parent_acc, parent_idx, idx, shadow
                )
            except Exception:
                info = None
            accept = True
            if info is not None:
                x, y, w, h = info.rect
                if (not is_root and (x < -20000 or y < -20000)):
                    accept = False
                elif (not is_root and info.offscreen and not info.focused):
                    accept = False
                elif expanded_scope is not None and not is_root and w > 0 and h > 0:
                    if not rect_intersects(info.rect, expanded_scope):
                        accept = False
                if accept:
                    collected.append(info)
            # Recurse depth-first in provider order.
            n = _safe(lambda: acc.get_child_count(), 0) or 0
            for i in range(min(n, 256)):
                ch = _safe(lambda i=i: acc.get_child_at_index(i))
                if ch is None:
                    continue
                seen_nodes += 1
                if seen_nodes > max_nodes:
                    break
                visit(ch, i, False, depth + 1, acc, i)

        visit(frame, 0, True, 0, None, -1)
        # Focus normalization: keep only the most specific focused element.
        focused = [e for e in collected if e.focused]
        primary = None
        if focused:
            focused.sort(key=lambda e: (FOCUS_RANK.get(e.role, 0), max(1, e.rect[2]) * max(1, e.rect[3])))
            primary = focused[0]
        for e in collected:
            if e is primary:
                e.focused = True
                if "focused" not in e.states:
                    e.states.append("focused")
                    self._sort_states(e)
            else:
                e.focused = False
                if "focused" in e.states:
                    e.states.remove("focused")

        truncated = False
        total_seen = visited
        if len(collected) > max_elements:
            truncated = True
            def score(item):
                i, e = item
                s = 0
                if e.focused:
                    s += 100
                if e.actions:
                    s += 50
                if e.value:
                    s += 20
                if e.name:
                    s += 10
                ro = ((max(0, e.rect[1]) << 32) | (max(0, e.rect[0]) & 0xFFFFFFFF))
                return (-s, ro, i)
            indexed = list(enumerate(collected))
            indexed.sort(key=score)
            kept = indexed[:max_elements]
            kept.sort(key=lambda it: (((max(0, it[1].rect[1]) << 32) | (max(0, it[1].rect[0]) & 0xFFFFFFFF)), it[0]))
            collected = [e for _, e in kept]
        return {
            "elements": collected,
            "truncated": truncated,
            "total_seen": total_seen,
            "error": None,
        }

    @staticmethod
    def _sort_states(e: ElementInfo) -> None:
        order = {
            "checked": 0, "unchecked": 0, "indeterminate": 0, "selected": 1,
            "expanded": 2, "collapsed": 2, "partial": 2, "disabled": 3,
            "focused": 4, "password": 5, "readonly": 6,
        }
        e.states.sort(key=lambda s: order.get(s, 99))

    def _read_element(
        self,
        acc: Any,
        role_raw: str,
        is_root: bool,
        win: Any,
        text_limit: int,
        redact_secrets: bool,
        redact_emails: bool,
        parent_acc: Any,
        parent_idx: int,
        idx: int,
        shadow: tuple[int, int] = (0, 0),
    ) -> ElementInfo | None:
        ifaces = _safe(lambda: list(acc.get_interfaces()), []) or []
        state_set = _safe(lambda: acc.get_state_set(), None)
        state_names: set[str] = set()
        if state_set is not None:
            try:
                for s in state_set.get_states():
                    nick = _safe(lambda s=s: s.value_nick, None)
                    if nick:
                        state_names.add(str(nick))
                    else:
                        state_names.add(str(s))
            except Exception:
                pass
        raw_lower = (role_raw or "").strip().lower()
        role = ROLE_MAP.get(raw_lower)
        if role is None:
            if raw_lower in ("", "unknown", "invalid"):
                role = "custom"
            else:
                role = raw_lower.replace(" ", "")
        if raw_lower in ("text", "entry"):
            if "EditableText" in ifaces or "editable" in state_names or raw_lower == "entry":
                role = "edit"
            else:
                role = "text"
        if raw_lower == "password text":
            role = "edit"
        if raw_lower in ("document text", "document frame") and "EditableText" in ifaces:
            role = "document"

        name = _safe(lambda: acc.get_name(), "") or ""
        rect = self._extents_window(acc, win, shadow)
        if is_root:
            rect = [int(win.bounds[0]), int(win.bounds[1]), int(win.bounds[2]), int(win.bounds[3])]

        is_password = raw_lower == "password text" or ("password" in state_names and role == "edit")
        focused = "focused" in state_names
        showing = ("showing" in state_names) or ("visible" in state_names)
        offscreen = not showing
        if not is_root and (rect[2] <= 0 or rect[3] <= 0 or (rect[0] <= -1 and rect[1] <= -1)):
            offscreen = True
        if is_root:
            offscreen = False
        enabled = ("sensitive" in state_names) or ("enabled" in state_names)
        if not state_names:
            enabled = True
        checkable = (
            "checkable" in state_names
            or role == "checkbox"
            or role == "radiobutton"
            or raw_lower in ("check box", "radio button", "toggle button")
        )
        checked = "checked" in state_names
        if "indeterminate" in state_names or "mixed" in state_names:
            check_state = "indeterminate"
        elif checkable:
            check_state = "checked" if checked else "unchecked"
        else:
            check_state = None
        selected_state = "selected" in state_names
        expandable = "expandable" in state_names
        expanded_state = "expanded" in state_names
        has_value_iface = "Value" in ifaces
        has_editable = "EditableText" in ifaces
        has_text = "Text" in ifaces
        read_only = ("read-only" in state_names) or (role in ("text", "label") and not has_editable)

        # Value extraction
        value = ""
        if is_password:
            value = "\u2022\u2022\u2022\u2022\u2022\u2022"
        elif text_limit > 0:
            if role == "spinner" and has_value_iface:
                try:
                    v = Atspi.Value.get_current_value(acc)
                    if isinstance(v, float) and v.is_integer():
                        value = str(int(v))
                    else:
                        value = str(v)
                except Exception:
                    value = ""
            elif role in ("edit", "document") and has_text:
                try:
                    t = Atspi.Text.get_text(acc, 0, -1)
                    if t is None:
                        t = ""
                    value = str(t).replace("\r", "")
                except Exception:
                    value = ""
            elif role == "combobox" and has_text:
                try:
                    value = str(Atspi.Text.get_text(acc, 0, -1) or "")
                except Exception:
                    value = ""
            if len(value) > text_limit:
                value = value[:text_limit] + "\u2026"
        # For editable fields without EditableText/Value pattern (e.g. plain
        # text labels), don't invent values.
        if role == "edit" and not has_editable and not has_value_iface and not is_password:
            # Some toolkits expose edit via Text only; keep value, but no set_value.
            pass

        action_names: list[str] = []
        if "Action" in ifaces:
            n = _safe(lambda: Atspi.Action.get_n_actions(acc), 0) or 0
            for i in range(min(int(n), 16)):
                an = _safe(lambda i=i: Atspi.Action.get_action_name(acc, i), "") or ""
                if an:
                    action_names.append(str(an))

        actions: list[str] = []
        has_invoke = False
        has_toggle = False
        has_select = False
        has_expand = False
        has_set_value = False
        has_focus = False

        if role == "checkbox" or (checkable and role in ("button", "menuitem", "checkbox")):
            has_toggle = True
        if role in ("radiobutton", "listitem", "tab", "treeitem", "option"):
            has_select = True
        if role in ("button", "hyperlink", "link", "menuitem"):
            has_invoke = True
        elif action_names and role in ("treeitem", "listitem", "tab", "option") and not has_select:
            has_invoke = True
        elif action_names and role in ("custom", "pane", "image", "group", "slider", "spinner"):
            has_invoke = True
        if role == "combobox":
            if checkable and "menu" in raw_lower:
                pass
            has_expand = True
        if expandable and role in ("combobox", "treeitem", "menuitem", "button", "listitem"):
            has_expand = True
        if action_names:
            low = [a.lower() for a in action_names]
            if any("expand" in a or "collapse" in a for a in low) and role in ("combobox", "treeitem", "menuitem", "button"):
                has_expand = True
        # Expand/collapse availability is reported via "expand" action even when
        # currently expanded (matching Windows UIA ExpandCollapsePattern).
        if role in ("combobox",) and not expandable:
            has_expand = True
        if not is_password:
            if has_editable:
                has_set_value = True
            elif has_value_iface and not read_only:
                has_set_value = True
        if "focusable" in state_names or ("grab focus" in [a.lower() for a in action_names]):
            has_focus = True
        if role == "window":
            has_invoke = False
            has_toggle = False
            has_select = False
            has_expand = False
            has_set_value = False
            has_focus = False
        if is_root and role == "window":
            pass
        if rect[2] > 0 and rect[3] > 0:
            pass
        for flag, name_ in (
            (has_invoke, "invoke"),
            (has_toggle, "toggle"),
            (has_select, "select"),
            (has_expand, "expand"),
            (has_set_value, "set_value"),
            (False, "scroll_into_view"),
            (False, "scroll"),
            (has_focus, "focus"),
            (False, "window"),
            (rect[2] > 0 and rect[3] > 0, "click"),
        ):
            if flag:
                actions.append(name_)
        preferred = actions[0] if actions else ""

        states: list[str] = []
        if check_state:
            states.append(check_state)
        if selected_state:
            states.append("selected")
        if expandable:
            states.append("expanded" if expanded_state else "collapsed")
        if not enabled:
            states.append("disabled")
        if focused:
            states.append("focused")
        if is_password:
            states.append("password")
        if read_only and (has_value_iface or has_editable) and role in ("edit", "spinner", "document") and not is_password:
            states.append("readonly")

        # Anonymous non-root drop
        has_name = len(name) > 0
        has_text_val = len(value) > 0
        if not is_root and not has_name and not has_text_val and not focused:
            return None

        was_redacted = False
        if redact_secrets:
            n2 = redact(name, redact_emails) or ""
            v2 = value if is_password else (redact(value, redact_emails) or "")
            if n2 != name or v2 != value:
                was_redacted = True
            name, value = n2, v2
        if len(name) > 300:
            name = name[:300] + "\u2026"
        redacted = bool(is_password or was_redacted)

        path = ""
        try:
            path = acc.path or ""
        except Exception:
            path = ""
        if not path:
            path = f"{idx}:{raw_lower}:{name[:40]}:{rect[0]},{rect[1]}"
        pid = int(getattr(win, "pid", 0) or 0)
        runtime_key = f"atspi:{pid}:{path}"

        info = ElementInfo(
            role=role,
            name=name,
            value=value,
            automation_id="",
            class_name="",
            rect=[int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])],
            enabled=enabled,
            offscreen=offscreen,
            focused=focused,
            password=is_password,
            read_only=read_only,
            redacted=redacted,
            actions=actions,
            states=states,
            pattern=preferred,
            runtime_key=runtime_key,
            native={
                "acc": acc,
                "win_id": int(win.id),
                "role_raw": raw_lower,
                "ifaces": ifaces,
                "action_names": action_names,
                "checkable": checkable,
                "parent": parent_acc,
                "parent_idx": parent_idx,
                "child_idx": idx,
                "has_value": has_value_iface,
                "has_editable": has_editable,
                "has_text": has_text,
            },
        )
        self._sort_states(info)
        return info

    # ------------------------------------------------------- pattern operations
    def _acc(self, el: ElementInfo) -> Any:
        if not el.native or not el.native.get("acc"):
            raise CuaError("ELEMENT_GONE", "Element no longer has a live accessibility reference.")
        return el.native["acc"]

    def _do_action(self, el: ElementInfo, preferred_names: tuple[str, ...]) -> bool:
        acc = self._acc(el)
        names = [str(a) for a in (el.native.get("action_names") or [])]
        if not names:
            return False
        idx = -1
        low = [n.lower() for n in names]
        for pref in preferred_names:
            for i, n in enumerate(low):
                if pref in n:
                    idx = i
                    break
            if idx >= 0:
                break
        if idx < 0:
            idx = 0
        try:
            ok = Atspi.Action.do_action(acc, idx)
            return bool(ok)
        except Exception as exc:
            msg = str(exc)
            if "not available" in msg.lower() or "does not exist" in msg.lower() or "invalid" in msg.lower():
                raise CuaError("ELEMENT_GONE", f"UI element is no longer available: {msg}")
            raise CuaError("UIA_ERROR", f"AT-SPI error: {msg}")

    def invoke(self, el: ElementInfo) -> None:
        acc = self._acc(el)
        names = [str(a) for a in (el.native.get("action_names") or [])]
        if not names:
            raise CuaError("UIA_ERROR", "Element has no AT-SPI actions.")
        idx = 0
        for pref in ("click", "press", "activate", "invoke", "jump", "open", "toggle"):
            for i, n in enumerate(names):
                if pref in n.lower():
                    idx = i
                    break
            else:
                continue
            break

        def call():
            return Atspi.Action.do_action(acc, idx)

        try:
            # 800ms matches UIA invoke timeout semantics.
            self._timeout_call(call, 0.8, "UIA_TIMEOUT", "UI Automation provider did not respond within 800ms.")
        except CuaError:
            raise
        except Exception as exc:
            raise CuaError("UIA_ERROR", f"AT-SPI error: {exc}")

    def set_value(self, el: ElementInfo, text: str) -> None:
        acc = self._acc(el)
        if el.read_only:
            raise CuaError("READ_ONLY", "Element is read-only.")
        nat = el.native or {}
        # Spinner: prefer the Value interface (EditableText alone may not commit).
        if el.role == "spinner" and nat.get("has_value"):
            try:
                v = float(text.strip()) if text.strip() else 0.0
                Atspi.Value.set_current_value(acc, v)
                return
            except Exception:
                pass
        if nat.get("has_editable"):
            try:
                ok = Atspi.EditableText.set_text_contents(acc, text)
                if ok:
                    return
            except Exception:
                pass
        if nat.get("has_value"):
            try:
                v = float(text.strip()) if text.strip() else 0.0
                Atspi.Value.set_current_value(acc, v)
                return
            except Exception:
                pass
            raise CuaError("UIA_ERROR", "AT-SPI Value.SetCurrentValue failed.")
        raise CuaError("UIA_ERROR", "Element does not support setting a value.")

    def _fallback_click(self, el: ElementInfo) -> bool:
        if self._click_center_cb is None:
            return False
        try:
            return bool(self._click_center_cb(el))
        except Exception:
            return False

    def toggle(self, el: ElementInfo) -> None:
        if el.native and el.native.get("action_names"):
            try:
                if el.native.get("checkable") or el.native.get("role_raw") == "check box":
                    if self._do_action(el, ("toggle", "click", "press", "activate", "check")):
                        return
                elif self._do_action(el, ("press", "click", "activate", "toggle", "check")):
                    return
            except CuaError:
                raise
            except Exception:
                pass
        # Synthesize toggle via clicking the element center.
        if not self._fallback_click(el):
            raise CuaError("UIA_ERROR", "Element does not support toggling.")

    def select(self, el: ElementInfo) -> None:
        nat = el.native or {}
        parent = nat.get("parent")
        child_idx = nat.get("child_idx", -1)
        if parent is not None and child_idx is not None and child_idx >= 0:
            try:
                ifaces = _safe(lambda: list(parent.get_interfaces()), []) or []
                if "Selection" in ifaces:
                    if Atspi.Selection.select_child(parent, int(child_idx)):
                        return
            except Exception:
                pass
        if nat.get("action_names"):
            try:
                if self._do_action(el, ("select", "click", "press", "activate", "toggle")):
                    return
            except CuaError:
                pass
        if not self._fallback_click(el):
            raise CuaError("UIA_ERROR", "Element does not support selection.")

    def expand(self, el: ElementInfo) -> None:
        nat = el.native or {}
        if nat.get("action_names"):
            try:
                if self._do_action(el, ("expand", "open", "show", "click", "press", "activate")):
                    return
            except CuaError:
                pass
        if not self._fallback_click(el):
            raise CuaError("UIA_ERROR", "Element does not support expanding.")

    def collapse(self, el: ElementInfo) -> None:
        nat = el.native or {}
        if nat.get("action_names"):
            try:
                if self._do_action(el, ("collapse", "close", "hide", "contract", "click", "press", "activate")):
                    return
            except CuaError:
                pass
        if not self._fallback_click(el):
            raise CuaError("UIA_ERROR", "Element does not support collapsing.")

    def scroll_into_view(self, el: ElementInfo) -> None:
        acc = self._acc(el)
        try:
            if self._activate_window_cb is not None:
                self._activate_window_cb(int((el.native or {}).get("win_id", 0)))
            if hasattr(Atspi.Component, "scroll_to"):
                ok = Atspi.Component.scroll_to(acc, Atspi.CoordType.SCREEN)
                if ok:
                    return
        except Exception as exc:
            raise CuaError("UIA_ERROR", f"AT-SPI error: {exc}")
        raise CuaError("UIA_ERROR", "Element does not support scrolling into view.")

    def focus(self, el: ElementInfo) -> None:
        acc = self._acc(el)
        win_id = int((el.native or {}).get("win_id", 0))
        if self._activate_window_cb is not None and win_id:
            try:
                self._activate_window_cb(win_id)
            except Exception:
                pass
        try:
            ok = Atspi.Component.grab_focus(acc)
            if ok:
                return
        except Exception:
            pass
        if not self._fallback_click(el):
            raise CuaError("UIA_ERROR", "Element does not support focusing.")

    def scroll(self, el: ElementInfo, direction: str, amount: int) -> bool:
        # AT-SPI has no portable ScrollPattern; callers fall back to wheel input.
        return False
