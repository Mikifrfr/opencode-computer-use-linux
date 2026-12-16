"""Small direct RPC client used by tests/benchmarks. Not part of the OpenCode tool path."""
import base64
import json
import os
import pathlib
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
PORT = int(os.environ.get("OPENCODE_CUA_PORT", "47839"))


def default_state_dir():
    override = os.environ.get("OPENCODE_CUA_STATE_DIR")
    if override:
        return pathlib.Path(override)
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
        return pathlib.Path(local) / "opencode-computer-use"
    data_home = os.environ.get("XDG_DATA_HOME") or str(pathlib.Path.home() / ".local" / "share")
    return pathlib.Path(data_home) / "opencode-computer-use"


STATE = default_state_dir()
TOKEN = (STATE / "token").read_text().strip()
TMP = pathlib.Path(os.environ.get("OPENCODE_CUA_TMP", pathlib.Path(tempfile.gettempdir()) / "opencode-cua-test"))
TMP.mkdir(parents=True, exist_ok=True)
_approvals = []


def rpc(method, params=None, session="test", timeout=30, approved=None, raise_error=False):
    payload = {"method": method, "params": params or {}, "session": session}
    apps = list(approved if approved is not None else _approvals)
    if apps:
        payload["approvedApps"] = apps
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/rpc", data=data, headers={"Content-Type": "application/json", "X-CUA-Token": TOKEN})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read())
    except Exception as e:
        out = {"ok": False, "error": {"code": "TRANSPORT", "message": f"{type(e).__name__}: {e}"}, "_transport": True}
    out["_client_ms"] = round((time.perf_counter() - t) * 1000, 1)
    if not out.get("ok") and raise_error:
        raise RuntimeError(out.get("error"))
    return out


def save_image(out, name=None):
    img = out.get("image")
    if not img:
        return None
    path = TMP / (name or f"img_{time.time_ns()}.jpg")
    path.write_bytes(base64.b64decode(img["data"]))
    return path


def show(out, text_limit=1500, save=None, text_tail=True):
    img = out.get("image")
    meta = out.get("meta") or {}
    obs_meta = meta.get("observation") if isinstance(meta, dict) and isinstance(meta.get("observation"), dict) else meta
    print(f"ok={out.get('ok')} transport={out.get('_transport', False)} client={out.get('_client_ms')}ms meta={json.dumps(obs_meta, ensure_ascii=False)[:420]}")
    if not out.get("ok"):
        print("ERROR:", json.dumps(out.get("error"), ensure_ascii=False)[:800])
        return
    text = out.get("text") or ""
    if len(text) > text_limit:
        text = ("…" + text[-text_limit:]) if text_tail else (text[:text_limit] + "…")
    print(text)
    if img:
        p = save_image(out, save)
        print(f"IMAGE {p} bytes={len(base64.b64decode(img['data']))} {img.get('width')}x{img.get('height')} region={img.get('region')} full={img.get('fullImage')} changed={img.get('changedCells')}/{img.get('totalCells')}")


def approve(out, session="test"):
    """Mimic the OpenCode plugin: when helper asks for app approval, add approval and retry (the plugin uses ctx.permission.assert)."""
    err = out.get("error") or {}
    if err.get("code") == "APPROVAL_REQUIRED" and err.get("app"):
        _approvals.append(err["app"])
        return True
    return False


def call_auto(method, params=None, session="test", timeout=30, text_limit=1500, save=None):
    for attempt in range(3):
        out = rpc(method, params, session=session, timeout=timeout)
        if approve(out, session):
            print(f"[permission] would ask OpenCode for app={out['error'].get('app')} capability={out['error'].get('capability')}; retrying with approval")
            continue
        show(out, text_limit=text_limit, save=save)
        return out
    return out
