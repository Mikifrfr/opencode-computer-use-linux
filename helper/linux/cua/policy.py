"""App-scoped policy with live reload (mirrors helper/Policy.cs)."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any

from . import paths
from .util import CuaError, get_ci, has_ci, to_bool, to_int


@dataclass
class AppRule:
    effect: str = "allow"
    observe: bool = True
    input: bool = True
    reason: str | None = None

    def to_dict(self, omit_reason: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {"effect": self.effect, "observe": self.observe, "input": self.input}
        if self.reason is not None or not omit_reason:
            if not omit_reason or self.reason is not None:
                d["reason"] = self.reason
        return d


@dataclass
class ProtectConfig:
    redactSecretsInOutput: bool = True
    blockPasswordFields: bool = True
    blockSecretTyping: bool = True
    redactTypedTextInLogs: bool = True
    redactScreenshotRegions: bool = True
    redactEmails: bool = False
    useClipboardForLongText: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "redactSecretsInOutput": self.redactSecretsInOutput,
            "blockPasswordFields": self.blockPasswordFields,
            "blockSecretTyping": self.blockSecretTyping,
            "redactTypedTextInLogs": self.redactTypedTextInLogs,
            "redactScreenshotRegions": self.redactScreenshotRegions,
            "redactEmails": self.redactEmails,
            "useClipboardForLongText": self.useClipboardForLongText,
        }


@dataclass
class PolicyConfig:
    version: int = 1
    defaultEffect: str = "ask"
    apps: dict[str, AppRule] = field(default_factory=dict)
    protect: ProtectConfig = field(default_factory=ProtectConfig)
    emergencyHotkey: str = "Ctrl+Alt+Shift+F12"
    userTakeoverMs: int = 650
    settleMs: int = 140
    overlayLingerMs: int = 1800
    pointerMoveMs: int = 200
    port: int = 47839
    maxImageWidth: int = 1280
    maxImageHeight: int = 1000
    maxElements: int = 160
    extraDeniedApps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        apps = {}
        for k in sorted(self.apps.keys()):
            r = self.apps[k]
            d: dict[str, Any] = {"effect": r.effect, "observe": r.observe, "input": r.input}
            if r.reason is not None:
                d["reason"] = r.reason
            apps[k] = d
        return {
            "version": self.version,
            "defaultEffect": self.defaultEffect,
            "apps": apps,
            "protect": self.protect.to_dict(),
            "emergencyHotkey": self.emergencyHotkey,
            "userTakeoverMs": self.userTakeoverMs,
            "settleMs": self.settleMs,
            "overlayLingerMs": self.overlayLingerMs,
            "pointerMoveMs": self.pointerMoveMs,
            "port": self.port,
            "maxImageWidth": self.maxImageWidth,
            "maxImageHeight": self.maxImageHeight,
            "maxElements": self.maxElements,
            "extraDeniedApps": list(self.extraDeniedApps),
        }


def _rule(effect: str, reason: str | None = None) -> AppRule:
    return AppRule(effect=effect, observe=True, input=True, reason=reason)


def linux_defaults() -> PolicyConfig:
    allow_reasons: dict[str, str] = {
        "cua-fixture": "Local deterministic computer-use test fixture",
        "cua-fixture-app": "Local deterministic computer-use test fixture",
    }
    allow_apps = [
        "firefox", "firefox-esr",
        "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
        "microsoft-edge", "microsoft-edge-stable",
        "cosmic-edit", "com.system76.cosmicedit", "gedit", "gnome-text-editor",
        "org.gnome.texteditor", "kate", "org.kde.kate", "mousepad", "pluma", "xed",
        "cosmic-settings", "com.system76.cosmicsettings", "gnome-control-center", "systemsettings",
        "cua-fixture", "cua-fixture-app",
    ]
    apps: dict[str, AppRule] = {}
    for a in allow_apps:
        apps[a] = _rule("allow", allow_reasons.get(a))

    ask_reason = "File manager and shell surfaces can launch other programs"
    for a in [
        "cosmic-files", "com.system76.cosmicfiles", "org.gnome.nautilus", "nautilus",
        "dolphin", "org.kde.dolphin", "thunar", "nemo", "pcmanfm",
    ]:
        apps[a] = _rule("ask", ask_reason)

    term_reason = "Terminal can bypass application-scoped permissions"
    for a in [
        "cosmic-term", "com.system76.cosmicterm", "gnome-terminal", "gnome-terminal-server",
        "kgx", "konsole", "alacritty", "kitty", "wezterm", "foot", "footclient",
        "xterm", "uxterm", "urxvt", "rxvt", "terminator", "tilix", "sakura", "st",
        "guake", "yakuake", "ghostty",
    ]:
        apps[a] = _rule("deny", term_reason)
    shell_reason = "Shell can bypass application-scoped permissions"
    for a in ["bash", "sh", "zsh", "fish", "dash", "ksh", "mksh", "tcsh", "csh", "tmux", "screen"]:
        apps[a] = _rule("deny", shell_reason)
    for a in ["opencode", "opencode-desktop", "ai.opencode.desktop"]:
        apps[a] = _rule("deny", "Recursive self-interaction is blocked")
    pm_reason = "Password manager"
    for a in [
        "keepass", "keepassx", "keepassxc", "org.keepassxc.keepassxc", "1password",
        "bitwarden", "com.bitwarden.desktop", "dashlane", "lastpass", "protonpass",
        "nordpass", "roboform", "enpass", "keeper", "seahorse",
        "org.gnome.seahorse.application", "gnome-keyring", "kwalletmanager",
        "org.kde.kwalletmanager", "kwalletd5", "kwalletd6",
    ]:
        apps[a] = _rule("deny", pm_reason)
    for a in ["gparted", "polkit-gnome-authentication-agent-1", "polkit-kde-authentication-agent-1",
              "lxpolkit", "mate-polkit", "xfce-polkit"]:
        apps[a] = _rule("deny", "System configuration or credential prompt")

    return PolicyConfig(version=1, defaultEffect="ask", apps=apps, protect=ProtectConfig())


def windows_defaults() -> PolicyConfig:
    """Original Windows defaults preserved for completeness/cross-platform docs."""
    apps: dict[str, AppRule] = {}
    for a in ["notepad.exe", "calculatorapp.exe", "mspaint.exe", "firefox.exe", "msedge.exe",
              "chrome.exe", "systemsettings.exe"]:
        apps[a] = _rule("allow")
    apps["cuafixtureapp.exe"] = _rule("allow", "Local deterministic computer-use test fixture")
    apps["explorer.exe"] = _rule("ask", "File Explorer and shell surfaces can launch other programs")
    for a in ["windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "wsl.exe"]:
        apps[a] = _rule("deny", "Terminal can bypass application-scoped permissions" if a == "windowsterminal.exe" else "Shell can bypass application-scoped permissions")
    apps["opencode.exe"] = _rule("deny", "Recursive self-interaction is blocked")
    for a in ["keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe", "dashlane.exe",
              "lastpass.exe", "protonpass.exe", "nordpass.exe", "roboform.exe", "enpass.exe", "keeper.exe"]:
        apps[a] = _rule("deny", "Password manager")
    for a in ["regedit.exe", "mmc.exe"]:
        apps[a] = _rule("deny", "System configuration tool")
    apps["credentialuibroker.exe"] = _rule("deny", "Credential UI")
    apps["consent.exe"] = _rule("deny", "Windows security prompt")
    return PolicyConfig(version=1, defaultEffect="ask", apps=apps, protect=ProtectConfig())


def default_policy() -> PolicyConfig:
    if sys.platform == "win32":
        return windows_defaults()
    return linux_defaults()


# Current process platform defaults; kept separate so callers can reference.
Defaults = default_policy


def normalize_effect(effect: Any, fallback: str) -> str:
    e = str(effect or "").strip().lower()
    if e in ("allow", "deny", "ask"):
        return e
    return fallback


def normalize_app(app: Any) -> str:
    s = str(app or "").strip().lower()
    idx = max(s.rfind("\\"), s.rfind("/"))
    if idx >= 0:
        s = s[idx + 1 :]
    return s


def _load_rule(raw: Any) -> AppRule:
    r = AppRule()  # defaults effect="allow", observe=True, input=True
    if not isinstance(raw, dict):
        return r
    if has_ci(raw, "effect"):
        r.effect = get_ci(raw, "effect")
    if has_ci(raw, "observe"):
        r.observe = to_bool(get_ci(raw, "observe"))
    if has_ci(raw, "input"):
        r.input = to_bool(get_ci(raw, "input"))
    if has_ci(raw, "reason"):
        v = get_ci(raw, "reason")
        r.reason = None if v is None else str(v)
    return r


def _load_protect(raw: Any) -> ProtectConfig:
    p = ProtectConfig()
    if not isinstance(raw, dict):
        return p
    for f in (
        "redactSecretsInOutput", "blockPasswordFields", "blockSecretTyping",
        "redactTypedTextInLogs", "redactScreenshotRegions", "redactEmails",
        "useClipboardForLongText",
    ):
        if has_ci(raw, f):
            setattr(p, f, to_bool(get_ci(raw, f)))
    return p


class PolicyService:
    def __init__(self) -> None:
        self._current: PolicyConfig = default_policy()
        self._last_mtime: float | None = None
        self._last_len: int = -3
        self._last_error: str = ""
        # C# initial state: _lastWrite=MinValue, _lastLength=-1; first call with
        # missing file resets to Defaults. Start as "uninitialised" (len=-3).
        self._last_mtime = None
        self._last_len = -3

    @property
    def current(self) -> PolicyConfig:
        self.reload_if_changed()
        return self._current

    def reload_if_changed(self, force: bool = False) -> None:
        path = paths.policy_path()
        try:
            exists = os.path.isfile(path)
        except Exception:
            exists = False
        if not exists:
            if force or self._last_len != -2:
                self._current = default_policy()
                self._last_len = -2
                self._last_error = ""
            return
        try:
            st = os.stat(path)
            if (
                not force
                and self._last_len == st.st_size
                and self._last_mtime is not None
                and self._last_mtime == st.st_mtime
            ):
                return
            with open(path, "r", encoding="utf-8") as f:
                raw_text = f.read()
            raw = json.loads(raw_text)
            if raw is None or not isinstance(raw, dict):
                raise ValueError("empty policy")
            if isinstance(raw_text, str):
                pass
            cfg = self._parse(raw)
            self._current = cfg
            self._last_mtime = st.st_mtime
            self._last_len = st.st_size
            self._last_error = ""
        except Exception as exc:
            self._last_error = f"policy reload failed (using last good policy): {exc}"
            paths.log(self._last_error)

    def _parse(self, raw: dict[str, Any]) -> PolicyConfig:
        d = default_policy()
        cfg = PolicyConfig()
        if has_ci(raw, "version"):
            v = to_int(get_ci(raw, "version"), 1)
            cfg.version = 1 if v is None else v
        if has_ci(raw, "defaultEffect"):
            cfg.defaultEffect = str(get_ci(raw, "defaultEffect") or "ask")
        apps_raw = get_ci(raw, "apps")
        apps: dict[str, AppRule] = {}
        if isinstance(apps_raw, dict):
            for k, v in apps_raw.items():
                apps[normalize_app(k)] = _load_rule(v)
        cfg.apps = apps
        prot = get_ci(raw, "protect")
        if isinstance(prot, dict):
            cfg.protect = _load_protect(prot)
        else:
            cfg.protect = ProtectConfig()
        if has_ci(raw, "emergencyHotkey"):
            cfg.emergencyHotkey = str(get_ci(raw, "emergencyHotkey") or "")
        if has_ci(raw, "userTakeoverMs"):
            v = to_int(get_ci(raw, "userTakeoverMs"), d.userTakeoverMs)
            cfg.userTakeoverMs = d.userTakeoverMs if v is None else v
        if has_ci(raw, "settleMs"):
            v = to_int(get_ci(raw, "settleMs"), d.settleMs)
            cfg.settleMs = d.settleMs if v is None else v
        if has_ci(raw, "overlayLingerMs"):
            v = to_int(get_ci(raw, "overlayLingerMs"), d.overlayLingerMs)
            cfg.overlayLingerMs = d.overlayLingerMs if v is None else v
        if has_ci(raw, "pointerMoveMs"):
            v = to_int(get_ci(raw, "pointerMoveMs"), d.pointerMoveMs)
            cfg.pointerMoveMs = d.pointerMoveMs if v is None else v
        if has_ci(raw, "port"):
            v = to_int(get_ci(raw, "port"), d.port)
            cfg.port = d.port if v is None else v
        if has_ci(raw, "maxImageWidth"):
            v = to_int(get_ci(raw, "maxImageWidth"), d.maxImageWidth)
            cfg.maxImageWidth = d.maxImageWidth if v is None else v
        if has_ci(raw, "maxImageHeight"):
            v = to_int(get_ci(raw, "maxImageHeight"), d.maxImageHeight)
            cfg.maxImageHeight = d.maxImageHeight if v is None else v
        if has_ci(raw, "maxElements"):
            v = to_int(get_ci(raw, "maxElements"), d.maxElements)
            cfg.maxElements = d.maxElements if v is None else v
        extra = get_ci(raw, "extraDeniedApps")
        if isinstance(extra, list):
            cfg.extraDeniedApps = [str(x) for x in extra if x is not None]
        else:
            cfg.extraDeniedApps = []
        return self._normalize(cfg)

    def _normalize(self, cfg: PolicyConfig) -> PolicyConfig:
        apps: dict[str, AppRule] = {}
        for k, rule in (cfg.apps or {}).items():
            apps[normalize_app(k)] = rule
        cfg.apps = apps
        if cfg.protect is None:
            cfg.protect = ProtectConfig()
        cfg.defaultEffect = normalize_effect(cfg.defaultEffect, "ask")
        if not str(cfg.emergencyHotkey or "").strip():
            cfg.emergencyHotkey = "Ctrl+Alt+Shift+F12"
        if cfg.port is None or cfg.port <= 0 or cfg.port > 65535:
            cfg.port = 47839
        cfg.maxImageWidth = int(min(3000, max(320, cfg.maxImageWidth)))
        cfg.maxImageHeight = int(min(2400, max(240, cfg.maxImageHeight)))
        cfg.maxElements = int(min(600, max(20, cfg.maxElements)))
        cfg.settleMs = int(min(2000, max(0, cfg.settleMs)))
        cfg.userTakeoverMs = int(min(10000, max(100, cfg.userTakeoverMs)))
        cfg.overlayLingerMs = int(min(30000, max(0, cfg.overlayLingerMs)))
        cfg.pointerMoveMs = int(min(1500, max(0, cfg.pointerMoveMs)))
        for r in cfg.apps.values():
            r.effect = normalize_effect(r.effect, "ask")
        return cfg

    @property
    def last_error(self) -> str:
        return self._last_error

    def evaluate(
        self, app: str | None, capability: str, approved: list[str] | None = None
    ) -> tuple[str, AppRule | None]:
        cfg = self.current
        exe = normalize_app(app)
        if not exe:
            return "deny", AppRule(effect="deny", reason="Unknown application")
        for x in cfg.extraDeniedApps or []:
            if normalize_app(x) == exe:
                return "deny", AppRule(effect="deny", reason="Listed in extraDeniedApps")
        rule = cfg.apps.get(exe)
        effect = rule.effect if rule is not None else cfg.defaultEffect
        if effect == "deny":
            return "deny", rule
        if rule is not None and capability == "observe" and not rule.observe:
            return "deny", AppRule(effect="deny", reason=rule.reason or "Observation disabled for this app")
        if rule is not None and capability == "input" and not rule.input:
            return "deny", AppRule(effect="deny", reason=rule.reason or "Input disabled for this app")
        if effect == "ask" and approved:
            for a in approved:
                if normalize_app(a) == exe:
                    effect = "allow"
                    break
        return effect, rule

    def summary(self) -> dict[str, Any]:
        cfg = self.current
        apps = {}
        for k in sorted(cfg.apps.keys()):
            r = cfg.apps[k]
            d: dict[str, Any] = {"effect": r.effect, "observe": r.observe, "input": r.input}
            if r.reason is not None:
                d["reason"] = r.reason
            apps[k] = d
        return {
            "policyPath": paths.policy_path(),
            "defaultEffect": cfg.defaultEffect,
            "apps": apps,
            "protect": cfg.protect.to_dict(),
            "emergencyHotkey": cfg.emergencyHotkey,
            "settleMs": cfg.settleMs,
            "overlayLingerMs": cfg.overlayLingerMs,
            "pointerMoveMs": cfg.pointerMoveMs,
            "lastError": self._last_error if self._last_error else None,
        }


def ensure_default_policy_file() -> bool:
    """Create policy.json with defaults if missing. Returns True if created."""
    path = paths.policy_path()
    if os.path.exists(path):
        return False
    paths.ensure_dirs()
    data = default_policy().to_dict()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    paths.log(f"created default policy file at {path}")
    return True
