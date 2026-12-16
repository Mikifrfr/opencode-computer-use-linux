"""Client for the cua-wl Wayland sidecar (toplevels, outputs, capture)."""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
from typing import Any

from ..util import log


class CuaWlClient:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._checked = False
        self._path: str | None = None

    def _binary(self) -> str | None:
        env = os.environ.get("OPENCODE_CUA_WL")
        if env and os.path.isfile(env) and os.access(env, os.X_OK):
            return env
        here = os.path.dirname(os.path.abspath(__file__))
        linux_dir = os.path.dirname(os.path.dirname(here))  # helper/linux
        candidates = [
            os.path.join(linux_dir, "cua-wl", "cua-wl"),
        ]
        # repo-relative fallbacks
        root = os.path.dirname(os.path.dirname(linux_dir))
        candidates.append(os.path.join(root, "helper", "linux", "cua-wl", "cua-wl"))
        for c in candidates:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return None

    def _ensure_started(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if not os.environ.get("WAYLAND_DISPLAY"):
            return False
        path = self._path or self._binary()
        if not path:
            return False
        self._path = path
        try:
            self._proc = subprocess.Popen(
                [path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            return True
        except Exception as exc:
            log(f"cua-wl start failed: {exc}")
            self._proc = None
            return False

    def _stop(self) -> None:
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.write("quit\n")
                    p.stdin.flush()
            except Exception:
                pass
            try:
                p.wait(timeout=0.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _request(self, line: str, timeout: float = 8.0) -> dict[str, Any] | None:
        with self._lock:
            if not self._ensure_started():
                return None
            proc = self._proc
            assert proc is not None and proc.stdin and proc.stdout
            try:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            except Exception:
                self._stop()
                return None
            fd = proc.stdout.fileno()
            deadline = timeout
            import time

            end = time.monotonic() + deadline
            buf = ""
            while True:
                remain = end - time.monotonic()
                if remain <= 0:
                    self._stop()
                    return None
                r, _, _ = select.select([fd], [], [], remain)
                if not r:
                    self._stop()
                    return None
                chunk = os.read(fd, 65536)
                if not chunk:
                    self._stop()
                    return None
                buf += chunk.decode("utf-8", errors="replace")
                if "\n" in buf:
                    line_out = buf.split("\n", 1)[0]
                    try:
                        return json.loads(line_out)
                    except Exception:
                        return None

    def list(self) -> dict[str, Any] | None:
        r = self._request("list")
        if not r or not r.get("ok"):
            return None
        return r

    def available(self) -> bool:
        if not os.environ.get("WAYLAND_DISPLAY"):
            return False
        r = self.list()
        return bool(r and r.get("ok"))

    def capture_output(self, name: str, path: str) -> dict[str, Any] | None:
        r = self._request(f"capture_output {name} {path}", timeout=8.0)
        if r and r.get("ok"):
            return r
        return None

    def capture_output_cursor(self, name: str, path: str) -> dict[str, Any] | None:
        r = self._request(f"capture_output_cursor {name} {path}", timeout=8.0)
        if r and r.get("ok"):
            return r
        return None

    def capture_toplevel(self, wid: int, path: str) -> dict[str, Any] | None:
        r = self._request(f"capture_toplevel {int(wid)} {path}", timeout=8.0)
        if r and r.get("ok"):
            return r
        return None

    def action(self, name: str, wid: int) -> bool:
        if name not in (
            "activate", "close", "minimize", "unminimize", "maximize",
            "unmaximize", "fullscreen", "unfullscreen",
        ):
            return False
        r = self._request(f"{name} {int(wid)}", timeout=4.0)
        return bool(r and r.get("ok"))

    def close(self) -> None:
        with self._lock:
            self._stop()

    def __del__(self) -> None:
        try:
            self._stop()
        except Exception:
            pass
