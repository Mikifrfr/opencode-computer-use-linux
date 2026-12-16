"""Image capture conversion, diffing, annotation and JPEG encoding.

Internal image representation: canonical opaque BGRA (bytes per pixel B,G,R,A
with A=255), top-down, stride = width * 4.  This maps directly onto Cairo's
little-endian FORMAT_RGB24 surfaces.
"""

from __future__ import annotations

import base64
import math
import os
from dataclasses import dataclass, field
from typing import Any

import cairo

from .util import CuaError, rect_intersect

try:
    import gi

    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib, Pango, PangoCairo
except Exception:  # pragma: no cover - environment without gi
    Pango = None  # type: ignore
    PangoCairo = None  # type: ignore
    GdkPixbuf = None  # type: ignore
    GLib = None  # type: ignore


@dataclass
class Image:
    data: bytes  # canonical BGRA, stride = width*4, alpha byte 255
    width: int
    height: int

    @property
    def stride(self) -> int:
        return self.width * 4

    def region(self) -> list[int]:
        return [0, 0, self.width, self.height]


def bgra_from_raw(data: bytes, width: int, height: int, stride: int, fmt: str) -> bytes:
    """Convert a raw capture buffer into canonical opaque BGRA."""
    n = width * height
    if fmt in ("bgra", "bgrx"):
        if stride == width * 4:
            ba = bytearray(data[: n * 4])
        else:
            ba = bytearray()
            for y in range(height):
                ba += data[y * stride : y * stride + width * 4]
        ba[3::4] = b"\xff" * n
        return bytes(ba)
    if fmt in ("rgba", "rgbx"):
        if stride == width * 4:
            src = data
        else:
            src = b"".join(
                data[y * stride : y * stride + width * 4] for y in range(height)
            )
        out = bytearray(n * 4)
        out[0::4] = src[2::4]
        out[1::4] = src[1::4]
        out[2::4] = src[0::4]
        out[3::4] = b"\xff" * n
        return bytes(out)
    if fmt in ("bgr", "bgr24"):
        # 3 bytes per pixel packed BGR
        ba = bytearray(n * 4)
        src = data
        ba[0::4] = src[0::3]
        ba[1::4] = src[1::3]
        ba[2::4] = src[2::3]
        ba[3::4] = b"\xff" * n
        return bytes(ba)
    raise ValueError(f"unsupported pixel format {fmt!r}")


def crop_image(img: Image, x: int, y: int, w: int, h: int) -> Image:
    if x == 0 and y == 0 and w == img.width and h == img.height:
        return img
    stride = img.width * 4
    rows = []
    for yy in range(y, y + h):
        off = yy * stride + x * 4
        rows.append(img.data[off : off + w * 4])
    return Image(b"".join(rows), w, h)


def is_nearly_uniform(img: Image) -> bool:
    """Mirrors Vision.IsNearlyUniform: sampled luminance range/dark test."""
    w, h = img.width, img.height
    if w <= 0 or h <= 0:
        return True
    step_x = max(1, w // 32)
    step_y = max(1, h // 32)
    samples = 0
    mn = 10**9
    mx = -10**9
    non_black = 0
    data = img.data
    stride = w * 4
    try:
        y = step_y // 2
        while y < h:
            x = step_x // 2
            row = y * stride
            while x < w:
                i = row + x * 4
                b = data[i]
                g = data[i + 1]
                r = data[i + 2]
                lum = (r * 3 + g * 6 + b) // 10
                if lum < mn:
                    mn = lum
                if lum > mx:
                    mx = lum
                if lum > 12:
                    non_black += 1
                samples += 1
                x += step_x
            y += step_y
    except Exception:
        return False
    if samples == 0:
        return True
    return (mx - mn) < 6 or non_black == 0


@dataclass
class DiffResult:
    changed_cells: int
    total_cells: int
    cells: list[tuple[int, int]] = field(default_factory=list)
    clusters: list[list[int]] = field(default_factory=list)
    cell_bbox: list[int] = field(default_factory=lambda: [0, 0, 0, 0])

    @property
    def fraction(self) -> float:
        if self.total_cells == 0:
            return 1.0
        return self.changed_cells / self.total_cells


def diff_images(
    prev: bytes,
    prev_w: int,
    prev_h: int,
    cur: bytes,
    cur_w: int,
    cur_h: int,
    cell: int = 48,
    threshold: int = 24,
    sample_step: int = 4,
) -> DiffResult:
    """Grid diff with 8-connected clusters (mirrors Vision.Diff)."""
    if prev_w != cur_w or prev_h != cur_h:
        return DiffResult(1, 1, [], [], [0, 0, cur_w, cur_h])
    if cur_w <= 0 or cur_h <= 0:
        return DiffResult(0, 0, [], [], [0, 0, 0, 0])
    cols = (cur_w + cell - 1) // cell
    rows = (cur_h + cell - 1) // cell
    total_cells = cols * rows
    stride = cur_w * 4
    changed: list[tuple[int, int]] = []
    changed_set: set[tuple[int, int]] = set()
    # Avoid attribute lookups in hot loop
    p = prev
    c = cur
    th = threshold
    for cy in range(rows):
        y0 = cy * cell
        y1 = min(cur_h, y0 + cell)
        for cx in range(cols):
            x0 = cx * cell
            x1 = min(cur_w, x0 + cell)
            hit = False
            for y in range(y0, y1, sample_step):
                row_off = y * stride
                for x in range(x0, x1, sample_step):
                    i = row_off + x * 4
                    db = c[i] - p[i]
                    if db < 0:
                        db = -db
                    dg = c[i + 1] - p[i + 1]
                    if dg < 0:
                        dg = -dg
                    dr = c[i + 2] - p[i + 2]
                    if dr < 0:
                        dr = -dr
                    if (db * 2 + dg * 5 + dr * 3) // 10 > th:
                        hit = True
                        break
                if hit:
                    break
            if hit:
                changed.append((cx, cy))
                changed_set.add((cx, cy))
    if not changed:
        return DiffResult(0, total_cells, [], [], [0, 0, 0, 0])
    xs = [k[0] for k in changed]
    ys = [k[1] for k in changed]
    min_cx, max_cx = min(xs), max(xs)
    min_cy, max_cy = min(ys), max(ys)
    bbox = [
        min_cx * cell,
        min_cy * cell,
        min(cur_w, (max_cx + 1) * cell) - min_cx * cell,
        min(cur_h, (max_cy + 1) * cell) - min_cy * cell,
    ]
    # 8-connected clusters via BFS
    seen: set[tuple[int, int]] = set()
    clusters: list[tuple[int, list[int]]] = []
    for start in changed:
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        comp: list[tuple[int, int]] = []
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nb = (x + dx, y + dy)
                    if nb in changed_set and nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
        cxs = [k[0] for k in comp]
        cys = [k[1] for k in comp]
        x0c, x1c = min(cxs), max(cxs)
        y0c, y1c = min(cys), max(cys)
        r = [
            x0c * cell,
            y0c * cell,
            min(cur_w, (x1c + 1) * cell) - x0c * cell,
            min(cur_h, (y1c + 1) * cell) - y0c * cell,
        ]
        clusters.append((len(comp), r))
    clusters.sort(key=lambda t: (-t[0], -(t[1][2] * t[1][3])))
    return DiffResult(
        len(changed),
        total_cells,
        changed,
        [r for _, r in clusters],
        bbox,
    )


CONTAINER_ROLES = {
    "window", "pane", "titlebar", "menubar", "toolbar", "group", "list",
    "progressbar", "image", "separator", "header", "scrollbar", "text", "menu",
}
PATTERN_ACTIONS = {"invoke", "toggle", "select", "expand", "set_value", "scroll", "scroll_into_view"}


def should_annotate(el: Any) -> bool:
    role = el.role
    actions = el.actions or []
    has_pattern = any(a in PATTERN_ACTIONS for a in actions)
    if role in CONTAINER_ROLES:
        return role == "text" and has_pattern
    if role == "custom" and not has_pattern and not el.name:
        return False
    return True


def _clamp(v: float, lo: float, hi: float) -> float:
    if hi < lo:
        hi = lo
    return lo if v < lo else hi if v > hi else v


def _map_rect(r, crop, sx, sy):
    return [
        (r[0] - crop[0]) * sx,
        (r[1] - crop[1]) * sy,
        r[2] * sx,
        r[3] * sy,
    ]


def _intersect_float(a, b):
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    if x2 <= x1 or y2 <= y1:
        return [0.0, 0.0, 0.0, 0.0]
    return [x1, y1, x2 - x1, y2 - y1]


def _pango_layout(cr, text: str, size_pt: float, bold: bool = True):
    layout = PangoCairo.create_layout(cr)
    try:
        PangoCairo.context_set_resolution(layout.get_context(), 96.0)
    except Exception:
        pass
    desc = Pango.FontDescription.from_string(
        f"Sans {'Bold ' if bold else ''}{size_pt}"
    )
    layout.set_font_description(desc)
    layout.set_text(text, -1)
    return layout


def _encode_jpeg(out_buf: bytes | bytearray, width: int, height: int, quality: int) -> bytes:
    if GdkPixbuf is None or GLib is None:
        raise RuntimeError("GdkPixbuf (python3-gi) is required for image encoding")
    # Cairo RGB24 buffer is BGRA/BGRX; GdkPixbuf needs packed RGB.
    rgb = bytearray(width * height * 3)
    rgb[0::3] = out_buf[2::4]
    rgb[1::3] = out_buf[1::4]
    rgb[2::3] = out_buf[0::4]
    pb = GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(bytes(rgb)),
        GdkPixbuf.Colorspace.RGB,
        False,
        8,
        width,
        height,
        width * 3,
    )
    ok, buf = pb.save_to_bufferv("jpeg", ["quality"], [str(quality)])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return bytes(buf)


def render_image(
    img: Image,
    raw_region: list[int],
    crop_region: list[int],
    annotate: bool,
    elements: list[Any] | None,
    redact_rects: list[list[int]],
    max_width: int,
    max_height: int,
    full_image: bool,
    diff: DiffResult | None,
    diff_region: list[int] | None,
) -> tuple[dict[str, Any], int]:
    """Crop, scale, annotate, redact and JPEG-encode. Returns (payload, redacted_count)."""
    crop = rect_intersect(crop_region, raw_region)
    if crop[2] < 1 or crop[3] < 1:
        raise CuaError("BAD_REGION", "Requested image region is empty.")
    rel_x = crop[0] - raw_region[0]
    rel_y = crop[1] - raw_region[1]
    cw, ch = crop[2], crop[3]
    crop_img = crop_image(img, rel_x, rel_y, cw, ch)
    scale = min(1.0, max_width / cw, max_height / ch)
    out_w = max(1, int(round(cw * scale)))
    out_h = max(1, int(round(ch * scale)))
    if out_w < 1:
        out_w = 1
    if out_h < 1:
        out_h = 1

    out_buf = bytearray(out_w * out_h * 4)
    out_surf = cairo.ImageSurface.create_for_data(
        out_buf, cairo.FORMAT_RGB24, out_w, out_h, out_w * 4
    )
    src_buf = bytearray(crop_img.data)
    src_surf = cairo.ImageSurface.create_for_data(
        src_buf, cairo.FORMAT_RGB24, cw, ch, cw * 4
    )
    cr = cairo.Context(out_surf)
    cr.save()
    cr.scale(out_w / cw, out_h / ch)
    cr.set_source_surface(src_surf, 0, 0)
    pat = cr.get_source()
    pat.set_filter(cairo.FILTER_NEAREST if scale >= 0.999 else cairo.FILTER_GOOD)
    cr.paint()
    cr.restore()
    cr.identity_matrix()

    sx = out_w / cw
    sy = out_h / ch
    bounds_f = [0.0, 0.0, float(out_w), float(out_h)]

    if annotate and elements:
        label_size = 9.5 if out_w > 900 else 8.5
        outline_color = (255 / 255, 178 / 255, 44 / 255, 210 / 255)
        label_bg = (255 / 255, 178 / 255, 44 / 255, 238 / 255)
        label_fg = (22 / 255, 22 / 255, 26 / 255, 1.0)
        labeled = 0
        for el in elements:
            if not should_annotate(el):
                continue
            r = el.rect
            if r[2] < 3 or r[3] < 3:
                continue
            if not (
                r[0] < crop[0] + crop[2]
                and crop[0] < r[0] + r[2]
                and r[1] < crop[1] + crop[3]
                and crop[1] < r[1] + r[3]
            ):
                continue
            mr = _map_rect(r, crop, sx, sy)
            cl = _intersect_float(mr, bounds_f)
            if cl[2] < 4 or cl[3] < 4:
                continue
            cr.save()
            cr.set_source_rgba(*outline_color)
            cr.set_line_width(2.0)
            cr.rectangle(cl[0], cl[1], cl[2], cl[3])
            cr.stroke()
            cr.restore()
            if labeled < 110:
                label = f"#{el.id}"
                layout = _pango_layout(cr, label, label_size, bold=True)
                tw, th = layout.get_pixel_size()
                lw = max(20, tw + 4)
                lh = th + 1
                lx = _clamp(cl[0], 0, max(0, out_w - lw))
                ly = _clamp(cl[1], 0, max(0, out_h - lh))
                cr.save()
                cr.set_source_rgba(*label_bg)
                cr.rectangle(lx, ly, lw, lh)
                cr.fill()
                cr.set_source_rgba(*label_fg)
                cr.move_to(lx + 1.5, ly - 1.0)
                PangoCairo.show_layout(cr, layout)
                cr.restore()
                labeled += 1

    redacted = 0
    if redact_rects:
        fill = (12 / 255, 12 / 255, 15 / 255, 1.0)
        border = (110 / 255, 110 / 255, 125 / 255, 1.0)
        text_col = (210 / 255, 210 / 255, 215 / 255, 210 / 255)
        for rr in redact_rects:
            if rr[2] < 2 or rr[3] < 2:
                continue
            if not (
                rr[0] < crop[0] + crop[2]
                and crop[0] < rr[0] + rr[2]
                and rr[1] < crop[1] + crop[3]
                and crop[1] < rr[1] + rr[3]
            ):
                continue
            mr = _map_rect(rr, crop, sx, sy)
            cl = _intersect_float(mr, bounds_f)
            if cl[2] < 1 or cl[3] < 1:
                continue
            cr.save()
            cr.set_source_rgba(*fill)
            cr.rectangle(cl[0], cl[1], cl[2], cl[3])
            cr.fill()
            cr.set_source_rgba(*border)
            cr.set_line_width(1.5)
            cr.rectangle(cl[0], cl[1], cl[2], cl[3])
            cr.stroke()
            if cl[2] > 65 and cl[3] > 18:
                layout = _pango_layout(cr, "redacted", 8.0, bold=True)
                cr.set_source_rgba(*text_col)
                cr.move_to(cl[0] + 4, cl[1] + 2)
                PangoCairo.show_layout(cr, layout)
            cr.restore()
            redacted += 1

    out_surf.flush()
    quality = 82 if out_w < 500 else 76
    jpeg = _encode_jpeg(out_buf, out_w, out_h, quality)
    payload: dict[str, Any] = {
        "mime": "image/jpeg",
        "data": base64.b64encode(jpeg).decode("ascii"),
        "width": out_w,
        "height": out_h,
        "region": list(crop),
        "diffRegion": list(diff_region) if diff_region is not None else [0, 0, 0, 0],
        "fullImage": bool(full_image),
        "changed": True,
        "changedCells": int(diff.changed_cells) if diff is not None else 0,
        "totalCells": int(diff.total_cells) if diff is not None else 0,
        "changeFraction": round(diff.fraction, 4) if diff is not None else 0,
        "rawBytes": len(jpeg),
    }
    return payload, redacted
