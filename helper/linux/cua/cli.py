"""CLI entrypoint (serve/ensure/call/status/...), mirroring helper/Program.cs."""

from __future__ import annotations

import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import PRODUCT, VERSION, paths
from .policy import ensure_default_policy_file
from .server import RpcServer
from .util import CuaError, get_ci, json_compact, json_pretty

HELP_TEXT = """OpenCode computer-use desktop helper (Linux)
  serve [--port N]                 Run the persistent helper
  ensure [--port N]                Ensure the helper is running
  call <method> <json> [--port N] [--session S] [--image-out FILE] [--text-only] [--params-file FILE]
  status | estop | resume | policy | release [--port N]
  install-policy [--force]         Write default app-scoped policy.json
  version
"""


def arg_int(args: list[str], name: str, default: int = 0) -> int:
    lower = name.lower()
    for i, a in enumerate(args):
        al = a.lower()
        if al == lower and i + 1 < len(args):
            try:
                return int(args[i + 1])
            except Exception:
                return default
        if al.startswith(lower + "="):
            try:
                return int(a.split("=", 1)[1])
            except Exception:
                return default
    return default


def arg_str(args: list[str], name: str) -> str | None:
    lower = name.lower()
    for i, a in enumerate(args):
        al = a.lower()
        if al == lower and i + 1 < len(args):
            return args[i + 1]
        if al.startswith(lower + "="):
            return a.split("=", 1)[1]
    return None


def has_flag(args: list[str], name: str) -> bool:
    return any(a.lower() == name.lower() for a in args)


def _read_policy_port() -> int | None:
    try:
        p = paths.policy_path()
        if not os.path.isfile(p):
            return None
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            v = get_ci(raw, "port")
            if isinstance(v, (int, float)) and 0 < int(v) <= 65535:
                return int(v)
    except Exception:
        pass
    return None


def resolve_port(args: list[str]) -> int:
    p = arg_int(args, "--port", 0)
    if p > 0:
        return p
    try:
        e = int(os.environ.get("OPENCODE_CUA_PORT", "0"))
        if e > 0:
            return e
    except Exception:
        pass
    pp = _read_policy_port()
    if pp:
        return pp
    return 47839


def _opener_no_proxy() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def health_async(port: int, timeout_ms: int = 1200) -> dict[str, Any] | None:
    try:
        url = f"http://127.0.0.1:{port}/health"
        req = urllib.request.Request(url, method="GET")
        with _opener_no_proxy().open(req, timeout=max(0.1, timeout_ms / 1000.0)) as r:
            if r.status < 200 or r.status >= 300:
                return None
            data = json.loads(r.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("product") == PRODUCT:
                return data
    except Exception:
        return None
    return None


def ensure_daemon_async(port: int) -> dict[str, Any]:
    ensure_default_policy_file()
    h = health_async(port, 1200)
    if h is not None:
        return {"ok": True, "started": False, "port": port, "pid": int(h.get("pid") or 0)}
    # Port in use probe
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=0.25)
        s.close()
        raise CuaError(
            "PORT_IN_USE",
            f"Port {port} is already in use by another process. Set a different port in policy.json or plugin options.",
        )
    except CuaError:
        raise
    except Exception:
        pass
    # Spawn daemon
    exe = os.path.abspath(sys.argv[0])
    if not os.path.isfile(exe):
        exe = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "desktop-helper"))
    cmd = [sys.executable, exe, "serve", "--port", str(port)]
    env = dict(os.environ)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            cwd=os.path.dirname(exe) or None,
            env=env,
        )
    except Exception as exc:
        raise CuaError("START_FAILED", f"Could not start the desktop helper process: {exc}")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 9.0:
        time.sleep(0.1)
        h = health_async(port, 600)
        if h is not None:
            return {"ok": True, "started": True, "port": port, "pid": int(h.get("pid") or proc.pid)}
        if proc.poll() is not None and time.monotonic() - t0 > 1.5:
            break
    raise CuaError("START_FAILED", f"Desktop helper did not become healthy on port {port}. See {paths.log_path()}.")


def rpc_raw_async(port: int, method: str, params: dict[str, Any] | None, session: str, timeout: float = 120.0) -> Any:
    token = paths.load_or_create_token()
    url = f"http://127.0.0.1:{port}/rpc"
    body = json_compact({"method": method, "params": params if params is not None else {}, "session": session}).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "X-CUA-Token": token})
    try:
        with _opener_no_proxy().open(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", errors="replace")
            try:
                return json.loads(text)
            except Exception:
                raise CuaError("BAD_JSON", text)
    except urllib.error.HTTPError as e:
        text = ""
        try:
            text = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise CuaError(f"HTTP_{e.code}", text)
    except CuaError:
        raise
    except Exception as exc:
        raise CuaError("TRANSPORT", str(exc))


def sanitize_for_console(node: Any, image_out: str | None) -> Any:
    if isinstance(node, dict):
        img = node.get("image")
        if isinstance(img, dict) and isinstance(img.get("data"), str):
            data = img["data"]
            if image_out:
                raw = base64.b64decode(data)
                with open(image_out, "wb") as f:
                    f.write(raw)
                img["data"] = f"[saved {len(raw)} bytes to {image_out}]"
            else:
                img["data"] = f"[base64 image omitted: {len(data)} chars; use --image-out <file> to save]"
    return node


def _cmd_serve(args: list[str]) -> int:
    port = resolve_port(args)
    ensure_default_policy_file()
    from .engine import Engine

    token = paths.load_or_create_token()
    engine = Engine(port)
    server = RpcServer(port, engine, token)
    server.start()
    print(f"OpenCode desktop helper v{VERSION} listening on 127.0.0.1:{port} pid={os.getpid()}", flush=True)
    stop_evt = threading.Event()

    def on_sig(signum, frame):
        stop_evt.set()

    try:
        signal.signal(signal.SIGINT, on_sig)
        signal.signal(signal.SIGTERM, on_sig)
    except Exception:
        pass
    while not stop_evt.is_set():
        time.sleep(0.25)
    server.stop()
    return 0


def _cmd_ensure(args: list[str]) -> int:
    port = resolve_port(args)
    res = ensure_daemon_async(port)
    print(json_compact(res), flush=True)
    return 0


def _cmd_call(args: list[str]) -> int:
    # args[0] is the command "call"
    rest = args[1:]
    if len(rest) < 1:
        raise CuaError(
            "USAGE",
            "call requires a method: desktop-helper call observe '{\"target\":\"firefox\"}' [--port N] [--session S] [--image-out file]",
        )
    method = rest[0]
    params_text = ""
    params_file = arg_str(rest, "--params-file")
    if params_file:
        try:
            with open(params_file, "r", encoding="utf-8") as f:
                params_text = f.read()
        except Exception as exc:
            raise CuaError("BAD_JSON", f"Invalid JSON params: {exc}")
    else:
        for i in range(1, len(rest)):
            a = rest[i]
            if a.startswith("{"):
                params_text = a
                if i + 1 < len(rest) and not rest[i + 1].startswith("--") and rest[i + 1].endswith("}"):
                    params_text = params_text + " " + rest[i + 1]
                break
    if not params_text.strip():
        params: dict[str, Any] = {}
    else:
        try:
            params = json.loads(params_text)
        except Exception as exc:
            raise CuaError("BAD_JSON", f"Invalid JSON params: {exc}")
    port = resolve_port(rest)
    session = arg_str(rest, "--session") or "cli"
    ensure_daemon_async(port)
    out = rpc_raw_async(port, method, params if isinstance(params, dict) else {}, session)
    image_out = arg_str(rest, "--image-out")
    out = sanitize_for_console(out, image_out)
    if has_flag(rest, "--text-only") and isinstance(out, dict) and isinstance(out.get("text"), str):
        print(out["text"])
    else:
        print(json_pretty(out))
    return 0


def _cmd_estop(args: list[str]) -> int:
    port = resolve_port(args)
    h = health_async(port, 1200)
    if h is None:
        print("Desktop helper is not running; nothing to stop.", file=sys.stderr)
        return 1
    token = paths.load_or_create_token()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/stop",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json", "X-CUA-Token": token},
    )
    try:
        with _opener_no_proxy().open(req, timeout=5) as r:
            text = r.read().decode("utf-8", errors="replace")
            try:
                node = json.loads(text)
            except Exception:
                node = {"ok": True, "text": text}
            print(json_pretty(sanitize_for_console(node, None)))
            return 0
    except Exception as exc:
        raise CuaError("HTTP_ERROR", str(exc))


def _cmd_control_like(cmd: str, args: list[str]) -> int:
    port = resolve_port(args)
    ensure_daemon_async(port)
    out = rpc_raw_async(port, "control", {"action": cmd}, "cli")
    print(json_pretty(sanitize_for_console(out, None)))
    return 0


def _cmd_install_policy(args: list[str]) -> int:
    paths.ensure_dirs()
    p = paths.policy_path()
    force = has_flag(args, "--force")
    if os.path.exists(p) and not force:
        print(f"Policy already exists: {p} (use --force to overwrite)")
        return 0
    if os.path.exists(p) and force:
        try:
            shutil.copyfile(p, p + ".bak")
        except Exception:
            pass
        try:
            os.unlink(p)
        except OSError:
            pass
    ensure_default_policy_file()
    print(f"Wrote default policy: {p}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].strip("-").lower() if argv else "serve"
    try:
        if cmd == "serve":
            return _cmd_serve(argv)
        if cmd == "ensure":
            return _cmd_ensure(argv)
        if cmd == "call":
            return _cmd_call(argv)
        if cmd in ("estop", "stop"):
            return _cmd_estop(argv)
        if cmd in ("status", "resume", "policy", "release"):
            return _cmd_control_like(cmd, argv)
        if cmd == "install-policy":
            return _cmd_install_policy(argv)
        if cmd == "version":
            print(VERSION)
            return 0
        if cmd == "help":
            print(HELP_TEXT, end="")
            return 0
        print(HELP_TEXT, end="")
        return 2
    except CuaError as exc:
        print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
