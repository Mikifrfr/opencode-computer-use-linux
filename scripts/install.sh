#!/usr/bin/env bash
# One-command installer for OpenCode Computer Use on Linux source checkouts.
#
#   bash scripts/install.sh [options]
#
# Verifies Python, builds the optional Wayland sidecar (best effort), installs
# the default helper policy when the launcher exists, registers this checkout
# in the global OpenCode config "plugins" array, and adds the desktop_use
# approval rule. Comments/formatting in opencode.json(c) are preserved.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER="$ROOT/helper/linux/desktop-helper"
MIN_OPENCODE="2.5.0"

usage() {
  cat <<EOF
OpenCode Computer Use installer (Linux)

Usage
  bash scripts/install.sh [options]

Options
  -n, --dry-run      Show what would happen without changing anything
  -y, --yes          Assume yes (accepted for parity with Windows; no prompts)
      --no-runtime   Skip the helper runtime/version check
  -h, --help         Show this help

What it does
  1. Verifies python3 (3.10+) and OpenCode (if opencode is on PATH)
  2. Builds the optional Wayland sidecar helper/linux/cua-wl/cua-wl (best effort;
     skips cleanly when gcc/pkg-config/libwayland-dev are missing)
  3. Installs the default policy with helper/linux/desktop-helper install-policy
     when the launcher exists (existing policy is kept)
  4. Registers this source checkout in the global OpenCode config "plugins"
     array and adds { "action": "desktop_use", "resource": "*", "effect": "ask" }
     to "permissions" when no desktop_use rule exists
  5. Verifies helper/linux/desktop-helper version (unless --no-runtime)

Dependencies (Debian/Ubuntu names)
  Required: python3, python3-gi, gir1.2-atspi-2.0, gir1.2-gtk-3.0,
            gir1.2-gdkpixbuf-2.0, python3-cairo, gir1.2-pango-1.0
  Optional: tesseract-ocr (OCR), wl-clipboard + wtype (Wayland clipboard/text),
            /dev/uinput write access (virtual keyboard/pointer input on Wayland/XWayland; usually granted by udev ACLs),
            libwayland-dev + gcc + pkg-config (cua-wl sidecar),
            at-spi2-core + dbus-x11 (accessibility bus on minimal systems).
  xdotool is not required.
EOF
}

DRY_RUN=0
NO_RUNTIME=0
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY_RUN=1 ;;
    -y|--yes) : ;;
    --no-runtime) NO_RUNTIME=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "[!] Unknown option: $arg. Run with --help for usage." >&2
      exit 2
      ;;
  esac
done

echo "OpenCode Computer Use installer (Linux)"
echo

# --- Python 3.10+ -----------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
  echo "[!] python3 was not found on PATH. Install Python 3.10+ and PyGObject/AT-SPI:" >&2
  echo "    sudo apt install python3 python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 python3-cairo gir1.2-pango-1.0" >&2
  exit 1
fi
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
  echo "[!] Python 3.10 or newer is required (found $(python3 --version 2>&1))." >&2
  exit 1
fi
echo "[ok] $(python3 --version 2>&1)"

# --- OpenCode version (soft if opencode is not on PATH) ---------------------
if command -v opencode >/dev/null 2>&1; then
  raw_version="$(opencode --version 2>&1 || true)"
  version="$(printf '%s' "$raw_version" | sed -E 's/\x1b\[[0-9;]*m//g' | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
  if [[ -n "$version" ]]; then
    if [[ "$(printf '%s\n%s\n' "$MIN_OPENCODE" "$version" | sort -V | head -n1)" != "$MIN_OPENCODE" ]]; then
      echo "[!] OpenCode $MIN_OPENCODE or newer is required (found \"$raw_version\")." >&2
      exit 1
    fi
    echo "[ok] OpenCode $version"
  else
    echo "[warn] Could not parse OpenCode version from: $raw_version"
  fi
else
  echo "[warn] opencode was not found on PATH; skipping OpenCode version check (install OpenCode V2.5+ to use the plugin)."
fi

# --- Build optional Wayland sidecar (best effort) ---------------------------
if [[ $DRY_RUN -eq 1 ]]; then
  echo "[dry-run] bash scripts/build-helper-linux.sh"
else
  echo "-> Building optional Wayland sidecar (best effort)..."
  if [[ -f "$ROOT/scripts/build-helper-linux.sh" ]]; then
    if ! bash "$ROOT/scripts/build-helper-linux.sh"; then
      echo "[warn] build-helper-linux.sh did not complete; continuing (the X11/AT-SPI helper still works)."
    fi
  else
    echo "[warn] scripts/build-helper-linux.sh not found; skipping sidecar build."
  fi
fi

if [[ -f "$HELPER" ]]; then
  if [[ ! -x "$HELPER" && $DRY_RUN -eq 0 ]]; then
    chmod +x "$HELPER" 2>/dev/null || true
  fi
else
  echo "[warn] Linux helper launcher not found at $HELPER"
fi

# --- Install default policy (non-fatal) -------------------------------------
if [[ -x "$HELPER" ]]; then
  if [[ $DRY_RUN -eq 1 ]]; then
    echo "[dry-run] helper/linux/desktop-helper install-policy"
  else
    echo "-> Installing default app-scoped policy (existing policy is kept)..."
    if "$HELPER" install-policy; then
      echo "[ok] Default policy installed"
    else
      echo "[warn] helper install-policy did not complete; continuing (the helper will create defaults on first use)."
    fi
  fi
else
  echo "[skip] Helper launcher not found/executable; skipping policy install"
fi

# --- Resolve OpenCode global config file ------------------------------------
CONFIG_DIR="${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/opencode}"
CONFIG_FILE=""
for candidate in \
  "$CONFIG_DIR/opencode.json" \
  "$CONFIG_DIR/opencode.jsonc" \
  "$CONFIG_DIR/.opencode/opencode.json" \
  "$CONFIG_DIR/.opencode/opencode.jsonc"; do
  if [[ -f "$candidate" ]]; then
    CONFIG_FILE="$candidate"
    break
  fi
done
if [[ -z "$CONFIG_FILE" ]]; then
  CONFIG_FILE="$CONFIG_DIR/opencode.json"
fi

# --- Register plugin in "plugins" + desktop_use rule ------------------------
if [[ $DRY_RUN -eq 1 ]]; then
  echo "[dry-run] register $ROOT in the \"plugins\" array of $CONFIG_FILE"
  echo "[dry-run] ensure desktop_use permission rule in $CONFIG_FILE"
else
  config_done=0
  # Prefer node + jsonc-parser (repo node_modules) when available; it uses the
  # same tested edit helpers as scripts/install.mjs. Otherwise fall back to an
  # embedded Python JSONC-preserving editor (no npm install required).
  if command -v node >/dev/null 2>&1; then
    node_config_rc=0
    if CONFIG_FILE="$CONFIG_FILE" CUA_ROOT="$ROOT" node --input-type=module -e '
      import { pathToFileURL } from "node:url";
      let mod;
      try {
        mod = await import(pathToFileURL(process.env.CUA_ROOT + "/scripts/install.mjs").href);
      } catch (error) {
        process.exit(3);
      }
      const file = process.env.CONFIG_FILE;
      const root = process.env.CUA_ROOT;
      try {
        const plugins = mod.ensurePluginsEntry(file, root);
        const rule = mod.ensurePermissionRule(file);
        console.log(plugins.changed
          ? "    Registered local plugin in " + plugins.path
          : "    Local plugin already registered in " + plugins.path);
        console.log(rule.changed
          ? "    Added desktop_use approval rule to " + rule.path
          : "    desktop_use rules already configured in " + rule.path);
      } catch (error) {
        console.error("[!] " + (error && error.message ? error.message : String(error)));
        process.exit(4);
      }
    '; then
      config_done=1
    else
      node_config_rc=$?
      if [[ $node_config_rc -eq 4 ]]; then
        echo "[!] Could not update OpenCode configuration in $CONFIG_FILE; fix the file and run the installer again." >&2
        exit 1
      fi
      echo "    node/jsonc-parser config edit unavailable; using Python JSONC fallback..."
    fi
  fi

  if [[ $config_done -eq 0 ]]; then
    python3 - "$CONFIG_FILE" "$ROOT" <<'PY'
import json
import os
import re
import sys

config_file = sys.argv[1]
root = os.path.abspath(sys.argv[2])


def fail(message):
    sys.stderr.write("[!] " + message + "\n")
    raise SystemExit(1)


def lex(text):
    tokens = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated block comment")
            i = j + 2
            continue
        if c == '"':
            start = i
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            else:
                raise ValueError("unterminated string")
            raw = text[start:i]
            try:
                value = json.loads(raw)
            except Exception:
                value = raw[1:-1]
            tokens.append(("string", value, start, i))
            continue
        if c in "{}[]:,":
            tokens.append((c, c, i, i + 1))
            i += 1
            continue
        start = i
        while i < n and text[i] not in ' \t\r\n{}[]:,"/':
            i += 1
        tokens.append(("literal", text[start:i], start, i))
    return tokens


def strip_jsonc(text):
    out = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated block comment")
            chunk = text[i:j + 2]
            out.append("\n" * chunk.count("\n") if "\n" in chunk else " ")
            i = j + 2
            continue
        if c == ",":
            k = i + 1
            while k < n:
                if text[k] in " \t\r\n":
                    k += 1
                    continue
                if text[k] == "/" and k + 1 < n and text[k + 1] == "/":
                    while k < n and text[k] != "\n":
                        k += 1
                    continue
                if text[k] == "/" and k + 1 < n and text[k + 1] == "*":
                    j = text.find("*/", k + 2)
                    if j < 0:
                        raise ValueError("unterminated block comment")
                    k = j + 2
                    continue
                break
            if k < n and text[k] in "}]":
                out.append(" ")
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_config(text):
    cleaned = strip_jsonc(text)
    cfg = json.loads(cleaned) if cleaned.strip() else {}
    if not isinstance(cfg, dict):
        raise ValueError("top-level value must be an object")
    return cfg


def matching(tokens, idx):
    open_ch = tokens[idx][0]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    for j in range(idx, len(tokens)):
        if tokens[j][0] == open_ch:
            depth += 1
        elif tokens[j][0] == close_ch:
            depth -= 1
            if depth == 0:
                return j
    raise ValueError("unbalanced brackets")


def find_top_level_key(tokens, obj_close, key):
    i = 1
    while i < obj_close:
        t = tokens[i]
        if t[0] != "string":
            i += 1
            continue
        if i + 1 >= obj_close or tokens[i + 1][0] != ":":
            i += 1
            continue
        val_idx = i + 2
        if val_idx >= obj_close:
            raise ValueError("missing value")
        if tokens[val_idx][0] in ("[", "{"):
            end_idx = matching(tokens, val_idx)
        else:
            end_idx = val_idx
        if t[1] == key:
            return i, val_idx, end_idx
        i = end_idx + 1
    return None


def leading_ws(text, pos):
    line_start = text.rfind("\n", 0, pos) + 1
    prefix = text[line_start:pos]
    m = re.match(r"[ \t]*", prefix)
    return m.group(0) if m else ""


def insert_missing_key(text, tokens, obj_close, key, item_json):
    obj_open_end = tokens[0][3]
    obj_close_start = tokens[obj_close][2]
    inner = tokens[1:obj_close]
    key_indent = None
    i = 1
    while i < obj_close:
        t = tokens[i]
        if t[0] == "string" and i + 1 < obj_close and tokens[i + 1][0] == ":":
            key_indent = leading_ws(text, t[2])
            break
        if t[0] in ("[", "{"):
            i = matching(tokens, i) + 1
        else:
            i += 1
    line_start = text.rfind("\n", 0, tokens[0][2]) + 1
    prefix = text[line_start:tokens[0][2]]
    obj_indent = leading_ws(text, tokens[0][2]) if prefix.strip() == "" else ""
    if key_indent is None:
        key_indent = obj_indent + "  "
    pair = json.dumps(key) + ": [" + item_json + "]"
    if not inner:
        cl_start = text.rfind("\n", 0, obj_close_start) + 1
        cprefix = text[cl_start:obj_close_start]
        close_indent = cprefix if cprefix.strip() == "" and cl_start > obj_open_end else obj_indent
        insertion = "\n" + key_indent + pair + "\n" + close_indent
        return text[:obj_open_end] + insertion + text[obj_open_end:]
    last = inner[-1]
    if last[0] == ",":
        insertion = "\n" + key_indent + pair
    else:
        insertion = ",\n" + key_indent + pair
    pos = last[3]
    return text[:pos] + insertion + text[pos:]


def insert_array_item(text, tokens, key_tok, open_idx, close_idx, item_json):
    key_indent = leading_ws(text, tokens[key_tok][2])
    item_indent = key_indent + "  "
    inner = tokens[open_idx + 1:close_idx]
    open_end = tokens[open_idx][3]
    if not inner:
        close_start = tokens[close_idx][2]
        cl_start = text.rfind("\n", 0, close_start) + 1
        cprefix = text[cl_start:close_start]
        close_indent = cprefix if cprefix.strip() == "" and cl_start > open_end else key_indent
        insertion = "\n" + item_indent + item_json + "\n" + close_indent
        return text[:open_end] + insertion + text[open_end:]
    last = inner[-1]
    if last[0] == ",":
        insertion = "\n" + item_indent + item_json
    else:
        insertion = ",\n" + item_indent + item_json
    pos = last[3]
    return text[:pos] + insertion + text[pos:]


def add_array_item(text, key, item):
    tokens = lex(text)
    if not tokens or tokens[0][0] != "{":
        raise ValueError("top-level JSON value must be an object")
    obj_close = matching(tokens, 0)
    found = find_top_level_key(tokens, obj_close, key)
    item_json = json.dumps(item)
    if found is None:
        return insert_missing_key(text, tokens, obj_close, key, item_json)
    key_tok, val_idx, end_idx = found
    if tokens[val_idx][0] != "[":
        raise ValueError('"%s" must be an array' % key)
    return insert_array_item(text, tokens, key_tok, val_idx, end_idx, item_json)


def entry_matches(entry, base_dir):
    value = entry[0] if isinstance(entry, list) and entry else entry
    if not isinstance(value, str):
        return False
    resolved = os.path.abspath(value if os.path.isabs(value) else os.path.join(base_dir, value))
    return resolved == root


existing = os.path.exists(config_file)
raw = ""
if existing:
    try:
        with open(config_file, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        fail("Could not read %s: %s" % (config_file, exc))
base = raw if raw.strip() else "{}"
try:
    cfg = parse_config(base)
except Exception as exc:
    fail("Could not parse %s as JSON/JSONC. Fix the file and run the installer again. (%s)" % (config_file, exc))

plugins = cfg.get("plugins")
if plugins is not None and not isinstance(plugins, list):
    fail('"plugins" in %s must be an array.' % config_file)
permissions = cfg.get("permissions")
if permissions is not None and not isinstance(permissions, list):
    fail('"permissions" in %s must be an array.' % config_file)

base_dir = os.path.dirname(os.path.abspath(config_file))
plugin_present = isinstance(plugins, list) and any(entry_matches(e, base_dir) for e in plugins)
rule_present = isinstance(permissions, list) and any(
    isinstance(r, dict) and r.get("action") == "desktop_use" for r in permissions
)

updated = base
changed = False
try:
    if not plugin_present:
        updated = add_array_item(updated, "plugins", root)
        changed = True
    if not rule_present:
        updated = add_array_item(updated, "permissions", {"action": "desktop_use", "resource": "*", "effect": "ask"})
        changed = True
except Exception as exc:
    fail("Could not update %s: %s" % (config_file, exc))

if changed:
    try:
        checked = parse_config(updated)
        checked_plugins = checked.get("plugins")
        checked_permissions = checked.get("permissions")
        if not isinstance(checked_plugins, list) or not any(entry_matches(e, base_dir) for e in checked_plugins):
            raise ValueError("generated plugins array is invalid")
        if not isinstance(checked_permissions, list) or not any(
            isinstance(r, dict) and r.get("action") == "desktop_use" for r in checked_permissions
        ):
            raise ValueError("generated permissions array is invalid")
    except Exception as exc:
        fail("Internal error: generated configuration for %s is invalid (%s)." % (config_file, exc))
    if not updated.endswith("\n"):
        updated += "\n"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(config_file)), exist_ok=True)
        with open(config_file, "w", encoding="utf-8") as fh:
            fh.write(updated)
    except OSError as exc:
        fail("Could not write %s: %s" % (config_file, exc))
    print("    Updated OpenCode configuration in %s" % config_file)
else:
    print("    Local plugin already registered in %s" % config_file)
    print("    desktop_use rules already configured in %s" % config_file)
PY
  fi
fi

# --- Helper runtime check (non-fatal on headless setups) --------------------
if [[ $NO_RUNTIME -eq 1 ]]; then
  echo "[skip] Runtime check skipped (--no-runtime)"
else
  if [[ $DRY_RUN -eq 1 ]]; then
    echo "[dry-run] helper/linux/desktop-helper version"
  elif [[ -x "$HELPER" ]]; then
    if helper_version="$("$HELPER" version 2>&1)"; then
      echo "[ok] DesktopHelper $helper_version is ready"
    else
      echo "[warn] helper/linux/desktop-helper version failed: $helper_version"
      echo "    Install dependencies: sudo apt install python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 python3-cairo gir1.2-pango-1.0"
      echo "    Optional: tesseract-ocr (OCR), wl-clipboard/wtype (Wayland clipboard/text), libwayland-dev (cua-wl sidecar)."
    fi
  else
    echo "[warn] Helper launcher not found at $HELPER"
  fi
fi

echo
echo "Done. OpenCode applies plugin configuration live; use /reload if the desktop tools are not listed yet."
echo "Verify with: helper/linux/desktop-helper status"
if [[ $DRY_RUN -eq 0 ]]; then
  echo 'Try asking: "Run desktop.windows() and tell me which apps are open."'
fi
