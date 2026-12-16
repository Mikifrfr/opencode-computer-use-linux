"""act / window / launch / wait implementations (mirrors Engine.Actions.cs)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from typing import Any

from .backends.display import ws
from .models import ElementInfo, WindowInfo
from .policy import normalize_app
from .sensitive import looks_like_secret, redact
from .util import (
    CuaError,
    clean,
    clamp,
    get_ci,
    log_exception,
    monotonic_ms,
    pget,
    rect_contains_point,
    rect_inflate,
    rect_intersect,
    rect_intersects,
    to_bool,
    to_int,
)
from .vision import crop_image, diff_images

VALID_ACTIONS = (
    "click, double_click, right_click, middle_click, hover, drag, scroll, type, "
    "set_value, key, invoke, toggle, select, expand, collapse, focus, "
    "scroll_into_view, click_text"
)


# --------------------------------------------------------------------- helpers
def _validate_point_in_window(win: WindowInfo, x: int, y: int) -> None:
    b = win.bounds if win.bounds and win.bounds[2] > 0 and win.bounds[3] > 0 else win.rect
    infl = rect_inflate(b, 28)
    if not rect_contains_point(infl, x, y):
        raise CuaError(
            "COORD_OUTSIDE_WINDOW",
            f"Point ({x},{y}) is outside target window {win.app} bounds {b[0]},{b[1]} {b[2]}x{b[3]}. "
            "Refresh observation or use semantic element targeting.",
            {"app": win.app, "bounds": list(b)},
        )


def _element_center(el: ElementInfo) -> tuple[int, int]:
    x, y, w, h = el.rect
    if w < 2 or h < 2:
        raise CuaError(
            "ELEMENT_OFFSCREEN",
            f'Element #{el.id} ({el.role} "{clean(el.name, 60)}") has no on-screen bounds. '
            "Scroll it into view or refresh with desktop_observe.",
        )
    return int(x + w // 2), int(y + h // 2)


def _prep_input(engine, win: WindowInfo) -> None:
    engine.input.set_target_backend(win.backend)
    try:
        engine.input.set_active_output_rect(engine.ws._output_rect_for_window(win))
    except Exception:
        pass


def _activate_and_verify(engine, win: WindowInfo) -> None:
    fg = engine.ws.foreground_window_info()
    if fg is not None and (fg.id == win.id or (win.pid and fg.pid == win.pid and win.pid != 0)):
        time.sleep(0.015)
        _prep_input(engine, win)
        return
    _prep_input(engine, win)
    ok = engine.ws.activate_window(win, 500)
    if not ok:
        raise CuaError("FOREGROUND_FAILED", f"Could not bring {win.app} to the foreground.")
    fg = engine.ws.foreground_window_info()
    if fg is None:
        raise CuaError("FOREGROUND_FAILED", "No foreground window after activation.")
    same_pid = bool(win.pid and fg.pid == win.pid)
    if fg.id != win.id and not same_pid:
        raise CuaError(
            "FOREGROUND_FAILED",
            f"Foreground window is {fg.app}, not {win.app}; refusing to send input to the wrong application.",
        )
    _prep_input(engine, win)
    time.sleep(0.04)


def _ensure_text_allowed(engine, text: str | None, el: ElementInfo | None) -> None:
    cfg = engine.policy.current
    p = cfg.protect
    if el is not None and el.password and p.blockPasswordFields:
        raise CuaError(
            "PASSWORD_FIELD_BLOCKED",
            "Typing into password fields is blocked by policy (protect.blockPasswordFields). This protects credentials from being placed into model context or logs.",
        )
    if text is not None and len(text) > 0 and p.blockSecretTyping:
        if looks_like_secret(text, bool(p.redactEmails)):
            raise CuaError(
                "SECRET_BLOCKED",
                "The text looks like a credential, API key, private key, or payment card number. Typing secrets is blocked by policy (protect.blockSecretTyping).",
            )


def _enter_text_into_focused(engine, text: str | None, fallback_via: str) -> str:
    if not text:
        return fallback_via
    cfg = engine.policy.current
    if len(text) > 80 and cfg.protect.useClipboardForLongText:
        ok, _ = engine.input.try_paste_text(text)
        if ok:
            return "clipboard-paste"
    engine.input.type_text(text)
    return fallback_via


def _try_pattern(fn, *args, async_on_timeout: bool = False) -> tuple[bool, str | None]:
    try:
        fn(*args)
        return True, None
    except CuaError as exc:
        if exc.code == "UIA_TIMEOUT":
            if async_on_timeout:
                return True, "async"
            raise
        if exc.code in ("UIA_ERROR", "ELEMENT_GONE"):
            return False, None
        raise


def _semantic_click(engine, el: ElementInfo, win: WindowInfo, action: str) -> str:
    atspi = engine.ws.atspi
    actions = el.actions or []
    # 1) explicit invoke
    if action == "invoke" and "invoke" in actions:
        ok, kind = _try_pattern(atspi.invoke, el, async_on_timeout=True)
        if ok:
            return "InvokePattern(async)" if kind == "async" else "InvokePattern"
    # 2) explicit pattern actions
    if action == "toggle" and "toggle" in actions:
        atspi.toggle(el)
        return "TogglePattern"
    if action == "select" and "select" in actions:
        atspi.select(el)
        return "SelectionItemPattern"
    if action == "expand" and "expand" in actions:
        atspi.expand(el)
        return "ExpandCollapsePattern"
    if action == "collapse" and "expand" in actions:
        atspi.collapse(el)
        return "ExpandCollapsePattern"
    # 3) click/invoke tries semantic patterns in order
    if action in ("click", "invoke"):
        if "invoke" in actions:
            ok, kind = _try_pattern(atspi.invoke, el, async_on_timeout=True)
            if ok:
                return "InvokePattern(async)" if kind == "async" else "InvokePattern"
        if "toggle" in actions:
            ok, _ = _try_pattern(atspi.toggle, el)
            if ok:
                return "TogglePattern"
        if "select" in actions:
            ok, _ = _try_pattern(atspi.select, el)
            if ok:
                return "SelectionItemPattern"
        if "expand" in actions and "collapsed" in (el.states or []):
            ok, _ = _try_pattern(atspi.expand, el)
            if ok:
                return "ExpandCollapsePattern"
    # 4) mouse fallback
    _activate_and_verify(engine, win)
    cx, cy = _element_center(el)
    if action == "right_click":
        engine.input.click_at(cx, cy, "right", 1)
        return "SendInput:right_click"
    if action == "middle_click":
        engine.input.click_at(cx, cy, "middle", 1)
        return "SendInput:middle_click"
    if action == "double_click":
        engine.input.click_at(cx, cy, "left", 2)
        return "SendInput:double_click"
    engine.input.click_at(cx, cy, "left", 1)
    if action in ("click", "invoke"):
        return "SendInput:mouse"
    return "SendInput:mouse(fallback)"


def _search_elements_for_text(elements, text: str) -> ElementInfo | None:
    q = text.strip().casefold()
    best = None
    best_score = -10**9
    for el in elements:
        if el.password or el.redacted or not el.enabled:
            continue
        if el.rect[2] < 2 or el.rect[3] < 2:
            continue
        if el.role == "window":
            continue
        nm = (el.name or "").casefold()
        val = (el.value or "").casefold()
        score: int | None = None
        if nm == q:
            score = 100
        else:
            if q and q in nm:
                score = 55
            if q and q in val:
                score = max(score if score is not None else 0, 20)
        if score is None:
            continue
        if any(a in ("invoke", "toggle", "select", "expand") for a in (el.actions or [])):
            score += 30
        if "click" in (el.actions or []):
            score += 5
        if el.role in ("document", "edit", "text"):
            score -= 25
        if score > best_score:
            best_score = score
            best = el
    return best


def _find_text_target(engine, ss, win: WindowInfo, text: str, approved: list[str]):
    """Returns (element_or_None, win, ocr_point_or_None)."""
    wstate = engine._get_window_state(ss, win.id)
    q = text.strip()
    el = _search_elements_for_text(list(wstate.elements.values()), text)
    if el is not None:
        return el, win, None
    cfg = engine.policy.current
    tree = engine.ws.atspi.get_tree(
        win,
        max(cfg.maxElements, 220),
        420,
        None,
        bool(cfg.protect.redactSecretsInOutput),
        bool(cfg.protect.redactEmails),
    )
    if tree is not None and tree.get("error") is None:
        engine.process_tree(ss, wstate, win, tree.get("elements", []), bool(tree.get("truncated")), int(tree.get("total_seen", 0)))
        wstate.has_observed_tree = True
        el = _search_elements_for_text(list(wstate.elements.values()), text)
        if el is not None:
            return el, win, None
    # OCR fallback
    try:
        img, region, _m = engine.ws.capture_window(win)
    except CuaError:
        raise
    except Exception:
        img = None
    if img is not None:
        try:
            lines, _lang, _ms = engine.ocr.recognize(img, region, 0, 0)
            for line in lines:
                if cfg.protect.redactSecretsInOutput:
                    if redact(line.text, bool(cfg.protect.redactEmails)) != line.text:
                        continue
                if q.casefold() not in line.text.casefold():
                    continue
                words = [w for w in (line.words or []) if w.text and w.text.strip()]
                if not words:
                    continue
                matched = [
                    w for w in words
                    if q.casefold() in w.text.casefold() or w.text.casefold() in q.casefold()
                ]
                if not matched:
                    matched = words
                minx = min(w.rect[0] for w in matched)
                miny = min(w.rect[1] for w in matched)
                maxx = max(w.rect[0] + w.rect[2] for w in matched)
                maxy = max(w.rect[1] + w.rect[3] for w in matched)
                return None, win, ((minx + maxx) // 2, (miny + maxy) // 2)
        except Exception:
            pass
    raise CuaError(
        "TEXT_NOT_FOUND",
        f'No accessible control or OCR text matching "{clean(text, 80)}" was found in {win.app}. '
        "Observe or scroll the content into view first.",
    )


# ------------------------------------------------------------------------- act
def act_impl(engine, p: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
    t_start = monotonic_ms()
    cfg = engine.policy.current
    try:
        action = str(pget(p, "action") or "").strip().lower()
        text_raw = pget(p, "text")
        text = str(text_raw) if text_raw is not None else None
        key_raw = pget(p, "key")
        key = str(key_raw) if key_raw is not None else None
        target_raw = pget(p, "target")
        target = str(target_raw) if target_raw is not None else None
        wid_raw = pget(p, "windowId")
        window_id = to_int(wid_raw) if wid_raw is not None else None
        elem_raw = pget(p, "element")
        elem_id = to_int(elem_raw) if elem_raw is not None else None
        x_raw = pget(p, "x")
        y_raw = pget(p, "y")
        x = to_int(x_raw) if x_raw is not None else None
        y = to_int(y_raw) if y_raw is not None else None
        tox_raw = pget(p, "toX")
        toy_raw = pget(p, "toY")
        tox = to_int(tox_raw) if tox_raw is not None else None
        toy = to_int(toy_raw) if toy_raw is not None else None
        amount_raw = pget(p, "amount")
        amount_p = to_int(amount_raw) if amount_raw is not None else None
        dir_raw = pget(p, "direction")
        direction = str(dir_raw).strip().lower() if dir_raw is not None else "down"
        clear_raw = pget(p, "clear")
        clear = to_bool(clear_raw) if clear_raw is not None else False
        observe_raw = pget(p, "observe")
        observe = to_bool(observe_raw) if observe_raw is not None else None
        mode_raw = pget(p, "mode")
        mode = str(mode_raw) if mode_raw is not None else "auto"
        full_raw = pget(p, "full")
        full = to_bool(full_raw) if full_raw is not None else None
        max_el_raw = pget(p, "maxElements")
        max_el = to_int(max_el_raw) if max_el_raw is not None else None
        max_w_raw = pget(p, "maxWidth")
        max_w = to_int(max_w_raw) if max_w_raw is not None else None
        settle_raw = pget(p, "settleMs")
        settle_ms_p = to_int(settle_raw) if settle_raw is not None else None
        inc_ss_raw = pget(p, "includeScreenshot")
        inc_ss = to_bool(inc_ss_raw) if inc_ss_raw is not None else None
        region_raw = pget(p, "region")
        region = [int(v) for v in region_raw] if isinstance(region_raw, (list, tuple)) else None
        tl_raw = pget(p, "textLimit")
        tl_p = to_int(tl_raw) if tl_raw is not None else None
    except Exception as exc:
        raise CuaError("BAD_PARAMS", f"Invalid parameters: {exc}")

    if not action:
        raise CuaError("BAD_ACTION", "action is required.")

    ss = engine._get_session(sid)
    el: ElementInfo | None = None
    win: WindowInfo | None = None
    if elem_id is not None:
        ref = ss.elements_by_id.get(elem_id)
        if ref is None:
            raise CuaError(
                "ELEMENT_NOT_FOUND",
                f"Element #{elem_id} is not in the current observation for this session. Call desktop_observe and use a fresh #id.",
            )
        win = engine.ws.describe_raw(ref.hwnd)
        if win is None:
            raise CuaError("WINDOW_CLOSED", "The window owning this element has closed.")
        el = ref.info
    else:
        win = engine.resolve_target(target, window_id, approved)

    engine.require_policy(win, "input", approved)
    engine.ensure_user_not_active()
    _prep_input(engine, win)

    # Snapshot windows before potentially dialog-opening actions so the
    # verification observation can auto-follow a newly appeared modal window.
    pre_windows: set[int] | None = None
    if action in ("invoke", "click", "click_text", "key", "hotkey", "expand"):
        try:
            pre_windows = {w.id for w in engine.ws.list_windows(include_hidden=True)}
        except Exception:
            pre_windows = None

    t_act = monotonic_ms()
    via = ""
    summary = ""
    if action in ("click", "double_click", "right_click", "middle_click", "invoke", "toggle", "select", "expand", "collapse"):
        if el is not None:
            via = _semantic_click(engine, el, win, action)
            summary = f'element=#{el.id} ({el.role} "{clean(el.name, 60)}")'
        else:
            if x is None or y is None:
                raise CuaError("BAD_PARAMS", f"{action} requires either element or x,y coordinates.")
            _validate_point_in_window(win, x, y)
            _activate_and_verify(engine, win)
            if action == "right_click":
                engine.input.click_at(x, y, "right", 1)
                via = "SendInput:right_click"
            elif action == "middle_click":
                engine.input.click_at(x, y, "middle", 1)
                via = "SendInput:middle_click"
            elif action == "double_click":
                engine.input.click_at(x, y, "left", 2)
                via = "SendInput:double_click"
            elif action == "click":
                engine.input.click_at(x, y, "left", 1)
                via = "SendInput:mouse"
            else:
                engine.input.click_at(x, y, "left", 1)
                via = "SendInput:mouse(fallback)"
            summary = f"at=({x},{y})"
    elif action in ("hover", "move"):
        if el is not None:
            px, py = _element_center(el)
        elif x is not None and y is not None:
            px, py = x, y
        else:
            raise CuaError("BAD_PARAMS", "hover requires element or x,y.")
        _validate_point_in_window(win, px, py)
        _activate_and_verify(engine, win)
        engine.input.move_to(px, py)
        via = "SendInput:hover"
        summary = f"at=({px},{py})"
    elif action == "focus":
        if el is None:
            raise CuaError("BAD_PARAMS", "focus requires element.")
        _activate_and_verify(engine, win)
        engine.ws.atspi.focus(el)
        via = "UIA.SetFocus"
        summary = f'element=#{el.id} ({el.role} "{clean(el.name, 60)}")'
    elif action == "scroll_into_view":
        if el is None:
            raise CuaError("BAD_PARAMS", "scroll_into_view requires element.")
        if "scroll_into_view" not in (el.actions or []):
            raise CuaError("PATTERN_UNAVAILABLE", f"Element #{el.id} does not support ScrollItemPattern.")
        engine.ws.atspi.scroll_into_view(el)
        via = "ScrollItemPattern"
        summary = f"element=#{el.id}"
    elif action == "set_value":
        if el is None:
            raise CuaError("BAD_PARAMS", "set_value requires element.")
        if text is None:
            raise CuaError("BAD_PARAMS", "set_value requires text.")
        _ensure_text_allowed(engine, text, el)
        if "set_value" in (el.actions or []) and not el.read_only:
            engine.ws.atspi.set_value(el, text)
            via = "ValuePattern"
        else:
            _activate_and_verify(engine, win)
            if "focus" in (el.actions or []):
                engine.ws.atspi.focus(el)
            else:
                cx, cy = _element_center(el)
                engine.input.click_at(cx, cy, "left", 1)
            time.sleep(0.03)
            engine.input.press_key_expression("ctrl+a")
            time.sleep(0.02)
            via = _enter_text_into_focused(engine, text, "SendInput:keyboard-fallback")
        summary = f"element=#{el.id} chars={len(text)}"
    elif action == "type":
        if text is None:
            raise CuaError("BAD_PARAMS", "type requires text.")
        _ensure_text_allowed(engine, text, el)
        _activate_and_verify(engine, win)
        if el is not None:
            if el.rect[2] > 2 and el.rect[3] > 2:
                try:
                    if "focus" in (el.actions or []):
                        engine.ws.atspi.focus(el)
                    else:
                        cx, cy = _element_center(el)
                        engine.input.click_at(cx, cy, "left", 1)
                except CuaError as exc:
                    if exc.code != "UIA_ERROR":
                        raise
                    cx, cy = _element_center(el)
                    engine.input.click_at(cx, cy, "left", 1)
                time.sleep(0.025)
        cleared = bool(clear)
        if cleared:
            engine.input.press_key_expression("ctrl+a")
            time.sleep(0.02)
            if len(text) == 0:
                engine.input.press_key_expression("delete")
                via = "SendInput:delete"
            else:
                via = _enter_text_into_focused(engine, text, "SendInput:unicode")
        else:
            via = _enter_text_into_focused(engine, text, "SendInput:unicode")
        summary = (f"element=#{el.id} " if el is not None else "") + f"chars={len(text)}" + (" cleared-first" if cleared else "")
    elif action in ("key", "hotkey"):
        if key is None or not key.strip():
            raise CuaError("BAD_PARAMS", "key requires a key expression, e.g. 'ctrl+s', 'enter', or 'tab tab enter'.")
        _activate_and_verify(engine, win)
        engine.input.press_key_expression(key)
        via = "SendInput:key"
        summary = f"key={key}"
    elif action == "scroll":
        if direction not in ("up", "down", "left", "right"):
            raise CuaError("BAD_PARAMS", "direction must be up, down, left, or right.")
        amount = int(clamp(amount_p if amount_p is not None else 3, 1, 20))
        handled = False
        if el is not None and "scroll" in (el.actions or []):
            try:
                if engine.ws.atspi.scroll(el, direction, amount):
                    via = "ScrollPattern"
                    summary = f"element=#{el.id} dir={direction} amount={amount}"
                    handled = True
            except CuaError as exc:
                if exc.code != "UIA_ERROR":
                    raise
        if not handled:
            if el is not None:
                px, py = _element_center(el)
            elif x is not None and y is not None:
                px, py = x, y
            else:
                b = win.bounds if win.bounds[2] > 0 else win.rect
                px, py = int(b[0] + b[2] // 2), int(b[1] + b[3] // 2)
            _validate_point_in_window(win, px, py)
            _activate_and_verify(engine, win)
            vertical = -amount if direction == "down" else amount if direction == "up" else 0
            horizontal = amount if direction == "right" else -amount if direction == "left" else 0
            engine.input.scroll_at(px, py, vertical, horizontal)
            via = "SendInput:wheel"
            summary = f"at=({px},{py}) dir={direction} amount={amount}"
    elif action == "drag":
        if el is not None:
            x1, y1 = _element_center(el)
        elif x is not None and y is not None:
            x1, y1 = x, y
        else:
            raise CuaError("BAD_PARAMS", "drag requires element or x,y as the start point.")
        if tox is None or toy is None:
            raise CuaError("BAD_PARAMS", "drag requires to_x and to_y.")
        _validate_point_in_window(win, x1, y1)
        _activate_and_verify(engine, win)
        engine.input.drag(x1, y1, tox, toy, "left", 300)
        via = "SendInput:drag"
        summary = f"from=({x1},{y1}) to=({tox},{toy})"
    elif action == "click_text":
        if text is None or not text.strip():
            raise CuaError("BAD_PARAMS", "click_text requires text to find.")
        found_el, found_win, ocr_pt = _find_text_target(engine, ss, win, text, approved)
        win = found_win
        if found_el is not None:
            el = found_el
            engine.require_policy(win, "input", approved)
            _prep_input(engine, win)
            _activate_and_verify(engine, win)
            via = _semantic_click(engine, el, win, "click")
            summary = f'element=#{el.id} ({el.role} "{clean(el.name, 60)}")'
        else:
            assert ocr_pt is not None
            px, py = ocr_pt
            _validate_point_in_window(win, px, py)
            _activate_and_verify(engine, win)
            engine.input.click_at(px, py, "left", 1)
            via = "OCR-click"
            summary = f"at=({px},{py}) text-chars={len(text)}"
            el = None
    else:
        raise CuaError("BAD_ACTION", f"Unknown action '{action}'. Valid actions: {VALID_ACTIONS}.")

    act_ms = monotonic_ms() - t_act
    engine.ensure_not_halted()
    default_settle = cfg.settleMs if (via.startswith("SendInput") or via.startswith("clipboard")) else min(cfg.settleMs, 60)
    settle = int(clamp(settle_ms_p if settle_ms_p is not None else default_settle, 0, 3000))
    if settle > 0:
        time.sleep(settle / 1000.0)
    engine.ensure_not_halted()

    obs: dict[str, Any] | None = None
    observe_note: str | None = None
    follow_preferred = win.id
    if pre_windows is not None and win.pid and observe is not False:
        # Give newly created windows (e.g. GTK dialogs invoked via AT-SPI) a
        # brief moment to appear so the observation follows them automatically.
        deadline = time.monotonic() + 0.14
        while True:
            cands = []
            try:
                for w in engine.ws.list_windows(include_hidden=False):
                    if w.id not in pre_windows and w.pid == win.pid and w.visible and w.bounds[2] >= 20 and w.bounds[3] >= 20:
                        cands.append(w)
            except Exception:
                cands = []
            if cands:
                cands.sort(key=lambda w: (1 if w.foreground else 0, w.bounds[2] * w.bounds[3]), reverse=True)
                follow_preferred = cands[0].id
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.012)
    if observe is not False:
        op: dict[str, Any] = {"mode": mode}
        if full is not None:
            op["full"] = full
        if max_el is not None:
            op["maxElements"] = max_el
        if max_w is not None:
            op["maxWidth"] = max_w
        if inc_ss is not None:
            op["includeScreenshot"] = inc_ss
        if region is not None:
            op["region"] = region
        if tl_p is not None:
            op["textLimit"] = tl_p

        def run_obs():
            return engine.observe_core(
                op, sid, approved, auto_follow=True, follow_pid=win.pid, preferred_hwnd=follow_preferred
            )

        try:
            try:
                obs = run_obs()
            except CuaError as exc:
                if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                    raise
                raise
            if obs is not None and (obs.get("meta") or {}).get("uiaError") is not None:
                time.sleep(0.26)
                obs = run_obs()
        except CuaError as exc:
            if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                raise
            if exc.code == "WINDOW_CLOSED":
                fg = engine.ws.foreground_window_info()
                fg_app = fg.app if fg is not None else "none"
                observe_note = f"observation: target window closed after action (foreground now: {fg_app})."
            elif exc.code == "WINDOW_MINIMIZED":
                observe_note = "observation: " + exc.message
            else:
                raise
    total_ms = monotonic_ms() - t_start
    act_ms_int = int(round(act_ms))
    total_ms_int = int(round(total_ms))
    head = f'act: {action} via {via} on {win.app} "{clean(win.title, 70)}"'
    if summary:
        head += " " + summary
    head += f" ({act_ms_int}ms act, {total_ms_int}ms total)"
    parts = [head]
    if obs is not None:
        parts.append(obs.get("text", ""))
    if observe_note:
        parts.append(observe_note)
    text_out = "\n".join(parts).rstrip()

    res: dict[str, Any] = {
        "ok": True,
        "action": action,
        "via": via,
        "app": win.app,
        "element": el.id if el is not None else None,
        "window": obs["window"] if obs is not None else win.to_dict(),
        "text": text_out,
        "meta": {
            "actMs": round(act_ms, 1),
            "totalMs": total_ms_int,
            "observation": obs.get("meta") if obs is not None else None,
        },
    }
    if obs is not None:
        if "image" in obs:
            res["image"] = obs["image"]
        res["state"] = obs.get("state")
    return res


# ---------------------------------------------------------------------- window
def window_impl(engine, p: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
    t_start = monotonic_ms()
    cfg = engine.policy.current
    try:
        action = str(pget(p, "action") or "").strip().lower()
        target_raw = pget(p, "target")
        target = str(target_raw) if target_raw is not None else None
        wid_raw = pget(p, "windowId")
        window_id = to_int(wid_raw) if wid_raw is not None else None
        x_raw, y_raw = pget(p, "x"), pget(p, "y")
        w_raw, h_raw = pget(p, "width"), pget(p, "height")
        x = to_int(x_raw) if x_raw is not None else None
        y = to_int(y_raw) if y_raw is not None else None
        w_p = to_int(w_raw) if w_raw is not None else None
        h_p = to_int(h_raw) if h_raw is not None else None
        observe_raw = pget(p, "observe")
        observe = to_bool(observe_raw) if observe_raw is not None else None
        mode_raw = pget(p, "mode")
        mode = str(mode_raw) if mode_raw is not None else "auto"
        max_el_raw = pget(p, "maxElements")
        max_el = to_int(max_el_raw) if max_el_raw is not None else None
        max_w_raw = pget(p, "maxWidth")
        max_w = to_int(max_w_raw) if max_w_raw is not None else None
        settle_raw = pget(p, "settleMs")
        settle_p = to_int(settle_raw) if settle_raw is not None else None
    except Exception as exc:
        raise CuaError("BAD_PARAMS", f"Invalid parameters: {exc}")

    if action == "activate":
        action = "focus"
    if action not in ("focus", "minimize", "maximize", "restore", "move", "resize", "set_bounds", "close"):
        raise CuaError(
            "BAD_ACTION",
            "window action must be focus, minimize, maximize, restore, move, resize, set_bounds, or close.",
        )
    win0 = engine.resolve_target(target, window_id, approved)
    engine.require_policy(win0, "input", approved)
    engine.ensure_user_not_active()
    _prep_input(engine, win0)
    follow_pid = win0.pid
    use_hwnd = win0.id
    via = ""
    detail = ""
    if action == "focus":
        if not engine.ws.activate_window(win0, 500):
            raise CuaError("FOREGROUND_FAILED", f"Could not focus {win0.app}.")
        via = "SetForegroundWindow"
    elif action == "minimize":
        engine.ws.window_minimize(win0)
        via = "ShowWindow(SW_MINIMIZE)"
    elif action == "maximize":
        try:
            engine.ws.activate_window(win0, 400)
        except Exception:
            pass
        engine.ws.window_maximize(win0)
        via = "ShowWindow(SW_SHOWMAXIMIZED)"
    elif action == "restore":
        engine.ws.window_restore(win0)
        via = "ShowWindow(SW_RESTORE)"
    elif action in ("move", "resize", "set_bounds"):
        rect = list(win0.rect)
        if win0.minimized or win0.maximized:
            try:
                engine.ws.window_restore(win0)
            except Exception:
                pass
            time.sleep(0.08)
            refreshed0 = engine.ws.describe_raw(win0.id)
            if refreshed0 is not None:
                rect = list(refreshed0.rect)
        nx = x if x is not None else rect[0]
        ny = y if y is not None else rect[1]
        nw = w_p if w_p is not None else rect[2]
        nh = h_p if h_p is not None else rect[3]
        if nw < 80 or nh < 60:
            raise CuaError("BAD_PARAMS", "width/height must be at least 80x60.")
        ok = engine.ws.window_move_resize(win0, nx, ny, nw, nh)
        if not ok:
            raise CuaError("WINDOW_MOVE_FAILED", "SetWindowPos failed.")
        via = "SetWindowPos"
        detail = f"bounds=({nx},{ny} {nw}x{nh})"
    elif action == "close":
        engine.ws.window_close(win0)
        via = "WM_CLOSE"

    settle = int(clamp(settle_p if settle_p is not None else cfg.settleMs, 0, 3000))
    if settle > 0:
        time.sleep(settle / 1000.0)
    refreshed = engine.ws.describe_raw(win0.id)
    win = refreshed if refreshed is not None else win0
    win_effective = refreshed  # may be None when closed

    obs: dict[str, Any] | None = None
    observe_note: str | None = None
    if observe is not False:
        op: dict[str, Any] = {"mode": mode}
        if max_el is not None:
            op["maxElements"] = max_el
        if max_w is not None:
            op["maxWidth"] = max_w
        try:
            obs = engine.observe_core(
                op, sid, approved, auto_follow=True, follow_pid=follow_pid, preferred_hwnd=use_hwnd
            )
        except CuaError as exc:
            if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                raise
            if exc.code == "WINDOW_CLOSED":
                observe_note = "observation: window closed."
            elif exc.code == "WINDOW_MINIMIZED":
                observe_note = "observation: " + exc.message
            else:
                raise
    total_ms = monotonic_ms() - t_start
    head = f'window: {action} via {via} on {win0.app} "{clean(win0.title, 70)}" hwnd={use_hwnd}'
    if detail:
        head += " " + detail
    if refreshed is not None:
        r = refreshed.rect
        head += (
            f" -> rect={r[0]},{r[1]},{r[2]},{r[3]} minimized={refreshed.minimized} maximized={refreshed.maximized}"
        )
    head += f" ({int(round(total_ms))}ms total)"
    parts = [head]
    if obs is not None:
        parts.append(obs.get("text", ""))
    if observe_note:
        parts.append(observe_note)
    text_out = "\n".join(parts).rstrip()
    final_win = obs["window"] if obs is not None else (refreshed.to_dict() if refreshed is not None else win0.to_dict())
    res: dict[str, Any] = {
        "ok": True,
        "action": action,
        "via": via,
        "app": win0.app,
        "text": text_out,
        "window": final_win,
        "meta": {"totalMs": int(round(total_ms))},
    }
    if obs is not None:
        if "image" in obs:
            res["image"] = obs["image"]
        res["state"] = obs.get("state")
    return res


# ---------------------------------------------------------------------- launch
LAUNCH_ALIASES: dict[str, list[str]] = {
    "editor": ["cosmic-edit", "gedit", "gnome-text-editor", "kate", "mousepad", "pluma", "xed"],
    "notepad": ["cosmic-edit", "gedit", "gnome-text-editor", "kate", "mousepad", "pluma", "xed"],
    "paint": ["krita", "gimp", "mypaint", "cosmic-draw"],
    "mspaint": ["krita", "gimp", "mypaint", "cosmic-draw"],
    "calculator": ["gnome-calculator", "kcalc", "qalculate-gtk", "cosmic-calculator"],
    "calc": ["gnome-calculator", "kcalc", "qalculate-gtk", "cosmic-calculator"],
    "settings": ["cosmic-settings", "gnome-control-center", "systemsettings"],
    "systemsettings": ["cosmic-settings", "gnome-control-center", "systemsettings"],
    "firefox": ["firefox", "firefox-esr"],
    "chromium": ["chromium", "chromium-browser"],
    "chrome": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
    "edge": ["microsoft-edge", "microsoft-edge-stable"],
    "msedge": ["microsoft-edge", "microsoft-edge-stable"],
    "files": ["cosmic-files", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm"],
    "explorer": ["cosmic-files", "nautilus", "dolphin", "thunar", "nemo", "pcmanfm"],
    "terminal": ["cosmic-term", "gnome-terminal", "konsole", "kitty", "alacritty", "xterm"],
    "term": ["cosmic-term", "gnome-terminal", "konsole", "kitty", "alacritty", "xterm"],
}


def _resolve_launch_target(app: str) -> tuple[str, str, list[str]]:
    """Returns (exe_name, start_file, command)."""
    raw = app.strip()
    if not raw:
        raise CuaError("BAD_PARAMS", "app is required (name such as editor, firefox, or an absolute executable path).")
    key = raw.lower()
    if key.endswith(".exe"):
        key = key[:-4]
    alias_candidates = LAUNCH_ALIASES.get(key)
    if alias_candidates is not None:
        for cand in alias_candidates:
            found = shutil.which(cand)
            if found:
                return os.path.basename(found), found, [found]
        raise CuaError(
            "APP_NOT_FOUND",
            f"Could not resolve application '{app}'. None of the known launch candidates are on PATH ({', '.join(alias_candidates)}).",
        )
    expanded = os.path.expandvars(os.path.expanduser(raw))
    if os.path.isfile(expanded):
        if not os.access(expanded, os.X_OK):
            raise CuaError("LAUNCH_FAILED", f"Failed to launch {os.path.basename(expanded)}: Permission denied")
        return os.path.basename(expanded), expanded, [expanded]
    if "/" in raw or "\\" in raw or raw.lower().endswith(".exe"):
        raise CuaError(
            "APP_NOT_FOUND",
            f"Executable not found: '{raw}'. Provide an absolute path to an existing executable or a known app name.",
        )
    found = shutil.which(raw)
    if found:
        return os.path.basename(found), found, [found]
    if raw.lower().endswith(".exe"):
        found = shutil.which(key)
        if found:
            return os.path.basename(found), found, [found]
    raise CuaError(
        "APP_NOT_FOUND",
        f"Could not resolve application '{app}'. Use a known alias, an executable name on PATH, or an absolute executable path.",
    )


def launch_impl(engine, p: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
    t_start = monotonic_ms()
    try:
        app_raw = pget(p, "app")
        app = str(app_raw) if app_raw is not None else ""
        args_raw = pget(p, "args")
        args_str = str(args_raw) if args_raw is not None else ""
        wd_raw = pget(p, "workingDirectory")
        working_dir = str(wd_raw).strip() if wd_raw is not None else ""
        wait_raw = pget(p, "waitMs")
        wait_p = to_int(wait_raw) if wait_raw is not None else None
        observe_raw = pget(p, "observe")
        observe = to_bool(observe_raw) if observe_raw is not None else None
        max_w_raw = pget(p, "maxWidth")
        max_w = to_int(max_w_raw) if max_w_raw is not None else None
        mode_raw = pget(p, "mode")
        mode = str(mode_raw) if mode_raw is not None else "auto"
    except Exception as exc:
        raise CuaError("BAD_PARAMS", f"Invalid parameters: {exc}")
    if not app.strip():
        raise CuaError("BAD_PARAMS", "app is required.")
    exe_name, start_file, command = _resolve_launch_target(app)
    if args_str.strip():
        try:
            command = command + shlex.split(args_str)
        except Exception:
            command = command + args_str.split()
    # Policy check
    eff, rule = engine.policy.evaluate(exe_name, "input", approved)
    reason = rule.reason if rule is not None else None
    if eff == "deny":
        suffix = f": {reason}" if reason else "."
        raise CuaError(
            "APP_DENIED",
            f"Application '{exe_name}' is blocked for launch/input by policy{suffix}",
            {"app": exe_name, "effect": "deny", "reason": reason},
        )
    if eff == "ask":
        raise CuaError(
            "APPROVAL_REQUIRED",
            f"Application '{exe_name}' requires approval before launch.",
            {"app": exe_name, "effect": "ask", "capability": "input", "reason": reason},
        )
    engine.ensure_not_halted()
    engine.ensure_user_not_active()
    try:
        proc = subprocess.Popen(
            command,
            cwd=working_dir if working_dir else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        pid = int(proc.pid)
    except Exception as exc:
        paths_log = engine.ensure_dirs_log
        paths_log(f"launch: Popen failed: {exc}")
        raise CuaError("LAUNCH_FAILED", f"Failed to launch {exe_name}: {exc}")
    wait_ms = int(clamp(wait_p if wait_p is not None else 5000, 300, 15000))
    expected = normalize_app(exe_name)
    before = {w.id for w in engine.ws.list_windows(include_hidden=True)}
    t_wait = monotonic_ms()
    hwnd = 0
    found_win: WindowInfo | None = None
    last_check_ms = 0.0
    while (monotonic_ms() - t_wait) < wait_ms:
        engine.ensure_not_halted()
        cands = []
        for idx, w in enumerate(engine.ws.list_windows(include_hidden=False)):
            r = w.rect
            if r[2] < 160 or r[3] < 100 or not (w.title or "").strip():
                continue
            app_norm = normalize_app(w.app)
            if app_norm == expected or (pid and w.pid == pid) or (app_norm and expected and (app_norm in expected or expected in app_norm)):
                score = 0
                if w.foreground:
                    score += 100
                if w.id not in before:
                    score += 10
                cands.append((score, r[2] * r[3], -idx, w))
        if cands:
            cands.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
            w = cands[0][3]
            time.sleep(0.12)
            still = engine.ws.describe_raw(w.id)
            if still is not None and still.visible:
                found_win = still
                hwnd = still.id
                break
            time.sleep(0.085)
            continue
        time.sleep(0.06)
    waited_ms = monotonic_ms() - t_wait
    if found_win is None:
        return {
            "ok": True,
            "action": "launch",
            "app": exe_name,
            "launched": True,
            "windowFound": False,
            "text": (
                f"launch: started {exe_name}{f' pid={pid}' if pid else ''} via {start_file}, "
                f"but no visible top-level window appeared within {int(round(waited_ms))}ms. "
                f"Use desktop_wait for='window' target='{exe_name}' or desktop_windows to check."
            ),
            "meta": {"launchMs": int(round(waited_ms)), "pid": pid},
        }
    engine.ws.activate_window(found_win, 500)
    time.sleep(0.2)
    win = engine.ws.describe_raw(hwnd)
    if win is None:
        raise CuaError("WINDOW_CLOSED", "Launched window closed immediately.")
    obs: dict[str, Any] | None = None
    if observe is not False:
        op: dict[str, Any] = {"mode": mode}
        if max_w is not None:
            op["maxWidth"] = max_w
        try:
            obs = engine.observe_core(
                op, sid, approved, auto_follow=True, follow_pid=win.pid, preferred_hwnd=hwnd, activity_label="observe"
            )
        except CuaError as exc:
            if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                raise
            obs = None
    total_ms = monotonic_ms() - t_start
    text_out = f"launch: started {win.app} pid={win.pid} hwnd={hwnd} via {start_file} in {int(round(waited_ms))}ms"
    if obs is not None:
        text_out += "\n" + obs.get("text", "")
    res: dict[str, Any] = {
        "ok": True,
        "action": "launch",
        "app": win.app,
        "launched": True,
        "windowFound": True,
        "window": obs["window"] if obs is not None else win.to_dict(),
        "text": text_out,
        "meta": {
            "launchMs": int(round(waited_ms)),
            "totalMs": int(round(total_ms)),
            "pid": pid,
            "observation": obs.get("meta") if obs is not None else None,
        },
    }
    if obs is not None:
        if "image" in obs:
            res["image"] = obs["image"]
        res["state"] = obs.get("state")
    return res


# ------------------------------------------------------------------------ wait
def wait_impl(engine, p: dict[str, Any], sid: str, approved: list[str]) -> dict[str, Any]:
    t_start = monotonic_ms()
    cfg = engine.policy.current
    try:
        wait_for = str(pget(p, "for") if pget(p, "for") is not None else "text").strip().lower()
        if wait_for == "timeout":
            wait_for = "time"
        target_raw = pget(p, "target")
        target = str(target_raw) if target_raw is not None else None
        wid_raw = pget(p, "windowId")
        window_id = to_int(wid_raw) if wid_raw is not None else None
        text_raw = pget(p, "text")
        text = str(text_raw) if text_raw is not None else None
        ocr_raw = pget(p, "ocr")
        ocr_flag = to_bool(ocr_raw) if ocr_raw is not None else False
        timeout_raw = pget(p, "timeoutMs")
        timeout_p = to_int(timeout_raw) if timeout_raw is not None else None
        poll_raw = pget(p, "pollMs")
        poll_p = to_int(poll_raw) if poll_raw is not None else None
        region_raw = pget(p, "region")
        region = [int(v) for v in region_raw] if isinstance(region_raw, (list, tuple)) and len(region_raw) == 4 else None
        observe_raw = pget(p, "observe")
        observe = to_bool(observe_raw) if observe_raw is not None else None
        full_raw = pget(p, "full")
        full = to_bool(full_raw) if full_raw is not None else None
        mode_raw = pget(p, "mode")
        mode = str(mode_raw) if mode_raw is not None else "auto"
        max_el_raw = pget(p, "maxElements")
        max_el = to_int(max_el_raw) if max_el_raw is not None else None
        max_w_raw = pget(p, "maxWidth")
        max_w = to_int(max_w_raw) if max_w_raw is not None else None
        inc_ss_raw = pget(p, "includeScreenshot")
        inc_ss = to_bool(inc_ss_raw) if inc_ss_raw is not None else None
    except Exception as exc:
        raise CuaError("BAD_PARAMS", f"Invalid parameters: {exc}")

    if wait_for not in ("text", "window", "change", "time", "focus"):
        raise CuaError("BAD_WAIT", "for must be text, window, change, time, or focus.")
    timeout_ms = int(clamp(timeout_p if timeout_p is not None else 5000, 10, 60000))
    poll_ms = int(clamp(poll_p if poll_p is not None else 110, 40, 1000))

    ss = engine._get_session(sid)

    if wait_for == "time":
        elapsed = 0.0
        while elapsed < timeout_ms:
            engine.ensure_not_halted()
            chunk = min(100.0, timeout_ms - elapsed)
            time.sleep(chunk / 1000.0)
            elapsed = monotonic_ms() - t_start
        obs = None
        if (target is not None and target.strip()) or window_id is not None:
            if observe is not False:
                op: dict[str, Any] = {}
                if target is not None:
                    op["target"] = target
                if window_id is not None:
                    op["windowId"] = window_id
                op["mode"] = mode
                if full is not None:
                    op["full"] = full
                if max_el is not None:
                    op["maxElements"] = max_el
                if max_w is not None:
                    op["maxWidth"] = max_w
                if inc_ss is not None:
                    op["includeScreenshot"] = inc_ss
                obs = engine.observe_core(op, sid, approved)
        text_out = f"wait_for time: waited {timeout_ms}ms"
        if obs is not None:
            text_out += "\n" + obs.get("text", "")
        res: dict[str, Any] = {
            "ok": True,
            "action": "wait_time",
            "satisfied": True,
            "waitedMs": timeout_ms,
            "text": text_out,
        }
        if obs is not None:
            if "image" in obs:
                res["image"] = obs["image"]
            res["state"] = obs.get("state")
            res["window"] = obs.get("window")
        return res

    win: WindowInfo | None = None
    follow_pid = 0
    baseline = None
    baseline_w = 0
    baseline_h = 0
    baseline_region = None
    if wait_for != "window":
        win = engine.resolve_target(target, window_id, approved)
        engine.require_policy(win, "observe", approved)
        follow_pid = win.pid
        if wait_for == "change":
            try:
                img, reg, _m = engine.ws.capture_window(win)
            except CuaError as exc:
                raise CuaError(exc.code, "Cannot wait for visual change: " + exc.message)
            st = engine._get_window_state(ss, win.id)
            st.last_pixels = img.data
            st.last_w = img.width
            st.last_h = img.height
            st.last_region = list(reg)
            baseline = img.data
            baseline_w = img.width
            baseline_h = img.height
            baseline_region = list(reg)
        if wait_for == "text" and (text is None or text == ""):
            raise CuaError("BAD_PARAMS", "wait for='text' requires text.")
    else:
        if (not target or not target.strip()) and (not text or not text.strip()):
            raise CuaError(
                "BAD_PARAMS",
                "wait for='window' requires target (app/title match) and/or text (title substring).",
            )

    t_wait = monotonic_ms()
    satisfied = False
    detail = ""
    found_window: WindowInfo | None = None
    found_pid = 0
    found_hwnd = 0
    while (monotonic_ms() - t_wait) < timeout_ms:
        engine.ensure_not_halted()
        try:
            if wait_for == "text":
                assert win is not None and text is not None
                q = text
                tree = engine.ws.atspi.get_tree(
                    win,
                    240,
                    int(clamp(len(q) + 80, 200, 2000)),
                    None,
                    bool(cfg.protect.redactSecretsInOutput),
                    bool(cfg.protect.redactEmails),
                )
                matched = False
                if tree is not None and tree.get("error") is None:
                    ql = q.casefold()
                    for el in tree.get("elements", []):
                        if el.password or el.redacted:
                            continue
                        if ql in (el.name or "").casefold() or ql in (el.value or "").casefold():
                            satisfied = True
                            detail = "text appeared (UI Automation)"
                            matched = True
                            break
                if not matched and ocr_flag:
                    try:
                        img, reg, _m = engine.ws.capture_window(win)
                        lines, _lang, _ms = engine.ocr.recognize(img, reg, 0, 0)
                        ql = q.casefold()
                        for line in lines:
                            if cfg.protect.redactSecretsInOutput:
                                if redact(line.text, bool(cfg.protect.redactEmails)) != line.text:
                                    continue
                            if ql in line.text.casefold():
                                satisfied = True
                                detail = "text appeared (OCR)"
                                break
                    except CuaError:
                        pass
            elif wait_for == "focus":
                assert win is not None
                fg = engine.ws.foreground_window_info()
                if fg is not None and ((win.pid and fg.pid == win.pid) or fg.id == win.id):
                    satisfied = True
                    detail = "target application is foreground"
            elif wait_for == "change":
                assert win is not None
                w2 = engine.resolve_target(
                    None, None, approved, auto_follow=True, follow_pid=follow_pid, preferred_hwnd=win.id
                )
                try:
                    img, reg, _m = engine.ws.capture_window(w2)
                    changed = (
                        img.width != baseline_w
                        or img.height != baseline_h
                        or reg != baseline_region
                        or diff_images(baseline, baseline_w, baseline_h, img.data, img.width, img.height).changed_cells > 0
                    )
                    if changed:
                        satisfied = True
                        detail = "screen content changed"
                except CuaError as exc:
                    if exc.code == "WINDOW_CLOSED":
                        detail = "target window closed"
                        break
                    raise
            elif wait_for == "window":
                windows = engine.ws.list_windows(include_hidden=False)
                t_match = (target or "").strip().lower()
                txt_match = (text or "").strip().lower()
                matches = []
                for idx, w in enumerate(windows):
                    if t_match:
                        app_n = normalize_app(w.app)
                        t_no = t_match[:-4] if t_match.endswith(".exe") else t_match
                        app_no = app_n[:-4] if app_n.endswith(".exe") else app_n
                        if not (app_n == t_match or app_no == t_no or t_match in (w.title or "").lower()):
                            continue
                    if txt_match and txt_match not in (w.title or "").lower():
                        continue
                    matches.append((idx, w))
                if matches:
                    matches.sort(key=lambda it: (0 if it[1].foreground else 1, it[0]))
                    info = engine.ws.describe_raw(matches[0][1].id)
                    if info is not None:
                        engine.require_policy(info, "observe", approved)
                        satisfied = True
                        found_window = info
                        found_pid = info.pid
                        found_hwnd = info.id
                        detail = f'window appeared: {info.app} "{clean(info.title, 60)}" hwnd={info.id}'
                        break
        except CuaError as exc:
            if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                raise
            detail = exc.message
        if satisfied:
            break
        time.sleep(poll_ms / 1000.0)
    waited_actual = monotonic_ms() - t_wait

    obs = None
    observe_note: str | None = None
    if observe is not False:
        op: dict[str, Any] = {"mode": mode}
        if wait_for != "window":
            if target is not None:
                op["target"] = target
            if window_id is not None:
                op["windowId"] = window_id
            if region is not None:
                op["region"] = region
        if full is not None:
            op["full"] = full
        if max_el is not None:
            op["maxElements"] = max_el
        if max_w is not None:
            op["maxWidth"] = max_w
        if inc_ss is not None:
            op["includeScreenshot"] = inc_ss
        try:
            if wait_for == "window":
                if found_window is not None:
                    obs = engine.observe_core(
                        op, sid, approved, auto_follow=True, follow_pid=found_pid, preferred_hwnd=found_hwnd
                    )
            else:
                obs = engine.observe_core(
                    op, sid, approved, auto_follow=True, follow_pid=follow_pid, preferred_hwnd=win.id if win else 0
                )
        except CuaError as exc:
            if exc.code in ("APPROVAL_REQUIRED", "APP_DENIED", "HALTED"):
                raise
            if exc.code in ("WINDOW_CLOSED", "WINDOW_MINIMIZED"):
                detail += ("; " if detail else "") + exc.message
            else:
                raise
    total_ms = monotonic_ms() - t_start
    status_word = "satisfied" if satisfied else "timed out"
    text_out = f"wait_for {wait_for}: {status_word} after {int(round(waited_actual))}ms"
    if detail:
        text_out += f" \u2014 {clean(detail, 200)}"
    if obs is not None:
        text_out += "\n" + obs.get("text", "")
    res: dict[str, Any] = {
        "ok": True,
        "action": "wait_for:" + wait_for,
        "satisfied": bool(satisfied),
        "waitedMs": int(round(waited_actual)),
        "text": text_out,
        "meta": {"totalMs": int(round(total_ms)), "observation": obs.get("meta") if obs is not None else None},
    }
    if obs is not None:
        if "image" in obs:
            res["image"] = obs["image"]
        if "state" in obs:
            res["state"] = obs["state"]
        if "window" in obs:
            res["window"] = obs["window"]
    elif found_window is not None:
        res["window"] = found_window.to_dict()
    return res
