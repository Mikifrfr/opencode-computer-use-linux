#!/usr/bin/env bash
# Build the optional Wayland sidecar helper/linux/cua-wl/cua-wl.
# The Python helper (helper/linux/desktop-helper) still works on X11/AT-SPI
# without it; COSMIC/Wayland toplevel enumeration/actions/capture use this
# sidecar when present. Missing Wayland development headers are skipped cleanly.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WL_DIR="$ROOT/helper/linux/cua-wl"
LAUNCHER="$ROOT/helper/linux/desktop-helper"
OUT="$WL_DIR/cua-wl"

if [[ -f "$LAUNCHER" ]]; then
  chmod +x "$LAUNCHER" 2>/dev/null || true
fi

SRC=""
if [[ -f "$WL_DIR/cua_wl.c" ]]; then
  SRC="$WL_DIR/cua_wl.c"
elif [[ -f "$WL_DIR/cua-wl.c" ]]; then
  SRC="$WL_DIR/cua-wl.c"
else
  echo "[build-helper-linux] source not found: $WL_DIR/cua_wl.c (cannot build the Wayland sidecar)" >&2
  exit 1
fi

if ! command -v gcc >/dev/null 2>&1; then
  echo "[build-helper-linux] gcc not found; skipping Wayland sidecar build (X11/AT-SPI helper still works)."
  exit 0
fi
if ! command -v pkg-config >/dev/null 2>&1; then
  echo "[build-helper-linux] pkg-config not found; skipping Wayland sidecar build (X11/AT-SPI helper still works)."
  exit 0
fi
if ! pkg-config --exists wayland-client 2>/dev/null; then
  echo "[build-helper-linux] wayland-client development headers not found; skipping Wayland sidecar build."
  echo "[build-helper-linux] Install libwayland-dev (and gcc/pkg-config) to enable COSMIC Wayland support; the X11/AT-SPI helper still works."
  exit 0
fi

mapfile -t PROTO_SRCS < <(find "$WL_DIR/protocols" -maxdepth 1 -name '*-protocol.c' | sort)
if [[ ${#PROTO_SRCS[@]} -eq 0 ]]; then
  echo "[build-helper-linux] no protocol C sources found in $WL_DIR/protocols" >&2
  exit 1
fi

CFLAGS="$(pkg-config --cflags wayland-client)"
LIBS="$(pkg-config --libs wayland-client)"

echo "[build-helper-linux] compiling $OUT"
TMP_OUT="${OUT}.tmp.$$"
trap 'rm -f "$TMP_OUT"' EXIT
# shellcheck disable=SC2086
gcc -O2 -Wall $CFLAGS -I"$WL_DIR" "$SRC" "${PROTO_SRCS[@]}" -o "$TMP_OUT" $LIBS -lm
chmod +x "$TMP_OUT"
mv -f "$TMP_OUT" "$OUT"
trap - EXIT
echo "[build-helper-linux] built $OUT"
