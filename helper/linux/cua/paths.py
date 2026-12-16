"""Filesystem locations for policy, state, logs, token and emergency HALT."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from .util import utc_iso

_lock = threading.Lock()


def _home() -> str:
    return os.path.expanduser("~")


def config_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return os.path.join(base, "opencode", "computer-use")
    return os.path.join(_home(), ".config", "opencode", "computer-use")


def policy_path() -> str:
    v = os.environ.get("OPENCODE_CUA_POLICY")
    if v is not None and v != "":
        return v
    return os.path.join(config_dir(), "policy.json")


def state_dir() -> str:
    v = os.environ.get("OPENCODE_CUA_STATE_DIR")
    if v is not None and v != "":
        return v
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return os.path.join(base, "opencode-computer-use")
    return os.path.join(_home(), ".local", "share", "opencode-computer-use")


def token_path() -> str:
    return os.path.join(state_dir(), "token")


def audit_path() -> str:
    return os.path.join(state_dir(), "audit.jsonl")


def log_path() -> str:
    return os.path.join(state_dir(), "helper.log")


def halt_path() -> str:
    return os.path.join(state_dir(), "HALT")


def tmp_dir() -> str:
    d = os.path.join(state_dir(), "tmp")
    ensure_dirs()
    os.makedirs(d, exist_ok=True)
    return d


def ensure_dirs() -> None:
    os.makedirs(config_dir(), exist_ok=True)
    os.makedirs(state_dir(), exist_ok=True)


def load_or_create_token() -> str:
    """Read the RPC token, generating a 43-char urlsafe token if missing."""
    import secrets

    ensure_dirs()
    tp = token_path()
    try:
        with open(tp, "r", encoding="utf-8") as f:
            tok = f.read().strip()
        if len(tok) >= 24:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    with open(tp, "w", encoding="utf-8") as f:
        f.write(tok)
    try:
        os.chmod(tp, 0o600)
    except OSError:
        pass
    return tok


def log(msg: str) -> None:
    """Append a timestamped line to helper.log, rotating at 2 MB."""
    try:
        ensure_dirs()
        p = log_path()
        line = f"{utc_iso()} {msg}\n"
        with _lock:
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            if size > 2_000_000:
                with open(p, "w", encoding="utf-8") as f:
                    pass
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass
