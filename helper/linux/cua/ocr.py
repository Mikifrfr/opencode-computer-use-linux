"""Optional OCR backend using the tesseract CLI (TSV word boxes).

Gracefully reports unavailable when tesseract or language data is missing,
and never throws from recognize().
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from .models import OcrLine, OcrWord
from .util import log_exception, monotonic_ms
from .vision import Image
from . import paths


class OcrService:
    def __init__(self) -> None:
        self._gate = threading.Lock()
        self._probed = False
        self._ok = False
        self._language = ""
        self._langs: list[str] = []

    def _probe(self) -> None:
        # If OCR already initialized successfully, keep it cached. Failed
        # probes are retried so installing tesseract while the daemon runs
        # starts working without a helper restart.
        if self._probed and self._ok:
            return
        self._probed = True
        exe = shutil.which("tesseract")
        if not exe:
            self._ok = False
            return
        try:
            r = subprocess.run(
                [exe, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=5,
                env=self._env(),
            )
            langs = []
            for line in (r.stdout + "\n" + r.stderr).splitlines():
                s = line.strip()
                if not s or s.lower().startswith("list of available") or ":" in s and " " in s:
                    continue
                if s.startswith("List of available"):
                    continue
                if len(s) <= 32 and " " not in s:
                    langs.append(s)
            self._langs = langs
            self._ok = len(langs) > 0
            if self._ok:
                self._language = self._choose_language(langs)
        except Exception as exc:
            self._ok = False
            try:
                paths.log(f"OCR engine init failed: {exc}")
            except Exception:
                pass

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        if not env.get("LC_ALL") and not env.get("LANG"):
            env["LANG"] = "C.UTF-8"
        return env

    def _choose_language(self, langs: list[str]) -> str:
        override = os.environ.get("OPENCODE_CUA_OCR_LANG", "").strip()
        if override:
            parts = [p for p in override.replace(",", "+").split("+") if p]
            chosen = [p for p in parts if p in langs]
            if chosen:
                return "+".join(chosen)
        loc = (
            os.environ.get("LC_ALL")
            or os.environ.get("LC_MESSAGES")
            or os.environ.get("LANG")
            or ""
        )
        code = loc.split(".")[0].split("_")[0].lower()
        alias = {"pl": "pol", "en": "eng", "de": "deu", "fr": "fra", "es": "spa", "it": "ita", "pt": "por", "nl": "nld", "ru": "rus", "uk": "ukr", "cs": "ces", "sv": "swe", "ja": "jpn", "zh": "chi_sim"}
        primary = alias.get(code, code)
        chosen = []
        if primary in langs:
            chosen.append(primary)
        if "eng" in langs and "eng" not in chosen:
            chosen.append("eng")
        if not chosen:
            chosen = [langs[0]]
        return "+".join(chosen)

    @property
    def available(self) -> bool:
        self._probe()
        return self._ok

    @property
    def engine_language(self) -> str:
        self._probe()
        return self._language if self._ok else ""

    def recognize(
        self,
        img: Image,
        screen_origin: list[int] | int,
        offset_x: int = 0,
        offset_y: int = 0,
    ) -> tuple[list[OcrLine], str, int]:
        t0 = monotonic_ms()
        self._probe()
        if not self._ok:
            return [], self._language, int(round(monotonic_ms() - t0))
        if isinstance(screen_origin, (list, tuple)):
            ox, oy = int(screen_origin[0]), int(screen_origin[1])
        else:
            ox, oy = int(screen_origin), 0
        ox += offset_x
        oy += offset_y
        tmp_path = None
        try:
            with self._gate:
                exe = shutil.which("tesseract")
                if not exe:
                    return [], self._language, int(round(monotonic_ms() - t0))
                fd, tmp_path = tempfile.mkstemp(prefix="cua-ocr-", suffix=".ppm", dir=paths.tmp_dir())
                os.close(fd)
                self._write_ppm(tmp_path, img)
                r = subprocess.run(
                    [exe, tmp_path, "stdout", "-l", self._language or "eng", "--psm", "3", "tsv"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env=self._env(),
                )
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or f"exit {r.returncode}").strip()[:300])
                lines = self._parse_tsv(r.stdout, ox, oy)
                return lines, self._language, int(round(monotonic_ms() - t0))
        except Exception as exc:
            try:
                paths.log(f"OCR failed: {exc}")
            except Exception:
                pass
            return [], self._language, int(round(monotonic_ms() - t0))
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def _write_ppm(path: str, img: Image) -> None:
        w, h = img.width, img.height
        data = img.data
        rgb = bytearray(w * h * 3)
        rgb[0::3] = data[2::4]
        rgb[1::3] = data[1::4]
        rgb[2::3] = data[0::4]
        with open(path, "wb") as f:
            f.write(f"P6\n{w} {h}\n255\n".encode("ascii"))
            f.write(rgb)

    @staticmethod
    def _parse_tsv(tsv: str, ox: int, oy: int) -> list[OcrLine]:
        raw_lines: dict[tuple[str, str, str], list[OcrWord]] = {}
        order: list[tuple[str, str, str]] = []
        rows = tsv.splitlines()
        for idx, row in enumerate(rows):
            if idx == 0 and row.lower().startswith("level"):
                continue
            cols = row.split("\t")
            if len(cols) < 12:
                continue
            try:
                level = int(cols[0])
                if level != 5:
                    continue
                block, par, line_num = cols[2], cols[3], cols[4]
                left = int(float(cols[6]))
                top = int(float(cols[7]))
                width = int(float(cols[8]))
                height = int(float(cols[9]))
                text = "\t".join(cols[11:]).strip()
            except Exception:
                continue
            if not text:
                continue
            key = (block, par, line_num)
            if key not in raw_lines:
                raw_lines[key] = []
                order.append(key)
            x = int(round(left)) + ox
            y = int(round(top)) + oy
            ww = max(1, int(round(width)))
            hh = max(1, int(round(height)))
            raw_lines[key].append(OcrWord(text=text, rect=[x, y, ww, hh]))
        out: list[OcrLine] = []
        for key in order:
            words = raw_lines[key]
            if not words:
                continue
            minx = min(w.rect[0] for w in words)
            miny = min(w.rect[1] for w in words)
            maxx = max(w.rect[0] + w.rect[2] for w in words)
            maxy = max(w.rect[1] + w.rect[3] for w in words)
            out.append(
                OcrLine(
                    text=" ".join(w.text for w in words),
                    rect=[minx, miny, max(1, maxx - minx), max(1, maxy - miny)],
                    words=words,
                )
            )
        return out
