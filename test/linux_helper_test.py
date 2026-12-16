#!/usr/bin/env python3
"""Unit tests for the Linux helper's platform-neutral logic.

Run with: python3 test/linux_helper_test.py
(Integration tests against a live desktop session are exercised separately
via test/benchmark.py and the helper CLI.)
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "helper" / "linux"))

from cua import paths  # noqa: E402
from cua.models import ElementInfo  # noqa: E402
from cua.ocr import OcrService  # noqa: E402
from cua.policy import PolicyService, default_policy, normalize_app  # noqa: E402
from cua.sensitive import luhn, looks_like_secret, redact  # noqa: E402
from cua.util import pget, clean, clamp  # noqa: E402
from cua.vision import (  # noqa: E402
    Image,
    bgra_from_raw,
    diff_images,
    is_nearly_uniform,
    render_image,
)


class SensitiveTests(unittest.TestCase):
    def test_tokens_and_credentials(self):
        self.assertTrue(looks_like_secret("sk-1234567890abcdefghijklmnop"))
        self.assertTrue(looks_like_secret("password: hunter2"))
        self.assertTrue(looks_like_secret("api_key = DEMO-ONLY-NOT-A-REAL-KEY-12345"))
        self.assertFalse(looks_like_secret("hello world"))
        self.assertEqual(redact("password: hunter2"), "password: [REDACTED]")
        self.assertEqual(redact("api_key=DEMO-ONLY-NOT-A-REAL-KEY-12345"), "api_key= [REDACTED]")
        self.assertEqual(redact("Bearer abcdefghijklmnop1234"), "[REDACTED]")
        self.assertEqual(redact("hello world"), "hello world")

    def test_luhn_and_cards(self):
        self.assertTrue(luhn("4111 1111 1111 1111"))
        self.assertFalse(luhn("4111 1111 1111 1112"))
        self.assertEqual(redact("card 4111 1111 1111 1111"), "card [REDACTED-CARD]")
        self.assertEqual(redact("card 4111 1111 1111 1112"), "card 4111 1111 1111 1112")

    def test_emails_optional(self):
        self.assertFalse(looks_like_secret("user@example.com"))
        self.assertTrue(looks_like_secret("user@example.com", include_emails=True))
        self.assertEqual(redact("mail user@example.com"), "mail user@example.com")
        self.assertEqual(redact("mail user@example.com", include_emails=True), "mail [REDACTED-EMAIL]")


class PolicyTests(unittest.TestCase):
    def test_normalize_app(self):
        self.assertEqual(normalize_app("C:\\Windows\\Notepad.EXE"), "notepad.exe")
        self.assertEqual(normalize_app("/usr/bin/Firefox"), "firefox")
        self.assertEqual(normalize_app("  "), "")

    def test_defaults_and_evaluate(self):
        cfg = default_policy()
        self.assertIn("firefox", cfg.apps)
        self.assertIn("cua-fixture", cfg.apps)
        self.assertEqual(cfg.apps["cua-fixture"].effect, "allow")
        self.assertIn("cosmic-term", cfg.apps)
        self.assertEqual(cfg.apps["cosmic-term"].effect, "deny")
        self.assertIn("ai.opencode.desktop", cfg.apps)
        self.assertEqual(cfg.apps["ai.opencode.desktop"].effect, "deny")

    def test_policy_service_rules_and_reload(self):
        with tempfile.TemporaryDirectory() as td:
            pp = os.path.join(td, "policy.json")
            old_env = os.environ.get("OPENCODE_CUA_POLICY")
            old_state = os.environ.get("OPENCODE_CUA_STATE_DIR")
            os.environ["OPENCODE_CUA_POLICY"] = pp
            os.environ["OPENCODE_CUA_STATE_DIR"] = os.path.join(td, "state")
            try:
                svc = PolicyService()
                # Missing file -> defaults
                eff, rule = svc.evaluate("firefox", "observe")
                self.assertEqual(eff, "allow")
                eff, rule = svc.evaluate("unknown-app", "observe")
                self.assertEqual(eff, "ask")
                eff, rule = svc.evaluate("unknown-app", "observe", ["unknown-app"])
                self.assertEqual(eff, "allow")
                # Write custom policy
                with open(pp, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "defaultEffect": "deny",
                            "apps": {
                                "MyApp": {"effect": "allow", "observe": False, "input": True, "reason": "r"},
                                "/usr/bin/other": {"effect": "ask"},
                            },
                            "extraDeniedApps": ["/opt/blocked"],
                            "maxImageWidth": 10,
                            "settleMs": 99999,
                            "extraUnknownField": True,
                        },
                        f,
                    )
                svc.reload_if_changed(force=True)
                self.assertEqual(svc.last_error, "")
                self.assertEqual(svc.evaluate("myapp", "observe")[0], "deny")  # observe=false
                self.assertEqual(svc.evaluate("myapp", "input")[0], "allow")
                self.assertEqual(svc.evaluate("other", "observe")[0], "ask")
                self.assertEqual(svc.evaluate("other", "observe", ["other"])[0], "allow")
                self.assertEqual(svc.evaluate("blocked", "input")[0], "deny")
                self.assertEqual(svc.evaluate("anything-else", "input")[0], "deny")
                self.assertEqual(svc.current.maxImageWidth, 320)
                self.assertEqual(svc.current.settleMs, 2000)
                self.assertEqual(svc.current.pointerMoveMs, 200)
                # Invalid policy keeps last good policy
                with open(pp, "w", encoding="utf-8") as f:
                    f.write("{ invalid")
                svc.reload_if_changed()
                self.assertIn("policy reload failed", svc.last_error)
                self.assertEqual(svc.evaluate("other", "observe")[0], "ask")
            finally:
                if old_env is None:
                    os.environ.pop("OPENCODE_CUA_POLICY", None)
                else:
                    os.environ["OPENCODE_CUA_POLICY"] = old_env
                if old_state is None:
                    os.environ.pop("OPENCODE_CUA_STATE_DIR", None)
                else:
                    os.environ["OPENCODE_CUA_STATE_DIR"] = old_state

    def test_policy_example_matches_defaults(self):
        example = json.loads((ROOT / "policy.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example, default_policy().to_dict())


class UtilTests(unittest.TestCase):
    def test_pget_aliases_and_clean(self):
        p = {"max_elements": 5, "WindowId": 123, "include_screenshot": True}
        self.assertEqual(pget(p, "maxElements"), 5)
        self.assertEqual(pget(p, "windowId"), 123)
        self.assertTrue(pget(p, "includeScreenshot"))
        self.assertEqual(clean('a"b\nc\td\re', 100), "a'b\\nc de")
        self.assertEqual(clean("abcdef", 3), "abc\u2026")
        self.assertEqual(clamp(5, 1, 3), 3)


class VisionTests(unittest.TestCase):
    def _img(self, w, h, color=(10, 20, 30, 255)):
        return Image(bytes(color) * (w * h), w, h)

    def test_raw_conversions(self):
        rgba = bytes([1, 2, 3, 4, 5, 6, 7, 8])
        bgra = bgra_from_raw(rgba, 2, 1, 8, "rgba")
        self.assertEqual(bgra, bytes([3, 2, 1, 255, 7, 6, 5, 255]))
        bgra2 = bgra_from_raw(bytes([3, 2, 1, 0, 7, 6, 5, 0]), 2, 1, 8, "bgrx")
        self.assertEqual(bgra2, bytes([3, 2, 1, 255, 7, 6, 5, 255]))

    def test_uniform(self):
        self.assertTrue(is_nearly_uniform(self._img(64, 64)))
        data = bytearray(self._img(64, 64).data)
        i = (1 * 64 + 1) * 4
        data[i : i + 4] = bytes([240, 240, 240, 255])
        self.assertFalse(is_nearly_uniform(Image(bytes(data), 64, 64)))

    def test_diff_cells_and_clusters(self):
        a = self._img(200, 100).data
        # Difference in top-left cell and far-right cell
        b = bytearray(a)
        for y in range(0, 20):
            for x in range(0, 20):
                i = (y * 200 + x) * 4
                b[i : i + 3] = bytes([250, 250, 250])
        for y in range(60, 80):
            for x in range(120, 140):
                i = (y * 200 + x) * 4
                b[i : i + 3] = bytes([250, 250, 250])
        d = diff_images(a, 200, 100, bytes(b), 200, 100)
        self.assertEqual(d.total_cells, 5 * 3)
        self.assertEqual(d.changed_cells, 2)
        self.assertEqual(len(d.clusters), 2)
        self.assertEqual(d.cell_bbox, [0, 0, 144, 96])
        # Size mismatch -> all changed
        d2 = diff_images(a, 200, 100, a * 2, 200, 200)
        self.assertEqual(d2.changed_cells, 1)
        self.assertEqual(d2.total_cells, 1)
        self.assertEqual(d2.cell_bbox, [0, 0, 200, 200])

    def test_render(self):
        img = self._img(200, 100, (240, 240, 240, 255))
        el = ElementInfo(id=1, role="button", name="OK", rect=[10, 10, 40, 20], actions=["invoke"])
        payload, redacted = render_image(
            img, [100, 200, 200, 100], [100, 200, 200, 100], True, [el],
            [[150, 220, 30, 15]], 120, 120, True, None, None,
        )
        self.assertEqual(payload["mime"], "image/jpeg")
        self.assertEqual(payload["width"], 120)
        self.assertEqual(payload["height"], 60)
        self.assertEqual(redacted, 1)
        self.assertTrue(payload["data"].startswith("/9j/"))  # JPEG base64 magic
        self.assertEqual(payload["region"], [100, 200, 200, 100])
        self.assertEqual(payload["diffRegion"], [0, 0, 0, 0])


class PointerSmoothingTests(unittest.TestCase):
    def test_duration_and_trajectory(self):
        from cua.backends.input import InputManager

        im = InputManager()
        im.pointer_move_ms = 200
        self.assertEqual(im._smooth_duration(1.0), 0)
        d_small = im._smooth_duration(60.0)
        d_big = im._smooth_duration(900.0)
        self.assertGreater(d_small, 0)
        self.assertLessEqual(d_big, 200)
        self.assertGreaterEqual(d_big, d_small)
        im.pointer_move_ms = 0
        self.assertEqual(im._smooth_duration(500.0), 0)
        pts = InputManager._trajectory(0, 0, 100, 0, 12)
        self.assertGreaterEqual(len(pts), 8)
        self.assertEqual(pts[-1], (100, 0))
        # curved path: some intermediate point deviates from the straight line
        self.assertTrue(any(y != 0 for (_x, y) in pts[:-1]))
        # monotonic progress with no teleport jump to the target at step 1
        self.assertLess(pts[0][0], 60)


class OcrTests(unittest.TestCase):
    def test_parse_tsv(self):
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t1\t1\t10\t20\t50\t24\t96\tHello",
                "5\t1\t1\t1\t1\t2\t65\t20\t65\t24\t94\tworld",
                "5\t1\t1\t1\t2\t1\t10\t60\t80\t24\t90\tSecond",
            ]
        )
        lines = OcrService._parse_tsv(tsv, 100, 200)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].text, "Hello world")
        self.assertEqual(lines[0].rect, [110, 220, 120, 24])
        self.assertEqual(lines[0].words[1].rect, [165, 220, 65, 24])
        self.assertEqual(lines[1].text, "Second")


if __name__ == "__main__":
    unittest.main(verbosity=2)
