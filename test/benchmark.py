"""Latency, perceptual-diff token efficiency and reliability benchmark for the computer-use helper.

Runs against the deterministic CuaFixtureApp (Windows WPF) or the Linux GTK
fixture (test/linux_fixture/cua-fixture). Measures the direct helper RPC path
(the OpenCode plugin adds one loopback HTTP hop and JSON framing on top; see
the README for Code Mode end-to-end figures).
"""
import json
import math
import pathlib
import re
import statistics
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cua_client import rpc, TMP, PORT  # noqa: E402

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    HELPER = HERE.parent / "bin" / "DesktopHelper.exe"
    FIXTURE = HERE / "CuaFixtureApp" / "bin" / "Release" / "net8.0-windows" / "CuaFixtureApp.exe"
    TARGET = "cuafixtureapp.exe"
else:
    HELPER = HERE.parent / "helper" / "linux" / "desktop-helper"
    FIXTURE = HERE / "linux_fixture" / "cua-fixture"
    TARGET = "cua-fixture"
SESSION = "benchmark"


def percentile(values, q):
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(q * len(s)) - 1)))
    return round(s[idx], 2)


def summarize(values):
    return {
        "n": len(values),
        "mean": round(statistics.mean(values), 2) if values else 0,
        "p50": percentile(values, 0.5),
        "p95": percentile(values, 0.95),
        "min": round(min(values), 2) if values else 0,
        "max": round(max(values), 2) if values else 0,
    }


def ids_from_tree(text):
    out = {}
    for line in text.splitlines():
        m = re.match(r'#(\d+)\s+(\w+)\s+"([^"]*)"', line)
        if m:
            out[(m.group(2), m.group(3))] = int(m.group(1))
    return out


def rect_of(text, role, name):
    m = re.search(r'#(\d+)\s+' + re.escape(role) + r'\s+"' + re.escape(name) + r'"[^\n]*?@(-?\d+),(-?\d+)\s+(\d+)x(\d+)', text)
    if not m:
        return None
    x, y, w, h = map(int, m.groups()[1:])
    return x, y, w, h


def main():
    subprocess.run([str(HELPER), "ensure"], capture_output=True, text=True, timeout=20)
    rpc("window", {"action": "close", "target": TARGET, "observe": False}, session=SESSION, timeout=10)
    launch = rpc("launch", {"app": str(FIXTURE), "mode": "auto", "max_width": 800}, session=SESSION, timeout=20)
    if not launch.get("ok"):
        raise SystemExit(f"fixture launch failed: {launch.get('error')}")
    full_image_bytes = (launch.get("image") or {}).get("rawBytes") or 0
    full_image_dims = ((launch.get("image") or {}).get("width"), (launch.get("image") or {}).get("height"))
    tree = rpc("observe", {"target": TARGET, "mode": "ax", "full": True, "include_screenshot": False, "max_elements": 60}, session=SESSION, timeout=15)
    ids = ids_from_tree(tree["text"])
    name_id = ids[("edit", "Name")]
    toggle_id = ids[("checkbox", "Enable feature")]
    apply_id = ids[("button", "Apply")]
    items = [ids[("listitem", n)] for n in ("First item", "Second item", "Third item")]
    apply_rect = rect_of(tree["text"], "button", "Apply")

    result = {"fixture": FIXTURE.name, "full_image_bytes": full_image_bytes, "full_image_dims": full_image_dims}

    # 1. No-change observation latency (incremental path: AX + capture + pixel diff, no image returned)
    nochange_ms, nochange_changed, nochange_images, nochange_cpu = [], 0, 0, []
    for _ in range(30):
        o = rpc("observe", {"target": TARGET, "mode": "auto", "max_width": 800}, session=SESSION, timeout=15)
        if not o.get("ok"):
            raise SystemExit(f"observe failed: {o.get('error')}")
        meta = o.get("meta") or {}
        nochange_ms.append(meta.get("totalMs", o.get("_client_ms")))
        nochange_cpu.append(o.get("_client_ms"))
        if o.get("image"):
            nochange_images += 1
        if o.get("changed"):
            nochange_changed += 1
    result["observe_no_change"] = {
        **summarize(nochange_ms), "client_rpc": summarize(nochange_cpu), "any_change_reported": nochange_changed, "images_returned": nochange_images,
    }

    # 2. Repeated semantic action + automatic verification cycles
    by_action = {}
    image_bytes, image_pixels, action_ms, total_ms, verify_ok, action_ok = [], [], [], [], 0, 0
    vias = {k: {} for k in ("set_value", "toggle", "select", "invoke")}
    cycles = 12
    N = cycles
    for i in range(cycles):
        text = f"Bench {i:02d}"
        expected_checked = (i % 2 == 0)
        item_name = ("First item", "Second item", "Third item")[i % 3]
        item_id = items[i % 3]
        steps = [
            ("set_value", {"action": "set_value", "element": name_id, "text": text, "max_elements": 30}, lambda o: text in o.get("text", ""), "ValuePattern"),
            ("toggle", {"action": "toggle", "element": toggle_id, "max_elements": 30}, lambda o: ("{checked" in "".join(l for l in o.get("text", "").splitlines() if "checkbox" in l)) == expected_checked, "TogglePattern"),
            ("select", {"action": "select", "element": item_id, "max_elements": 30}, lambda o: any(("listitem" in l and item_name in l and "{selected" in l) for l in o.get("text", "").splitlines()), "SelectionItemPattern"),
            ("invoke", {"action": "invoke", "element": apply_id, "max_elements": 30, "settle_ms": 120}, lambda o: "Applying" in o.get("text", "") or "Applied" in o.get("text", ""), "InvokePattern"),
        ]
        for act, params, verify, expected_via in steps:
            o = rpc("act", params, session=SESSION, timeout=15)
            ok = bool(o.get("ok"))
            action_ok += ok
            meta = o.get("meta") or {}
            if ok:
                action_ms.append(meta.get("actMs", 0)); total_ms.append(meta.get("totalMs", 0))
                via = o.get("via", "")
                vias[act][via] = vias[act].get(via, 0) + 1
                good = verify(o) and (via.startswith(expected_via) if act != "set_value" else via == expected_via)
                verify_ok += good
                img = o.get("image")
                if img:
                    image_bytes.append(img.get("rawBytes", 0)); image_pixels.append(img.get("width", 0) * img.get("height", 0))
                by_action.setdefault(act, {"actMs": [], "totalMs": [], "ok": 0, "verified": 0})
                by_action[act]["actMs"].append(meta.get("actMs", 0)); by_action[act]["totalMs"].append(meta.get("totalMs", 0))
                by_action[act]["ok"] += 1; by_action[act]["verified"] += int(good)
            else:
                print("ACTION FAILED", act, o.get("error"))
        # wait for async Apply completion and verify through AX text
        w = rpc("wait", {"for": "text", "target": TARGET, "text": f"Applied: {text}", "timeout_ms": 3000, "poll_ms": 90, "observe": False}, session=SESSION, timeout=10)
        action_ok += bool(w.get("ok")); verify_ok += bool(w.get("satisfied"))

    result["actions"] = {
        "cycles": cycles, "action_calls": action_ok, "verifications_passed": verify_ok,
        "act_ms": summarize(action_ms), "total_ms_incl_settle_and_delta_observation": summarize(total_ms),
        "incremental_image_bytes": summarize(image_bytes),
        "incremental_image_pixels": summarize(image_pixels),
        "image_bytes_reduction_vs_full_pct": round(100 * (1 - statistics.mean(image_bytes) / full_image_bytes), 1) if image_bytes and full_image_bytes else None,
        "per_action": {k: {"n": v["ok"], "verified": v["verified"], "actMs": summarize(v["actMs"]), "totalMs": summarize(v["totalMs"]), "via": vias[k]} for k, v in by_action.items()},
    }

    # 3. Semantic invoke vs coordinate mouse click (no observation, same button and effect)
    sem_ms, mouse_ms, wait_ms = [], [], []
    for i in range(6):
        rpc("act", {"action": "set_value", "element": name_id, "text": f"Mode {i}", "observe": False}, session=SESSION, timeout=15)
        if i % 2 == 0:
            o = rpc("act", {"action": "invoke", "element": apply_id, "observe": False}, session=SESSION, timeout=15)
            sem_ms.append((o.get("meta") or {}).get("actMs", 0))
        else:
            o = rpc("act", {"action": "click", "target": TARGET, "x": apply_rect[0] + apply_rect[2] // 2, "y": apply_rect[1] + apply_rect[3] // 2, "observe": False}, session=SESSION, timeout=15)
            mouse_ms.append((o.get("meta") or {}).get("actMs", 0))
        t = time.perf_counter()
        w = rpc("wait", {"for": "text", "target": TARGET, "text": f"Applied: Mode {i}", "timeout_ms": 3000, "poll_ms": 80, "observe": False}, session=SESSION, timeout=10)
        wait_ms.append((w.get("waitedMs", 0), bool(w.get("satisfied"))))
    result["semantic_vs_coordinate_click"] = {
        "semantic_invoke_actMs": summarize(sem_ms), "mouse_coordinate_click_actMs": summarize(mouse_ms),
        "wait_for_async_text_450ms_worker": {"waitedMs": summarize([w[0] for w in wait_ms]), "all_satisfied": all(w[1] for w in wait_ms)},
    }

    result["reliability"] = {
        "action_calls_total": action_ok, "actions_ok": action_ok,
        "verifications_passed": verify_ok, "verifications_total": cycles * 5,
    }

    # cleanup
    rpc("window", {"action": "close", "target": TARGET, "observe": False}, session=SESSION, timeout=10)
    out_path = HERE / "benchmark_results.json"
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
