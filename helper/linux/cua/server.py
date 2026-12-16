"""HTTP JSON-RPC server (mirrors helper/Server.cs security and routing)."""

from __future__ import annotations

import hmac
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import PRODUCT, VERSION, paths
from .util import CuaError, get_ci, json_compact, pget, utc_iso

MAX_BODY = 24_000_000
REASON = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    413: "Payload Too Large",
    431: "Request Header Fields Too Large",
}


class RpcServer:
    def __init__(self, port: int, engine: Any, token: str) -> None:
        self.port = int(port)
        self.engine = engine
        self.token = token
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # silence default stderr logging
                return

            def version_string(self):
                return "opencode-computer-use"

            def _read_body(self, length: int) -> bytes:
                data = b""
                while len(data) < length:
                    chunk = self.rfile.read(length - len(data))
                    if not chunk:
                        break
                    data += chunk
                return data

            def _send_json(self, status: int, obj: Any) -> None:
                body = json_compact(obj).encode("utf-8")
                try:
                    self.send_response(status, REASON.get(status, "Error"))
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                except Exception:
                    pass
                self.close_connection = True

            def _err(self, status: int, code: str, message: str) -> None:
                self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

            def _handle(self, method: str) -> None:
                # Security filters: reject any Origin, validate Host if present.
                if self.headers.get("Origin") is not None:
                    self._err(403, "FORBIDDEN", "Cross-origin requests are not allowed.")
                    return
                host = self.headers.get("Host")
                if host is not None:
                    h = host.split(":", 1)[0].strip().lower()
                    if h not in ("127.0.0.1", "localhost"):
                        self._err(403, "FORBIDDEN", "Invalid Host header.")
                        return
                cl_raw = self.headers.get("Content-Length")
                length = 0
                if cl_raw is not None:
                    try:
                        length = int(cl_raw.strip())
                    except Exception:
                        self._err(413, "BAD_REQUEST", "Invalid or too large Content-Length.")
                        return
                    if length < 0 or length > MAX_BODY:
                        self._err(413, "BAD_REQUEST", "Invalid or too large Content-Length.")
                        return
                body = self._read_body(length) if length > 0 else b""
                path = self.path
                # /health needs no token
                if method == "GET" and path == "/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "product": PRODUCT,
                            "version": VERSION,
                            "pid": server_ref.engine.pid,
                            "port": server_ref.port,
                            "halted": bool(server_ref.engine._halted),
                        },
                    )
                    return
                # Token authentication
                tok = self.headers.get("X-CUA-Token")
                if tok is None or not hmac.compare_digest(tok, server_ref.token):
                    self._err(401, "UNAUTHORIZED", "Missing or invalid X-CUA-Token.")
                    return
                if method == "POST" and path == "/stop":
                    try:
                        server_ref.engine.emergency_stop("rpc:/stop")
                    except Exception:
                        pass
                    self._send_json(
                        200,
                        {"ok": True, "halted": True, "text": "EMERGENCY STOP active. Automation input was released."},
                    )
                    return
                if method == "POST" and path == "/rpc":
                    try:
                        req = json.loads(body.decode("utf-8") if body else "")
                    except Exception as exc:
                        self._send_json(200, {"ok": False, "error": {"code": "BAD_JSON", "message": str(exc)}})
                        return
                    if not isinstance(req, dict):
                        self._send_json(200, {"ok": False, "error": {"code": "BAD_JSON", "message": "Invalid request object."}})
                        return
                    m = get_ci(req, "method")
                    if m is None or not str(m).strip():
                        self._send_json(200, {"ok": False, "error": {"code": "BAD_REQUEST", "message": "method is required"}})
                        return
                    if str(m).lower() == "control":
                        params = get_ci(req, "params")
                        if params is None:
                            params = {}
                        if isinstance(params, dict):
                            a = pget(params, "action")
                            act = str(a if a is not None else "status").strip().lower()
                            if act in ("status", "stop", "policy", "release"):
                                try:
                                    # Bypass engine gate/metrics/audit (as in Server.cs).
                                    res = server_ref._control_bypass(params)
                                except CuaError as exc:
                                    res = {"ok": False, "error": exc.to_dict()}
                                except Exception as exc:
                                    paths.log(f"rpc handler exception: {exc}")
                                    res = {"ok": False, "error": {"code": "INTERNAL", "message": str(exc)}}
                                self._send_json(200, res)
                                return
                    res = server_ref.engine.process_rpc(req)
                    self._send_json(200, res)
                    return
                self._err(404, "NOT_FOUND", "Not found.")

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_DELETE(self):
                self._handle("DELETE")

            def do_OPTIONS(self):
                self._handle("OPTIONS")

        # Bind explicitly to loopback IPv4.
        httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler, bind_and_activate=False)
        httpd.allow_reuse_address = True
        httpd.daemon_threads = True
        httpd.server_bind()
        httpd.server_activate()
        self._httpd = httpd
        paths.log(
            f"server started port={self.port} pid={self.engine.pid} tokenFile={paths.token_path()} hotkey={self.engine.hotkey or '(not registered)'} overlay={self.engine.overlay_running}"
        )
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True, name="cua-http")
        self._thread.start()

    def _control_bypass(self, params: dict[str, Any]) -> dict[str, Any]:
        act_raw = pget(params, "action")
        act = str(act_raw if act_raw is not None else "status").strip().lower()
        eng = self.engine
        if act == "status":
            return eng.control_status("status")
        if act == "stop":
            eng.emergency_stop("tool:desktop_control.stop")
            return eng.control_status("stopped")
        if act == "policy":
            eng.reload_policy()
            return eng.policy_result()
        if act == "release":
            return {"ok": True, "action": "release", "text": "Activity indicator released (no halt)."}
        raise CuaError("BAD_ACTION", "control action must be status, stop, resume, release, or policy.")

    def stop(self) -> None:
        try:
            if self._httpd is not None:
                self._httpd.shutdown()
                self._httpd.server_close()
        except Exception:
            pass
        self._httpd = None
