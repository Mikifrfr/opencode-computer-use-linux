"""Core RPC engine: sessions, windows, observe, control (mirrors Engine.cs)."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import PRODUCT, VERSION, paths
from .backends.display import ws
from .backends.input import input_manager
from .models import ElementInfo, OcrLine, WindowInfo
from .ocr import OcrService
from .policy import AppRule, PolicyService
from .sensitive import redact
from .util import (
    CuaError,
    clean,
    clamp,
    get_ci,
    json_compact,
    log_exception,
    monotonic_ms,
    pget,
    phas,
    rect_inflate,
    rect_intersect,
    rect_intersects,
    to_bool,
    to_int,
    utc_iso,
)
from .vision import (
    DiffResult,
    Image,
    crop_image,
    diff_images,
    render_image,
)


@dataclass
class ElementRef:
    hwnd: int
    info: ElementInfo


@dataclass
class WindowState:
    elements: dict[int, ElementInfo] = field(default_factory=dict)
    key_to_id: dict[str, int] = field(default_factory=dict)
    has_observed_tree: bool = False
    observation_count: int = 0
    last_pixels: bytes | None = None
    last_w: int = 0
    last_h: int = 0
    last_region: list[int] | None = None
    last_ocr_lines: list[str] = field(default_factory=list)
    has_observed_ocr: bool = False
    last_seen: float = 0.0


@dataclass
class SessionState:
    id: str
    next_element_id: int = 1
    windows: dict[int, WindowState] = field(default_factory=dict)
    elements_by_id: dict[int, ElementRef] = field(default_factory=dict)
    last_seen: float = 0.0


class Metric:
    def __init__(self) -> None:
        self.count = 0
        self.errors = 0
        self.total_ms = 0.0
        self.max_ms = 0.0
        self.samples: list[float] = []

    def record(self, ms: float, ok: bool) -> None:
        self.count += 1
        self.total_ms += ms
        if ms > self.max_ms:
            self.max_ms = ms
        if not ok:
            self.errors += 1
        self.samples.append(ms)
        if len(self.samples) > 1024:
            self.samples = self.samples[-512:]

    def snapshot(self) -> dict[str, Any]:
        n = len(self.samples)
        if n == 0:
            p50 = p95 = 0.0
        else:
            s = sorted(self.samples)
            def pct(q: float) -> float:
                idx = min(n - 1, int(round((n - 1) * q)))
                return round(s[idx], 2)
            p50 = pct(0.5)
            p95 = pct(0.95)
        return {
            "count": self.count,
            "errors": self.errors,
            "meanMs": round(self.total_ms / self.count, 2) if self.count else 0.0,
            "p50Ms": p50,
            "p95Ms": p95,
            "maxMs": round(self.max_ms, 2),
        }


class Engine:
    Version = VERSION

    def __init__(self, port: int | None = None) -> None:
        self.port = int(port if port is not None else 47839)
        self.pid = os.getpid()
        self.started = time.monotonic()
        self.policy = PolicyService()
        self.ocr = OcrService()
        self.ws = ws
        self.input = input_manager
        self.input.should_abort = lambda: self._halted
        self._gate = threading.RLock()
        self._metrics_lock = threading.Lock()
        self._audit_lock = threading.Lock()
        self._metrics: dict[str, Metric] = {}
        self._sessions: dict[str, SessionState] = {}
        self._halted = False
        self._halt_reason = ""
        self._halted_at = 0.0
        self.overlay_running = False
        self.overlay_excluded = False
        self.hotkey = ""
        # Restore persisted emergency stop
        try:
            hp = paths.halt_path()
            if os.path.exists(hp):
                try:
                    with open(hp, "r", encoding="utf-8") as f:
                        r = f.read().strip()
                except Exception:
                    r = ""
                self._halted = True
                self._halt_reason = r or "previous emergency stop"
                self._halted_at = monotonic_ms()
        except Exception:
            pass
        self.reload_policy()
        try:
            threading.Thread(target=self.input.warm_up, daemon=True, name="cua-input-warmup").start()
        except Exception:
            pass

    # ------------------------------------------------------------------- misc
    def reload_policy(self) -> None:
        self.policy.reload_if_changed()
        try:
            self.input.pointer_move_ms = int(self.policy.current.pointerMoveMs)
        except Exception:
            pass

    def ensure_dirs_log(self, msg: str) -> None:
        paths.log(msg)

    def _metric(self, method: str) -> Metric:
        key = method.lower()
        with self._metrics_lock:
            m = self._metrics.get(key)
            if m is None:
                m = Metric()
                self._metrics[key] = m
            return m

    def _audit(self, req: dict[str, Any], ok: bool, err: str | None, ms: float) -> None:
        try:
            params = get_ci(req, "params") if isinstance(get_ci(req, "params"), dict) else {}
            action = None
            if isinstance(params, dict):
                a = pget(params, "action")
                if isinstance(a, str):
                    action = a
                else:
                    f = pget(params, "for")
                    if isinstance(f, str):
                        action = "for:" + f
            sess_raw = get_ci(req, "session")
            approved = get_ci(req, "approvedApps")
            entry = {
                "ts": utc_iso(),
                "method": get_ci(req, "method"),
                "action": action,
                "ok": bool(ok),
                "error": err,
                "ms": round(ms, 1),
                "session": str(sess_raw) if sess_raw else None,
                "approved": [str(x) for x in approved] if isinstance(approved, list) and len(approved) > 0 else None,
            }
            paths.ensure_dirs()
            ap = paths.audit_path()
            with self._audit_lock:
                try:
                    size = os.path.getsize(ap)
                except OSError:
                    size = 0
                with open(ap, "a", encoding="utf-8") as f:
                    f.write(json_compact(entry) + "\n")
                if size > 4_000_000:
                    try:
                        with open(ap, "r", encoding="utf-8", errors="replace") as f:
                            lines = f.readlines()
                        with open(ap, "w", encoding="utf-8") as f:
                            f.writelines(lines[-500:])
                    except Exception:
                        pass
        except Exception:
            pass

    def audit_estop(self, reason: str) -> None:
        try:
            paths.ensure_dirs()
            entry = {"ts": utc_iso(), "method": "estop", "ok": True, "reason": reason}
            with self._audit_lock:
                with open(paths.audit_path(), "a", encoding="utf-8") as f:
                    f.write(json_compact(entry) + "\n")
        except Exception:
            pass

    def _normalize_session_id(self, raw: Any) -> str:
        if raw is None:
            return "default"
        s = str(raw).strip()
        if not s:
            return "default"
        return s[:120]

    def _get_session(self, sid: str) -> SessionState:
        now = time.monotonic()
        if len(self._sessions) > 32:
            ordered = sorted(self._sessions.values(), key=lambda s: s.last_seen)
            for s in ordered[: max(0, len(ordered) - 24)]:
                self._sessions.pop(s.id, None)
        ss = self._sessions.get(sid)
        if ss is None:
            ss = SessionState(id=sid)
            self._sessions[sid] = ss
        ss.last_seen = now
        return ss

    @staticmethod
    def _get_window_state(ss: SessionState, wid: int) -> WindowState:
        ws_ = ss.windows.get(wid)
        if ws_ is None:
            ws_ = WindowState()
            ss.windows[wid] = ws_
        ws_.last_seen = time.monotonic()
        return ws_

    # -------------------------------------------------------------- halt/stop
    def ensure_not_halted(self) -> None:
        if self._halted:
            extra = f" ({self._halt_reason})" if self._halt_reason else ""
            raise CuaError(
                "HALTED",
                f"Emergency stop is active{extra}. Call desktop_control with action='resume' to re-arm.",
            )

    def emergency_stop(self, reason: str) -> None:
        if self._halted:
            return
        r = (reason or "").strip() or "emergency stop"
        self._halted = True
        self._halt_reason = r
        self._halted_at = monotonic_ms()
        try:
            paths.ensure_dirs()
            with open(paths.halt_path(), "w", encoding="utf-8") as f:
                f.write(r)
        except Exception:
            pass
        self.input.release_all()
        paths.log(f"EMERGENCY STOP: {r}")
        self.audit_estop(r)

    def resume(self) -> None:
        self._halted = False
        self._halt_reason = ""
        try:
            os.unlink(paths.halt_path())
        except OSError:
            pass
        paths.log("resumed after emergency stop")

    def ensure_user_not_active(self) -> None:
        cfg = self.policy.current
        since = self.input.ms_since_physical
        if since < cfg.userTakeoverMs:
            raise CuaError(
                "USER_ACTIVE",
                f"Physical mouse/keyboard input was detected {int(since)}ms ago. The agent will not fight the user; wait a moment and retry.",
                {"idleMs": int(since), "requiredIdleMs": int(cfg.userTakeoverMs)},
            )

    # ------------------------------------------------------------- target/policy
    @staticmethod
    def _usable(win: WindowInfo | None) -> bool:
        if win is None:
            return False
        r = win.bounds if win.bounds and win.bounds[2] > 0 else win.rect
        return r[2] >= 20 and r[3] >= 20

    def _apply_policy(self, win: WindowInfo, capability: str, approved: list[str] | None) -> tuple[str, AppRule | None]:
        eff, rule = self.policy.evaluate(win.app, capability, approved)
        win.effect = eff
        win.ruleReason = rule.reason if rule is not None else None
        return eff, rule

    def require_policy(self, win: WindowInfo, capability: str, approved: list[str] | None) -> None:
        eff, rule = self._apply_policy(win, capability, approved)
        reason = rule.reason if rule is not None else None
        if eff == "deny":
            suffix = f": {reason}" if reason else "."
            raise CuaError(
                "APP_DENIED",
                f"Application '{win.app}' is blocked for {capability} by policy{suffix}",
                {"app": win.app, "effect": "deny", "capability": capability, "reason": reason},
            )
        if eff == "ask":
            raise CuaError(
                "APPROVAL_REQUIRED",
                f"Application '{win.app}' requires approval before {capability}.",
                {"app": win.app, "effect": "ask", "capability": capability, "reason": reason},
            )

    def resolve_target(
        self,
        target: str | None,
        window_id: int | None,
        approved: list[str] | None,
        auto_follow: bool = False,
        follow_pid: int = 0,
        preferred_hwnd: int = 0,
    ) -> WindowInfo:
        if auto_follow and follow_pid:
            fg = self.ws.foreground_window_info()
            if fg is not None and self._usable(fg) and fg.pid == follow_pid:
                self._apply_policy(fg, "observe", approved)
                return fg
            if preferred_hwnd:
                pw = self.ws.describe_raw(preferred_hwnd)
                if pw is not None and self._usable(pw) and pw.pid == follow_pid:
                    self._apply_policy(pw, "observe", approved)
                    return pw
            for w in self.ws.list_windows(include_hidden=False):
                if w.pid == follow_pid and self._usable(w):
                    self._apply_policy(w, "observe", approved)
                    return w
            raise CuaError("WINDOW_CLOSED", "The target window closed.")
        if window_id is not None:
            win = self.ws.describe_raw(int(window_id))
            if win is None:
                raise CuaError("WINDOW_NOT_FOUND", f"No window with hwnd={int(window_id)}.")
            self._apply_policy(win, "observe", approved)
            return win
        t = (target or "").strip() if isinstance(target, str) else ""
        if not t or t.lower() in ("active", "foreground"):
            fg = self.ws.foreground_window_info()
            if fg is None or not self._usable(fg):
                raise CuaError(
                    "NO_FOREGROUND_WINDOW",
                    "No foreground application window is available. Specify target (application exe or window title).",
                )
            self._apply_policy(fg, "observe", approved)
            return fg
        from .policy import normalize_app

        norm = normalize_app(t)
        norm_no_exe = norm[:-4] if norm.endswith(".exe") else norm

        def exe_match(app: str) -> bool:
            a = normalize_app(app)
            a_no = a[:-4] if a.endswith(".exe") else a
            return a == norm or a_no == norm_no_exe or a == norm_no_exe or a_no == norm

        fg = self.ws.foreground_window_info()
        if fg is not None and self._usable(fg):
            if exe_match(fg.app) or (t.lower() in (fg.title or "").lower()):
                self._apply_policy(fg, "observe", approved)
                return fg
        windows = self.ws.list_windows(include_hidden=False)
        matches = [w for w in windows if exe_match(w.app)]
        if not matches:
            matches = [w for w in windows if t.lower() in (w.title or "").lower()]
        if not matches:
            raise CuaError(
                "WINDOW_NOT_FOUND",
                f"No open window matches target '{t}'. Use desktop_windows or desktop_launch first.",
                {"target": t},
            )
        def score(item: tuple[int, WindowInfo]):
            idx, w = item
            s = 1000 if w.foreground else 0
            if (w.title or "").strip():
                s += 100
            area = max(0, w.rect[2]) * max(0, w.rect[3])
            return (s, area, -idx)
        best = max(enumerate(matches), key=score)[1]
        self._apply_policy(best, "observe", approved)
        return best

    def overlay_bounds(self, win: WindowInfo) -> list[int] | None:
        if win.minimized:
            return None
        b = win.bounds
        if b[2] <= 10 or b[3] <= 10:
            return None
        if b[0] < -20000 or b[1] < -20000:
            return None
        return list(b)

    # ---------------------------------------------------------- request process
    def process_rpc(self, req: Any) -> dict[str, Any]:
        """Handle an RPC request dict, returning the response dict (never raises)."""
        t0 = monotonic_ms()
        method = ""
        err_code: str | None = None
        ok = False
        try:
            if not isinstance(req, dict):
                raise CuaError("BAD_JSON", "Invalid request.")
            m = get_ci(req, "method")
            method = str(m) if m is not None else ""
            if not method.strip():
                raise CuaError("BAD_REQUEST", "method is required")
            params_raw = get_ci(req, "params")
            if params_raw is not None and not isinstance(params_raw, dict):
                raise CuaError("BAD_PARAMS", "RPC params must be a JSON object.")
            params = params_raw or {}
            sid = self._normalize_session_id(get_ci(req, "session"))
            appr_raw = get_ci(req, "approvedApps")
            approved = [str(a) for a in appr_raw] if isinstance(appr_raw, list) else []
            with self._gate:
                result = self._dispatch(method, params, sid, approved)
            ok = True
            return result
        except CuaError as exc:
            err_code = exc.code
            return {"ok": False, "error": exc.to_dict()}
        except Exception as exc:
            err_code = "INTERNAL"
            paths.log(f"RPC crash: {exc}")
            return {"ok": False, "error": {"code": "INTERNAL", "message": str(exc)}}
        finally:
            ms = monotonic_ms() - t0
            try:
                self._metric(method).record(ms, ok)
            except Exception:
                pass
            try:
                self._audit(req if isinstance(req, dict) else {}, ok, err_code, ms)
            except Exception:
                pass

    def _dispatch(self, method: str, params: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
        ml = method.lower()
        if ml == "control":
            act_raw = pget(params, "action")
            act = str(act_raw if act_raw is not None else "status")
            if act.lower() == "resume":
                self.resume()
                return self.control_status("resumed")
            return self.handle_control(params)
        if ml in ("windows", "observe", "act", "window", "launch", "wait"):
            self.ensure_not_halted()
            self.reload_policy()
            if ml == "windows":
                return self.list_windows_rpc()
            if ml == "observe":
                return self.observe_core(params, sid, approved)
            if ml == "act":
                return self.act_rpc(params, sid, approved)
            if ml == "window":
                return self.window_rpc(params, sid, approved)
            if ml == "launch":
                return self.launch_rpc(params, sid, approved)
            if ml == "wait":
                return self.wait_rpc(params, sid, approved)
        raise CuaError("BAD_METHOD", f"Unknown method '{method}'.")

    # ------------------------------------------------------------- control RPC
    def handle_control_bypass(self, params: dict[str, Any]) -> dict[str, Any]:
        act_raw = pget(params, "action")
        act = str(act_raw if act_raw is not None else "status").strip().lower()
        if act == "status":
            return self.control_status("status")
        if act == "stop":
            self.emergency_stop("tool:desktop_control.stop")
            return self.control_status("stopped")
        if act == "policy":
            self.reload_policy()
            return self.policy_result()
        if act == "release":
            return {"ok": True, "action": "release", "text": "Activity indicator released (no halt)."}
        raise CuaError("BAD_ACTION", "control action must be status, stop, resume, release, or policy.")

    def handle_control(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.handle_control_bypass(params)

    def control_status(self, action: str) -> dict[str, Any]:
        cfg = self.policy.current
        if self._halted:
            sec = ((monotonic_ms() - self._halted_at) / 1000.0) if self._halted_at > 0 else None
            sec_s = f"{sec:.1f}" if sec is not None else "?"
            halt_line = (
                f"EMERGENCY STOP ACTIVE since {sec_s}s: {self._halt_reason}. "
                "Resume with desktop_control action='resume' after resolving the cause."
            )
        else:
            halt_line = "Armed: no emergency stop active."
        hotkey = self.hotkey if self.hotkey else "(not registered)"
        lines = [
            halt_line,
            f"Indicator: overlay={'running' if self.overlay_running else 'unavailable'}, captureExcluded={'yes' if self.overlay_excluded else 'no'}; emergency hotkey: {hotkey}.",
            f"Physical takeover guard: {'active' if self.input.hooks_installed else 'unavailable'}; required idle {cfg.userTakeoverMs}ms.",
            f"Helper v{VERSION}, pid={self.pid}, port={self.port}, uptime={int(time.monotonic() - self.started)}s, sessions={len(self._sessions)}, UIA worker ready, OCR language={self.ocr.engine_language or 'lazy'}.",
        ]
        allow_n = sum(1 for r in cfg.apps.values() if r.effect == "allow")
        ask_n = sum(1 for r in cfg.apps.values() if r.effect == "ask")
        deny_n = sum(1 for r in cfg.apps.values() if r.effect == "deny")
        lines.append(
            f"Policy: default={cfg.defaultEffect}, apps={len(cfg.apps)}, allow={allow_n}, ask={ask_n}, deny={deny_n}; secrets redacted={str(bool(cfg.protect.redactSecretsInOutput)).lower()}."
        )
        text = "\n".join(lines)
        with self._metrics_lock:
            metrics = {k: self._metrics[k].snapshot() for k in sorted(self._metrics.keys())}
        return {
            "ok": True,
            "action": action,
            "halted": bool(self._halted),
            "haltReason": self._halt_reason if self._halted else None,
            "armed": not self._halted,
            "overlay": bool(self.overlay_running),
            "overlayExcludedFromCapture": bool(self.overlay_excluded),
            "hotkey": hotkey,
            "hooks": bool(self.input.hooks_installed),
            "policy": self.policy.summary(),
            "metrics": metrics,
            "text": text,
        }

    def policy_result(self) -> dict[str, Any]:
        cfg = self.policy.current
        pth = paths.policy_path()
        lines = [
            f"Policy file: {pth} (live-reloaded)",
            f"Default for unknown apps: {cfg.defaultEffect}. Deny rules always win; 'ask' apps prompt through OpenCode permissions.",
            "Applications:",
        ]
        for exe in sorted(cfg.apps.keys()):
            r = cfg.apps[exe]
            extra = ""
            if r.effect == "allow" and (not r.observe or not r.input):
                extra = f" (observe={str(bool(r.observe)).lower()}, input={str(bool(r.input)).lower()})"
            reason = f" \u2014 {r.reason}" if r.reason else ""
            lines.append(f"- {exe}: {r.effect}{extra}{reason}")
        p = cfg.protect
        lines.append(
            "Protection: redactSecrets={}, blockPasswordFields={}, blockSecretTyping={}, redactScreenshotRegions={}, redactEmails={}.".format(
                str(bool(p.redactSecretsInOutput)).lower(),
                str(bool(p.blockPasswordFields)).lower(),
                str(bool(p.blockSecretTyping)).lower(),
                str(bool(p.redactScreenshotRegions)).lower(),
                str(bool(p.redactEmails)).lower(),
            )
        )
        if self.policy.last_error:
            lines.append(f"[Policy warning: {self.policy.last_error}]")
        lines.append("Edit the policy file directly to change app permissions or protections; changes apply on the next call.")
        return {"ok": True, "action": "policy", "text": "\n".join(lines), "policy": self.policy.summary()}

    # ------------------------------------------------------------- windows RPC
    def list_windows_rpc(self) -> dict[str, Any]:
        raw = self.ws.list_windows(include_hidden=False)
        items: list[dict[str, Any]] = []
        lines: list[str] = []
        allowed = 0
        fg_id = 0
        for w in raw:
            eff, rule = self.policy.evaluate(w.app, "observe", [])
            title = w.title or ""
            if eff != "allow":
                title = f"(title hidden \u2014 {eff} policy)"
            if len(title) > 120:
                title = title[:120] + "\u2026"
            item = {
                "id": int(w.id),
                "app": w.app,
                "title": title,
                "pid": int(w.pid),
                "bounds": list(w.bounds) if eff == "allow" else None,
                "foreground": bool(w.foreground),
                "minimized": bool(w.minimized),
                "maximized": bool(w.maximized),
                "effect": eff,
                "reason": rule.reason if rule is not None else None,
            }
            items.append(item)
            if eff == "allow":
                allowed += 1
            if w.foreground:
                fg_id = int(w.id)
            t_clean = title.replace('"', "'")
            line = f'- hwnd={w.id} app={w.app} title="{t_clean}" pid={w.pid}'
            if w.foreground:
                line += " [FOREGROUND]"
            if w.minimized:
                line += " [minimized]"
            line += f" policy={eff}"
            if eff != "allow":
                line += " (details hidden)"
            lines.append(line)
        monitors = self.ws.monitors()
        vx, vy, vw, vh = self.ws.virtual_screen()
        cx, cy = self.ws.cursor_pos()
        text_lines = [f"windows ({len(items)}; {allowed} allowed, rest ask/deny):"] + lines
        text_lines.append("monitors:")
        for i, m in enumerate(monitors):
            b = m["bounds"]
            wa = m["workArea"]
            text_lines.append(
                f"- [{i}] {m['device']} bounds=[{b[0]},{b[1]},{b[2]},{b[3]}] workArea=[{wa[0]},{wa[1]},{wa[2]},{wa[3]}] primary={'True' if m['primary'] else 'False'}"
            )
        text_lines.append(f"cursor: ({cx},{cy})  scale: 100% virtual desktop {vx},{vy} {vw}x{vh}")
        text_lines.append("Titles/bounds of ask and deny apps are hidden until approved. Use target=app exe (e.g. 'firefox') with desktop_observe.")
        return {
            "ok": True,
            "text": "\n".join(text_lines),
            "windows": items,
            "monitors": monitors,
            "foreground": fg_id,
        }

    # -------------------------------------------------------------- formatting
    @staticmethod
    def format_element(el: ElementInfo) -> str:
        s = f"#{el.id} {el.role}"
        if el.name:
            s += f' "{clean(el.name, 100)}"'
        if el.value:
            s += f' value="{clean(el.value, 420)}"'
        x, y, w, h = el.rect
        if w != 0 or h != 0 or x != 0 or y != 0:
            s += f" @{x},{y} {w}x{h}"
        if el.actions:
            s += " [" + ",".join(el.actions) + "]"
        if el.states:
            s += " {" + ",".join(el.states) + "}"
        return s

    @staticmethod
    def count_meaningful(tree: dict[str, Any] | None) -> int:
        if not tree or tree.get("error") is not None:
            return 0
        n = 0
        for el in tree.get("elements", []):
            if el.role == "window":
                continue
            if el.name or el.value or any(a in ("invoke", "set_value", "toggle", "select", "expand") for a in el.actions):
                n += 1
        return n

    # ------------------------------------------------------------- tree deltas
    def process_tree(
        self, ss: SessionState, ws_: WindowState, win: WindowInfo, elements: list[ElementInfo], truncated: bool, total_seen: int
    ) -> dict[str, Any]:
        prev_by_id = dict(ws_.elements)
        prev_key_to_id = dict(ws_.key_to_id)
        key_counts: dict[str, int] = {}
        next_key_to_id: dict[str, int] = {}
        new_by_id: dict[int, ElementInfo] = {}
        ordered: list[ElementInfo] = []
        added: list[ElementInfo] = []
        changed: list[ElementInfo] = []
        for el in elements:
            base_key = el.runtime_key or f"fb:{el.role}:{el.name}:{el.automation_id}:{el.rect[0]},{el.rect[1]}"
            c = key_counts.get(base_key, 0) + 1
            key_counts[base_key] = c
            uk = base_key if c == 1 else f"{base_key}#{c}"
            if uk in prev_key_to_id:
                eid = prev_key_to_id[uk]
                if eid in prev_by_id:
                    if prev_by_id[eid].signature != el.signature:
                        changed.append(el)
                else:
                    added.append(el)
            else:
                eid = ss.next_element_id
                ss.next_element_id += 1
                added.append(el)
            el.id = eid
            el.runtime_key = uk
            next_key_to_id[uk] = eid
            new_by_id[eid] = el
            ordered.append(el)
        removed = [prev_by_id[k] for k in prev_by_id if k not in new_by_id]
        old_focus = next((prev_by_id[k].id for k in prev_by_id if prev_by_id[k].focused), None)
        new_focus = next((e.id for e in ordered if e.focused), None)
        focus_changed = old_focus != new_focus
        for old in removed:
            ss.elements_by_id.pop(old.id, None)
        for el in ordered:
            ss.elements_by_id[el.id] = ElementRef(win.id, el)
        ws_.elements = new_by_id
        ws_.key_to_id = next_key_to_id
        return {
            "new_elements": ordered,
            "added": added,
            "changed": changed,
            "removed": removed,
            "old_focus_id": old_focus,
            "new_focus_id": new_focus,
            "focus_changed": focus_changed,
            "truncated": truncated,
            "total_seen": total_seen,
        }

    # ------------------------------------------------------------- observe RPC
    def observe_core(
        self,
        p: dict[str, Any],
        session_id: str,
        approved: list[str],
        auto_follow: bool = False,
        follow_pid: int = 0,
        preferred_hwnd: int = 0,
        activity_label: str | None = None,
    ) -> dict[str, Any]:
        t_start = monotonic_ms()
        cfg = self.policy.current
        try:
            target_raw = pget(p, "target")
            target = str(target_raw) if target_raw is not None else None
            wid_raw = pget(p, "windowId")
            window_id = to_int(wid_raw) if wid_raw is not None else None
            mode = str(pget(p, "mode") if pget(p, "mode") is not None else "auto").strip().lower()
            full_raw = pget(p, "full")
            full = to_bool(full_raw) if full_raw is not None else None
            inc_ss_raw = pget(p, "includeScreenshot")
            include_screenshot = to_bool(inc_ss_raw) if inc_ss_raw is not None else None
            annotate_raw = pget(p, "annotate")
            annotate_p = to_bool(annotate_raw) if annotate_raw is not None else None
            region_raw = pget(p, "region")
            max_el_raw = pget(p, "maxElements")
            max_elements_p = to_int(max_el_raw) if max_el_raw is not None else None
            max_w_raw = pget(p, "maxWidth")
            max_width_p = to_int(max_w_raw) if max_w_raw is not None else None
            diff_raw = pget(p, "diff")
            diff_p = to_bool(diff_raw) if diff_raw is not None else None
            tl_raw = pget(p, "textLimit")
            text_limit_p = to_int(tl_raw) if tl_raw is not None else None
            ffi_raw = pget(p, "forceFullImage")
            force_full = to_bool(ffi_raw) if ffi_raw is not None else False
            act_raw = pget(p, "activate")
            activate_p = to_bool(act_raw) if act_raw is not None else False
        except Exception as exc:
            raise CuaError("BAD_PARAMS", f"Invalid parameters: {exc}")
        if mode not in ("auto", "ax", "vision", "both", "ocr"):
            raise CuaError("BAD_MODE", "mode must be auto, ax, vision, both, or ocr.")
        want_ax = mode in ("auto", "ax", "both")
        want_ocr_explicit = mode in ("vision", "both", "ocr")
        want_vision = mode in ("auto", "vision", "both", "ocr")
        include_image = include_screenshot if include_screenshot is not None else mode in ("auto", "vision", "both", "ocr")
        want_image = bool(include_image and (want_vision or mode == "ax"))
        need_capture = bool(want_vision or want_image)

        win = self.resolve_target(target, window_id, approved, auto_follow=auto_follow, follow_pid=follow_pid, preferred_hwnd=preferred_hwnd)
        self.require_policy(win, "observe", approved)
        if activate_p:
            self.require_policy(win, "input", approved)
            self.ensure_user_not_active()
            if not self.ws.activate_window(win, 500):
                raise CuaError("FOREGROUND_FAILED", f"Could not activate {win.app}.")
            time.sleep(0.08)
            win = self.ws.describe_window(win.id, self.policy, approved) or win

        max_elements = int(clamp(max_elements_p if max_elements_p is not None else cfg.maxElements, 5, 600))
        text_limit = int(clamp(text_limit_p if text_limit_p is not None else 420, 0, 2000))
        region: list[int] | None = None
        if region_raw is not None:
            if not isinstance(region_raw, (list, tuple)) or len(region_raw) != 4:
                raise CuaError("BAD_REGION", "region must be [x, y, width, height].")
            try:
                region = [int(x) for x in region_raw]
            except Exception:
                raise CuaError("BAD_REGION", "region must be [x, y, width, height].")
            if region[2] < 1 or region[3] < 1:
                raise CuaError("BAD_REGION", "region width/height must be positive.")
        preview = rect_intersect(win.bounds, self.ws.virtual_screen())
        if preview[2] < 2 or preview[3] < 2:
            preview = [0, 0, 0, 0] if win.minimized else preview
        scope_hint: list[int] | None
        if region is not None:
            if preview[2] == 0 and preview[3] == 0:
                scope_hint = list(region)
            else:
                scope_hint = rect_intersect(preview, region)
        else:
            scope_hint = None if (preview[2] == 0 and preview[3] == 0) else list(preview)
        if region is not None and scope_hint is not None and (scope_hint[2] < 1 or scope_hint[3] < 1):
            raise CuaError("BAD_REGION", "Requested region does not intersect the target window.")

        ss = self._get_session(session_id)
        wstate = self._get_window_state(ss, win.id)
        first_observation = wstate.observation_count == 0
        first_tree_observation = not wstate.has_observed_tree
        is_minimized = bool(win.minimized)

        # Capture
        cap_img: Image | None = None
        raw_region: list[int] = [0, 0, 0, 0]
        capture_method = ""
        capture_error: str | None = None
        capture_ms = 0.0
        if need_capture:
            if is_minimized:
                capture_error = "window minimized \u2014 no screenshot (restore to capture)"
            else:
                t_cap = monotonic_ms()
                try:
                    cap_img, raw_region, capture_method = self.ws.capture_window(win)
                except CuaError as exc:
                    capture_error = exc.message
                    cap_img = None
                except Exception as exc:
                    capture_error = f"capture failed: {exc}"
                    cap_img = None
                capture_ms = monotonic_ms() - t_cap
        elif is_minimized:
            capture_error = None

        # Accessibility tree
        tree: dict[str, Any] | None = None
        if want_ax:
            tree = self.ws.atspi.get_tree(
                win,
                max_elements,
                text_limit,
                scope_hint,
                bool(cfg.protect.redactSecretsInOutput),
                bool(cfg.protect.redactEmails),
            )

        # Scope
        if cap_img is not None:
            if region is not None:
                scope = rect_intersect(raw_region, region)
                if scope[2] < 1 or scope[3] < 1:
                    raise CuaError("BAD_REGION", "Requested region does not intersect the visible window.")
            else:
                scope = list(raw_region)
            if scope != raw_region and tree is not None and tree.get("error") is None:
                ext = rect_inflate(scope, 8, 8)
                tree["elements"] = [
                    el for el in tree.get("elements", []) if el.role == "window" or rect_intersects(el.rect, ext)
                ]
        else:
            scope = list(scope_hint) if scope_hint is not None else [0, 0, 0, 0]

        # OCR
        sparse_fallback = mode == "auto" and (
            tree is None or tree.get("error") is not None or self.count_meaningful(tree) < 3
        )
        run_ocr = bool((want_ocr_explicit or sparse_fallback) and cap_img is not None)
        ocr_lines: list[OcrLine] = []
        ocr_lang = ""
        ocr_ms = 0.0
        ocr_block: str | None = None
        any_ocr_change = False
        if run_ocr and cap_img is not None:
            rel_x = scope[0] - raw_region[0]
            rel_y = scope[1] - raw_region[1]
            ocr_img = crop_image(cap_img, rel_x, rel_y, scope[2], scope[3])
            ocr_lines, ocr_lang, ocr_ms_int = self.ocr.recognize(ocr_img, scope, 0, 0)
            ocr_ms = float(ocr_ms_int)
            filt = []
            infl = rect_inflate(scope, 2, 2)
            for line in ocr_lines:
                if rect_intersects(line.rect, infl):
                    filt.append(line)
            ocr_lines = filt
            if cfg.protect.redactSecretsInOutput:
                for line in ocr_lines:
                    red = redact(line.text, bool(cfg.protect.redactEmails))
                    if red != line.text:
                        line.redacted = True
                        line.text = red or ""
            cur_keys = [("[redacted] " if ln.redacted else "") + ln.text for ln in ocr_lines]
            if wstate.has_observed_ocr and full is not True:
                added = [x for x in cur_keys if x not in wstate.last_ocr_lines]
                removed = [x for x in wstate.last_ocr_lines if x not in cur_keys]
                any_ocr_change = bool(added or removed)
                if any_ocr_change:
                    ol = [f"ocr changes (+{len(added)} -{len(removed)}, {len(cur_keys)} lines, lang={ocr_lang}, {int(ocr_ms)}ms):"]
                    for x in added:
                        ol.append(f'  + "{clean(x, 240)}"')
                    for x in removed:
                        ol.append(f'  - "{clean(x, 240)}"')
                    ocr_block = "\n".join(ol)
                else:
                    ocr_block = f"ocr unchanged ({len(cur_keys)} lines)"
            else:
                any_ocr_change = True
                hdr = f"ocr ({len(ocr_lines)} lines, lang={ocr_lang or '?'}, {int(ocr_ms)}ms"
                if sparse_fallback and not want_ocr_explicit:
                    hdr += ", AX-fallback"
                hdr += "):"
                ol = [hdr]
                shown = 0
                chars = 0
                for line in ocr_lines:
                    if shown >= 70 or chars > 8000:
                        ol.append(f"  \u2026 {len(ocr_lines) - shown} more lines omitted")
                        break
                    prefix = "[redacted] " if line.redacted else ""
                    lt = prefix + clean(line.text, 240)
                    ol.append(f'  "{lt}" @{line.rect[0]},{line.rect[1]} {line.rect[2]}x{line.rect[3]}')
                    chars += len(lt) + 20
                    shown += 1
                if not ocr_lines:
                    ol.append("  (no text recognized)")
                ocr_block = "\n".join(ol)
            wstate.last_ocr_lines = cur_keys
            wstate.has_observed_ocr = True
        elif run_ocr is False:
            ocr_ms = 0.0

        # Tree delta
        td: dict[str, Any] | None = None
        tree_block: str | None = None
        tree_changes = False
        if tree is not None and tree.get("error") is None:
            td = self.process_tree(ss, wstate, win, tree.get("elements", []), bool(tree.get("truncated")), int(tree.get("total_seen", 0)))
            full_tree = full is True or first_tree_observation
            changed_count = len(td["added"]) + len(td["changed"]) + len(td["removed"])
            if not full_tree and (changed_count > max(10, len(td["new_elements"]) * 55 // 100) or changed_count > 70):
                full_tree = True
            tree_changes = bool(full_tree or changed_count > 0 or td["focus_changed"] or td["truncated"])
            if full_tree:
                hdr = f"elements ({len(td['new_elements'])}"
                if td["truncated"]:
                    hdr += f" of {td['total_seen']} seen, truncated"
                hdr += "):"
                tl = [hdr]
                for el in td["new_elements"]:
                    tl.append(self.format_element(el))
                if not td["new_elements"]:
                    tl.append("  (no accessible controls)")
                tree_block = "\n".join(tl)
            else:
                if changed_count > 0 or td["focus_changed"]:
                    tl = [
                        f"changes: +{len(td['added'])} ~{len(td['changed'])} -{len(td['removed'])} ({len(td['new_elements'])} total)"
                    ]
                    for el in td["added"]:
                        tl.append("+ " + self.format_element(el))
                    for el in td["changed"]:
                        tl.append("~ " + self.format_element(el))
                    for old in td["removed"]:
                        tl.append(f'- #{old.id} {old.role} "{clean(old.name, 80)}" (removed)')
                    if td["focus_changed"]:
                        fe = next((e for e in td["new_elements"] if e.id == td["new_focus_id"]), None)
                        tl.append("focus: " + (self.format_element(fe) if fe is not None else "none"))
                    tree_block = "\n".join(tl)
                else:
                    tree_block = f"elements unchanged ({len(td['new_elements'])})"
            wstate.has_observed_tree = True
        elif want_ax and tree is not None and tree.get("error") is not None:
            tree_block = "ax error: " + str(tree.get("error"))
            if run_ocr:
                tree_block += " (OCR fallback used)"
            tree_changes = True

        # Image diff/render
        payload: dict[str, Any] | None = None
        image_note = ""
        diff: DiffResult | None = None
        diff_region_screen: list[int] | None = None
        full_image = False
        crop_rect = list(scope)
        diff_ms = 0.0
        render_ms = 0.0
        if cap_img is not None:
            allow_diff = region is None and diff_p is not False and not force_full
            cache_match = (
                allow_diff
                and wstate.last_pixels is not None
                and wstate.last_w == cap_img.width
                and wstate.last_h == cap_img.height
                and wstate.last_region == raw_region
            )
            if allow_diff and cache_match:
                t_d = monotonic_ms()
                diff = diff_images(wstate.last_pixels, wstate.last_w, wstate.last_h, cap_img.data, cap_img.width, cap_img.height)
                diff_ms = monotonic_ms() - t_d
                main = diff.clusters[0] if diff.clusters else diff.cell_bbox
                diff_region_screen = [raw_region[0] + main[0], raw_region[1] + main[1], main[2], main[3]]
                if diff.changed_cells == 0:
                    full_image = False
                    if want_image:
                        image_note = "image unchanged"
                else:
                    cluster_frac = (main[2] * main[3]) / float(max(1, cap_img.width * cap_img.height))
                    small_change = diff.fraction <= 0.45 and cluster_frac <= 0.6
                    if small_change and want_image:
                        cr = rect_intersect(rect_inflate(diff_region_screen, 14), raw_region)
                        if cr[2] < 1 or cr[3] < 1:
                            cr = list(raw_region)
                        crop_rect = cr
                        full_image = False
                    elif want_image and not force_full:
                        full_image = True
                        crop_rect = list(scope)
            elif diff_p is not False and wstate.last_pixels is not None and wstate.last_w == cap_img.width and wstate.last_h == cap_img.height and wstate.last_region == raw_region and force_full:
                t_d = monotonic_ms()
                diff = diff_images(wstate.last_pixels, wstate.last_w, wstate.last_h, cap_img.data, cap_img.width, cap_img.height)
                diff_ms = monotonic_ms() - t_d
                main = diff.clusters[0] if diff.clusters else diff.cell_bbox
                diff_region_screen = [raw_region[0] + main[0], raw_region[1] + main[1], main[2], main[3]]

            if want_image and (diff is None or diff.changed_cells > 0 or first_observation):
                if td is not None:
                    elements_for_image = td["new_elements"]
                else:
                    elements_for_image = list(wstate.elements.values()) if wstate.has_observed_tree else []
                redact_rects: list[list[int]] = []
                if cfg.protect.redactScreenshotRegions:
                    for el in elements_for_image:
                        if (el.password or el.redacted) and el.rect[2] > 2 and el.rect[3] > 2:
                            redact_rects.append(list(el.rect))
                    for line in ocr_lines:
                        if line.redacted:
                            redact_rects.append(list(line.rect))
                do_annotate = annotate_p if annotate_p is not None else True
                if mode in ("vision", "ocr"):
                    do_annotate = False
                max_w = int(clamp(max_width_p if max_width_p is not None else cfg.maxImageWidth, 320, 3000))
                max_h = int(cfg.maxImageHeight)
                t_r = monotonic_ms()
                try:
                    payload, redacted_count = render_image(
                        cap_img,
                        raw_region,
                        crop_rect,
                        bool(do_annotate),
                        elements_for_image,
                        redact_rects,
                        max_w,
                        max_h,
                        bool(full_image),
                        diff,
                        diff_region_screen,
                    )
                    render_ms = monotonic_ms() - t_r
                    if diff is not None:
                        pct = diff.fraction * 100.0
                        if full_image:
                            note = f"image: full {payload['width']}x{payload['height']}, changed {diff.changed_cells}/{diff.total_cells} cells ({pct:.1f}%)"
                        else:
                            note = (
                                f"image: diff crop {payload['width']}x{payload['height']} at {crop_rect[0]},{crop_rect[1]} "
                                f"{crop_rect[2]}x{crop_rect[3]}, changed {diff.changed_cells}/{diff.total_cells} cells ({pct:.1f}%)"
                            )
                        if len(diff.clusters) > 1:
                            note += (
                                f"; {len(diff.clusters)} changed regions"
                                if full_image
                                else f"; showing largest of {len(diff.clusters)} changed regions"
                            )
                        if redacted_count > 0:
                            note += f", {redacted_count} sensitive region(s) redacted"
                        image_note = note
                    else:
                        image_note = (
                            f"image: full {payload['width']}x{payload['height']} "
                            f"(source {crop_rect[2]}x{crop_rect[3]} at {crop_rect[0]},{crop_rect[1]})"
                        )
                        if redacted_count > 0:
                            image_note += f", {redacted_count} sensitive region(s) redacted"
                except CuaError:
                    raise
                except Exception as exc:
                    render_ms = monotonic_ms() - t_r
                    image_note = f"image render failed: {exc}"
                    payload = None
            # Update diff cache
            wstate.last_pixels = cap_img.data
            wstate.last_w = cap_img.width
            wstate.last_h = cap_img.height
            wstate.last_region = list(raw_region)
        if cap_img is None and want_image:
            image_note = "image: " + (capture_error or "not captured")

        # Compose observation text
        wstate.observation_count += 1
        new_state = wstate.observation_count
        focus_el = next((e for e in wstate.elements.values() if e.focused), None)
        any_change = bool(
            first_observation
            or tree_changes
            or any_ocr_change
            or payload is not None
            or (diff is not None and diff.changed_cells > 0)
        )
        compact_no_change = (not any_change) and td is not None
        title = clean(win.title, 100)
        if compact_no_change:
            line = f'state {new_state} | no changes | {win.app} "{title}" hwnd={win.id} | elements={len(wstate.elements)}'
            if focus_el is not None:
                line += f' | focus=#{focus_el.id} {focus_el.role} "{clean(focus_el.name, 60)}"'
            line += " | screenshot unchanged"
            if sparse_fallback and not want_ocr_explicit:
                line += " | ocr unchanged"
            text = line
        else:
            head = f'state {new_state} | {win.app} "{title}" hwnd={win.id}'
            if cap_img is not None and raw_region[2] > 0 and raw_region[3] > 0:
                head += f" region={raw_region[0]},{raw_region[1]} {raw_region[2]}x{raw_region[3]}"
            lines: list[str] = [head]
            if region is not None:
                lines.append(f"scope: requested region {scope[0]},{scope[1]} {scope[2]}x{scope[3]}")
            if cap_img is not None:
                cx, cy = self.ws.cursor_pos()
                fg = self.ws.foreground_window_info()
                fg_id = fg.id if fg is not None else 0
                lines.append(f"capture: {capture_method}; cursor=({cx},{cy}); foregroundHwnd={fg_id}")
            if focus_el is not None:
                lines.append("focus: " + self.format_element(focus_el))
            if tree_block:
                lines.append(tree_block)
            if ocr_block:
                lines.append(ocr_block)
            if image_note:
                lines.append(image_note)
            if cap_img is None and capture_error is not None:
                lines.append("capture note: " + capture_error)
            if (not first_tree_observation) and first_observation:
                lines.append("")
            text = "\n".join(lines).rstrip()
        if len(text) > 30000:
            text = text[:30000] + "\n\u2026 observation text truncated"

        total_ms = monotonic_ms() - t_start
        capture_ms = max(0.0, capture_ms)
        meta = {
            "totalMs": int(round(total_ms)),
            "captureMs": int(round(capture_ms)),
            "uiaMs": int(tree.get("traversal_ms", 0)) if tree is not None else 0,
            "ocrMs": int(round(ocr_ms)),
            "diffMs": int(round(diff_ms)),
            "renderMs": int(round(render_ms)),
            "uiaError": tree.get("error") if tree is not None else None,
            "uiaControls": td["total_seen"] if td is not None else None,
            "elements": len(wstate.elements),
            "imageBytes": payload["rawBytes"] if payload is not None else None,
            "imageWidth": payload["width"] if payload is not None else None,
            "imageHeight": payload["height"] if payload is not None else None,
            "imageFull": payload["fullImage"] if payload is not None else None,
            "changedCells": diff.changed_cells if diff is not None else None,
            "totalCells": diff.total_cells if diff is not None else None,
            "changeFraction": round(diff.fraction, 4) if diff is not None else None,
            "ocrFallback": bool(sparse_fallback and run_ocr and not want_ocr_explicit),
        }
        self._apply_policy(win, "observe", approved)
        res: dict[str, Any] = {
            "ok": True,
            "action": activity_label or "observe",
            "text": text,
            "app": win.app,
            "window": win.to_dict(),
            "state": new_state,
            "first": bool(first_observation),
            "changed": bool(any_change),
            "meta": meta,
        }
        if payload is not None:
            res["image"] = payload
        return res

    # ----------------------------------------------------------- act dispatch
    def act_rpc(self, params: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
        from .actions import act_impl

        return act_impl(self, params, sid, approved)

    def window_rpc(self, params: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
        from .actions import window_impl

        return window_impl(self, params, sid, approved)

    def launch_rpc(self, params: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
        from .actions import launch_impl

        return launch_impl(self, params, sid, approved)

    def wait_rpc(self, params: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
        from .actions import wait_impl

        return wait_impl(self, params, sid, approved)
