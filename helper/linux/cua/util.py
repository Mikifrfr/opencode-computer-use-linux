"""Shared helpers and small utilities for the Linux helper."""

from __future__ import annotations

import json
import math
import sys
import time
import traceback
from datetime import datetime, timezone
from typing import Any


class CuaError(Exception):
    """Protocol-level error carrying an error code and optional extra fields."""

    def __init__(self, code: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        for k, v in self.extra.items():
            out[k] = v
        return out


def clean(s: Any, max_len: int) -> str:
    """Clean a string for single-line observation output (Engine.Clean)."""
    if s is None:
        return ""
    s = str(s)
    if not s:
        return ""
    s = s.replace("\r", "").replace("\n", "\\n").replace("\t", " ").replace('"', "'")
    if len(s) > max_len:
        return s[:max_len] + "\u2026"
    return s


def round_half_even(x: float) -> int:
    """Python's round() uses banker's rounding like .NET Math.Round."""
    return int(round(x))


def monotonic_ms() -> float:
    return time.monotonic() * 1000.0


def utc_iso() -> str:
    # Mirrors .NET DateTime.UtcNow.ToString("O"): 7 fractional digits + Z.
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond * 10:07d}Z"


def json_compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def json_pretty(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def pget(d: Any, name: str, default: Any = None) -> Any:
    """Parameter lookup tolerating camelCase, snake_case and any casing."""
    if not isinstance(d, dict):
        return default
    target = name.lower().replace("_", "")
    for k, v in d.items():
        if isinstance(k, str) and k.lower().replace("_", "") == target:
            return v
    return default


def phas(d: Any, name: str) -> bool:
    if not isinstance(d, dict):
        return False
    target = name.lower().replace("_", "")
    return any(isinstance(k, str) and k.lower().replace("_", "") == target for k in d.keys())


def get_ci(d: Any, key: str, default: Any = None) -> Any:
    """Case-insensitive dict lookup (C# JSON options are case-insensitive)."""
    if not isinstance(d, dict):
        return default
    if key in d:
        return d[key]
    lk = key.lower()
    for k, v in d.items():
        if isinstance(k, str) and k.lower() == lk:
            return v
    return default


def has_ci(d: Any, key: str) -> bool:
    if not isinstance(d, dict):
        return False
    lk = key.lower()
    return any(isinstance(k, str) and k.lower() == lk for k in d.keys())


def to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    return False


def to_int(v: Any, default: int | None = None) -> int | None:
    if v is None:
        return default
    if isinstance(v, bool):
        raise ValueError("expected integer")
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            raise ValueError("expected integer")
        return int(v)
    if isinstance(v, str):
        return int(v.strip())
    raise ValueError("expected integer")


def clamp(v: int | float, lo: int | float, hi: int | float) -> int | float:
    return lo if v < lo else hi if v > hi else v


def log_exception(log_fn, prefix: str, exc: BaseException) -> None:
    try:
        log_fn(prefix + "".join(traceback.format_exception_only(type(exc), exc)).strip())
    except Exception:
        pass


def rect_intersect(a, b):
    """Intersect [x,y,w,h] lists; returns [x,y,w,h] (possibly empty)."""
    if not a or not b:
        return [0, 0, 0, 0]
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1 = max(ax, bx)
    y1 = max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return [0, 0, 0, 0]
    return [x1, y1, x2 - x1, y2 - y1]


def rect_inflate(r, dx: int, dy: int | None = None):
    if dy is None:
        dy = dx
    return [r[0] - dx, r[1] - dy, r[2] + dx * 2, r[3] + dy * 2]


def rect_contains_point(r, x, y) -> bool:
    return r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]


def rect_intersects(a, b) -> bool:
    return not (
        a[0] + a[2] <= b[0]
        or b[0] + b[2] <= a[0]
        or a[1] + a[3] <= b[1]
        or b[1] + b[3] <= a[1]
    )


def rect_union(a, b):
    if not a:
        return list(b)
    if not b:
        return list(a)
    x1 = min(a[0], b[0])
    y1 = min(a[1], b[1])
    x2 = max(a[0] + a[2], b[0] + b[2])
    y2 = max(a[1] + a[3], b[1] + b[3])
    return [x1, y1, x2 - x1, y2 - y1]


def log(msg: str) -> None:
    """Best-effort helper log; wired to paths.log lazily to avoid circular imports."""
    try:
        from . import paths

        paths.log(str(msg))
    except Exception:
        pass


def eprint(*a) -> None:
    print(*a, file=sys.stderr)
