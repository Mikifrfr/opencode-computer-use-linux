"""Data models shared across the Linux helper."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ElementInfo:
    id: int = 0
    role: str = "custom"
    name: str = ""
    value: str = ""
    automation_id: str = ""
    class_name: str = ""
    rect: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    enabled: bool = True
    offscreen: bool = False
    focused: bool = False
    password: bool = False
    read_only: bool = False
    redacted: bool = False
    actions: list[str] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    pattern: str = ""
    runtime_key: str = ""
    native: Any = None

    @property
    def signature(self) -> str:
        x, y, w, h = self.rect
        return "|".join(
            [
                self.role,
                self.name,
                self.value,
                str(x),
                str(y),
                str(w),
                str(h),
                "True" if self.password else "False",
                "True" if self.enabled else "False",
                "True" if self.focused else "False",
                ",".join(self.states),
            ]
        )


@dataclass
class OcrWord:
    text: str
    rect: list[int]


@dataclass
class OcrLine:
    text: str
    rect: list[int]
    redacted: bool = False
    words: list[OcrWord] = field(default_factory=list)


@dataclass
class WindowInfo:
    id: int
    app: str
    title: str
    pid: int
    className: str
    rect: list[int]
    bounds: list[int]
    minimized: bool = False
    maximized: bool = False
    foreground: bool = False
    visible: bool = True
    effect: str = "ask"
    ruleReason: str | None = None
    # Internal backend metadata (never serialized to clients).
    backend: str = ""
    x11_id: int = 0
    wl_id: int = 0
    atspi_pid: int = 0
    atspi_frame: Any = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "app": self.app,
            "title": self.title,
            "pid": self.pid,
            "className": self.className,
            "rect": list(self.rect),
            "bounds": list(self.bounds),
            "minimized": bool(self.minimized),
            "maximized": bool(self.maximized),
            "foreground": bool(self.foreground),
            "visible": bool(self.visible),
            "effect": self.effect,
        }
        if self.ruleReason is not None:
            d["ruleReason"] = self.ruleReason
        return d
