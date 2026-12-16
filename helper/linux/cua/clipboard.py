"""Clipboard helpers via wl-clipboard (Wayland/XWayland clipboard bridge).

Only plain-text clipboards are snapshotted/restored; if the clipboard holds
non-text formats (images, files) we refuse to clobber it and let callers fall
back to Unicode typing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any

TEXT_TYPES = {
    "text/plain;charset=utf-8",
    "text/plain;charset=UTF-8",
    "UTF8_STRING",
    "STRING",
    "TEXT",
    "text/plain",
    "COMPOUND_TEXT",
}


def _has_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) and bool(shutil.which("wl-copy")) and bool(shutil.which("wl-paste"))


def list_types() -> list[str] | None:
    if not _has_wayland():
        return None
    try:
        r = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=2)
        if r.returncode != 0:
            # Empty clipboard yields non-zero with empty output on some versions.
            return []
        return [t.strip() for t in r.stdout.splitlines() if t.strip()]
    except Exception:
        return None


def get_text() -> tuple[bool, str | None, str]:
    """Returns (ok_to_modify, text, reason). Empty clipboard -> (True, None)."""
    if not _has_wayland():
        return False, None, "clipboard snapshot unsupported (wl-clipboard not available)"
    types = list_types()
    if types is None:
        return False, None, "clipboard busy"
    if not types:
        return True, None, ""
    non_text = [t for t in types if t not in TEXT_TYPES]
    if non_text:
        return False, None, f"clipboard format {non_text[0]} is not text"
    try:
        r = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, timeout=2)
        if r.returncode != 0:
            return True, None, ""
        return True, r.stdout.decode("utf-8", errors="replace"), ""
    except Exception:
        return False, None, "clipboard busy"


def set_text(text: str) -> bool:
    if not _has_wayland():
        return False
    try:
        r = subprocess.run(["wl-copy"], input=text.encode("utf-8"), capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


def clear() -> bool:
    if not _has_wayland():
        return False
    try:
        r = subprocess.run(["wl-copy", "--clear"], capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


def restore(text: str | None) -> bool:
    if text is None:
        return clear()
    return set_text(text)
