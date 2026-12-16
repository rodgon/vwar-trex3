"""Zepp OS watchface (Watch Face Editor `index.js`) -> DM58 GloryFitPro v4 `.bin` converter.

Reads `.zip` packages (or extracted folders) dropped in ``download/``, parses the widget calls of
``watchface/index.js`` and maps them onto the DM58 block set. Everything the DM58 firmware cannot
render dynamically (static images, animation frames, ...) is baked into the background.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import re
import shutil
import zipfile
from typing import Any

from PIL import Image, ImageOps

from app.watchface import (
    BLOCK_BACKGROUND,
    BLOCK_BATTERY_CHARGE_DIGITS,
    BLOCK_BATTERY_IMAGES,
    BLOCK_CALORIES_DIGITS,
    BLOCK_DAY_DIGITS,
    BLOCK_DAYS_OF_WEEK,
    BLOCK_HOURS_DIGITS,
    BLOCK_HOURS_HAND,
    BLOCK_HOURS_ONES_DIGITS,
    BLOCK_HOURS_TENS_DIGITS,
    BLOCK_KILOMETRES_DIGITS,
    BLOCK_MINUTES_DIGITS,
    BLOCK_MINUTES_HAND,
    BLOCK_MINUTES_ONES_DIGITS,
    BLOCK_MINUTES_TENS_DIGITS,
    BLOCK_PULSE_DIGITS,
    BLOCK_SECONDS_DIGITS,
    BLOCK_SECONDS_HAND,
    BLOCK_STEPS_DIGITS,
    BLOCK_STEPS_IMAGES,
    BLOCK_TEMPERATURE_DIGITS,
    BLOCK_WEATHER_IMAGES,
    DM58_MAX_SIZE_BYTES,
    WatchfaceSpec,
    _BlockInput,
    _load_font,
    _render_glyph,
    compile_blocks,
    inspect_watchface_bin,
)

BLOCK_MONTH_IMAGES = 11
# Map DM58's 34 GloryFitPro weather icon slots -> Zepp OS 29-icon weather index.
_DM58_34_TO_ZEPP_29: tuple[int, ...] = (
    3, 0, 4, 5, 7, 15, 6, 13, 14, 1, 9, 12, 8, 10, 11, 2, 16,
    3, 0, 4, 5, 7, 15, 6, 13, 14, 1, 9, 12, 8, 10, 11, 2, 16,
)

DM58_SIZE = 466
# The official dials weigh ~260 KB; heavy dials made the watch reboot, so we try to stay below this.
SOFT_LIMIT_BYTES = 400_000
HASH_SUFFIX = re.compile(r"-\d+-[0-9a-f]{8,}$")

_DATA_TYPE_TO_DIGITS = {
    "BATTERY": (BLOCK_BATTERY_CHARGE_DIGITS, 3),
    "STEP": (BLOCK_STEPS_DIGITS, 5),
    "HEART": (BLOCK_PULSE_DIGITS, 3),
    "CAL": (BLOCK_CALORIES_DIGITS, 3),
    "WEATHER_CURRENT": (BLOCK_TEMPERATURE_DIGITS, 2),
    "DISTANCE": (BLOCK_KILOMETRES_DIGITS, 4),
}
_DATA_TYPE_TO_LEVEL = {
    "BATTERY": BLOCK_BATTERY_IMAGES,
    "STEP": BLOCK_STEPS_IMAGES,
}
MAX_LEVEL_FRAMES = 6
MAX_LEVEL_DIM = 220
MAX_WEATHER_DIM = 72


class ZeppImportError(Exception):
    """Raised when a package cannot be converted."""


# ---------------------------------------------------------------------------
# Package access
# ---------------------------------------------------------------------------


class _Package:
    """Uniform read access to a Zepp package stored as a `.zip` or an extracted folder."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._zip: zipfile.ZipFile | None = None
        if path.is_dir():
            self._names = [
                str(p.relative_to(path)).replace("\\", "/") for p in path.rglob("*") if p.is_file()
            ]
        else:
            self._zip = zipfile.ZipFile(path)
            self._names = [n for n in self._zip.namelist() if not n.endswith("/")]
        self._lower = {n.lower(): n for n in self._names}

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()

    def read(self, name: str) -> bytes:
        if self._zip is not None:
            return self._zip.read(name)
        return (self.path / name).read_bytes()

    def find_index_js(self) -> str | None:
        candidates = [n for n in self._names if n.endswith("index.js") and "watchface" in n.split("/")]
        if not candidates:
            return None
        # Prefer the plain layout, then default-target.
        candidates.sort(key=lambda n: ("default-target" in n, len(n)))
        return candidates[0]

    def has_compiled_only(self) -> bool:
        return any(n.endswith("index.bin") for n in self._names) and self.find_index_js() is None

    def asset_root(self, index_js: str) -> str:
        # assets/ lives next to the `watchface/` folder.
        parts = index_js.split("/")
        base = "/".join(parts[: parts.index("watchface")])
        return f"{base}/assets" if base else "assets"

    def find_asset(self, root: str, src: str) -> str | None:
        src = src.replace("\\", "/").lstrip("/")
        for cand in (f"{root}/{src}", f"{root}/{Path(src).name}"):
            hit = self._lower.get(cand.lower())
            if hit:
                return hit
        return None


# ---------------------------------------------------------------------------
# Tolerant JS object-literal parser
# ---------------------------------------------------------------------------


def _strip_comments(js: str) -> str:
    out: list[str] = []
    i, n = 0, len(js)
    quote = ""
    while i < n:
        c = js[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(js[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if c in "\"'`":
            quote = c
            out.append(c)
            i += 1
        elif c == "/" and js.startswith("//", i):
            j = js.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and js.startswith("/*", i):
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _skip_ws(s: str, i: int) -> int:
    while i < len(s) and s[i] in " \t\r\n\ufeff":
        i += 1
    return i


def _read_string(s: str, i: int) -> tuple[str, int]:
    quote = s[i]
    i += 1
    buf: list[str] = []
    while i < len(s) and s[i] != quote:
        if s[i] == "\\" and i + 1 < len(s):
            buf.append(s[i + 1])
            i += 2
            continue
        buf.append(s[i])
        i += 1
    return "".join(buf), i + 1


def _coerce_raw(raw: str) -> Any:
    raw = raw.strip()
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)
    if re.fullmatch(r"0[xX][0-9a-fA-F]+", raw):
        return int(raw, 16)
    if raw in ("true", "false"):
        return raw == "true"
    return raw


def _parse_value(s: str, i: int) -> tuple[Any, int]:
    i = _skip_ws(s, i)
    c = s[i]
    if c in "\"'":
        return _read_string(s, i)
    if c == "[":
        items: list[Any] = []
        i += 1
        while True:
            i = _skip_ws(s, i)
            if s[i] == "]":
                return items, i + 1
            val, i = _parse_value(s, i)
            items.append(val)
            i = _skip_ws(s, i)
            if s[i] == ",":
                i += 1
    if c == "{":
        return _parse_object(s, i)
    # raw expression: read until a top-level `,` `}` or `]`
    depth = 0
    j = i
    while j < len(s):
        ch = s[j]
        if ch in "\"'`":
            _, j = _read_string(s, j)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif ch == "," and depth == 0:
            break
        j += 1
    return _coerce_raw(s[i:j]), j


def _parse_object(s: str, i: int) -> tuple[dict[str, Any], int]:
    assert s[i] == "{"
    i += 1
    obj: dict[str, Any] = {}
    while True:
        i = _skip_ws(s, i)
        if s[i] == "}":
            return obj, i + 1
        if s[i] == ",":
            i += 1
            continue
        if s[i] in "\"'":
            key, i = _read_string(s, i)
        else:
            m = re.match(r"[A-Za-z_$][\w$]*", s[i:])
            if not m:
                raise ValueError(f"unexpected token at {i}: {s[i:i + 30]!r}")
            key = m.group(0)
            i += len(key)
        i = _skip_ws(s, i)
        if s[i] != ":":
            # shorthand property / method: skip
            continue
        val, i = _parse_value(s, i + 1)
        obj[key] = val


@dataclass
class _Widget:
    kind: str
    props: dict[str, Any]


def parse_widgets(js: str) -> list[_Widget]:
    clean = _strip_comments(js)
    widgets: list[_Widget] = []
    for m in re.finditer(r"createWidget\(\s*hmUI\.widget\.(\w+)\s*,\s*\{", clean):
        try:
            props, _ = _parse_object(clean, m.end() - 1)
        except Exception:  # noqa: BLE001 - tolerate exotic syntax, widget is simply skipped
            continue
        widgets.append(_Widget(m.group(1), props))
    return widgets


# ---------------------------------------------------------------------------
# Image helpers
# ---------------------------------------------------------------------------


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _enum_tail(value: Any) -> str:
    return str(value).rsplit(".", 1)[-1] if value is not None else ""


def _is_aod(props: dict[str, Any]) -> bool:
    return "AOD" in str(props.get("show_level", ""))


@dataclass
class _Ctx:
    pkg: _Package
    assets: str
    scale: float
    warnings: list[str] = field(default_factory=list)
    cache: dict[str, Image.Image | None] = field(default_factory=dict)

    def image(self, src: Any) -> Image.Image | None:
        if not isinstance(src, str) or not src or not re.fullmatch(r"[\w ./-]+\.\w+", src):
            return None
        if src in self.cache:
            return self.cache[src]
        img: Image.Image | None = None
        name = self.pkg.find_asset(self.assets, src)
        if name:
            try:
                img = Image.open(BytesIO(self.pkg.read(name))).convert("RGBA")
            except Exception:  # noqa: BLE001
                img = None
        if img is None:
            self.warnings.append(f"Imagen no legible: {src}")
        self.cache[src] = img
        return img

    def scaled(self, img: Image.Image) -> Image.Image:
        if abs(self.scale - 1.0) < 0.005:
            return img
        w = max(1, round(img.width * self.scale))
        h = max(1, round(img.height * self.scale))
        return img.resize((w, h), Image.Resampling.LANCZOS)

    def pos(self, value: Any) -> int | None:
        n = _num(value)
        return None if n is None else int(round(n * self.scale))


def _apply_spacing(img: Image.Image, space: float) -> Image.Image:
    """Bake Zepp's inter-digit spacing into the glyph width (the watch advances by frame width)."""
    space_px = int(round(space))
    if space_px == 0:
        return img
    if space_px > 0:
        out = Image.new("RGBA", (img.width + space_px, img.height), (0, 0, 0, 0))
        out.paste(img, (0, 0))
        return out
    bbox = img.getchannel("A").getbbox()
    margin = img.width - (bbox[2] if bbox else 0)
    crop = min(-space_px, max(0, margin))
    return img.crop((0, 0, max(2, img.width - crop), img.height)) if crop else img


def _fit_hand(hand: Image.Image, pivot_x: int, pivot_y: int) -> tuple[Image.Image, int, int]:
    """DM58 hand descriptors store size/pivot in one byte: trim empty margins and shrink to <=255 px."""
    bbox = hand.getchannel("A").getbbox()
    if bbox:
        left = max(0, min(bbox[0], pivot_x))
        top = max(0, min(bbox[1], pivot_y))
        right = min(hand.width, max(bbox[2], pivot_x + 1))
        bottom = min(hand.height, max(bbox[3], pivot_y + 1))
        hand = hand.crop((left, top, right, bottom))
        pivot_x -= left
        pivot_y -= top
    limit = 250
    side = max(hand.height, 2 * max(pivot_x, hand.width - pivot_x))
    if side > limit:
        k = limit / side
        hand = hand.resize((max(2, int(hand.width * k)), max(2, int(hand.height * k))), Image.Resampling.LANCZOS)
        pivot_x, pivot_y = int(pivot_x * k), int(pivot_y * k)
    return hand, pivot_x, pivot_y


def _crop_sequence_to_bbox(frames: list[Image.Image], x: int, y: int) -> tuple[list[Image.Image], int, int]:
    """Trim shared transparent borders from an image sequence and shift (x, y) accordingly."""
    boxes = [f.getchannel("A").getbbox() for f in frames if f.mode == "RGBA" or "A" in f.getbands()]
    non_empty = [b for b in boxes if b is not None]
    if not non_empty:
        return frames, x, y
    left = min(b[0] for b in non_empty)
    top = min(b[1] for b in non_empty)
    right = max(b[2] for b in non_empty)
    bottom = max(b[3] for b in non_empty)
    if left == 0 and top == 0 and right == frames[0].width and bottom == frames[0].height:
        return frames, x, y
    return [f.crop((left, top, right, bottom)) for f in frames], x + left, y + top


def _to_rgb_on_black(img: Image.Image, target_size: tuple[int, int] | None = None) -> Image.Image:
    """Composite RGBA onto pure black with uniform even dimensions for DM58 RGB565 (`black_is_transparent=True`)."""
    if target_size is not None:
        w, h = target_size
    else:
        w = img.width + (img.width % 2)
        h = img.height + (img.height % 2)
    out = Image.new("RGB", (w, h), (0, 0, 0))
    rgba = img.convert("RGBA")
    out.paste(rgba, (0, 0), rgba)
    # Preserve dark/black opaque glyphs (e.g. black digits on light dials) so RGB565 (!= 0x0000) and simulator (L > 8) render them.
    alpha = rgba.getchannel("A")
    px_alpha = alpha.get_flattened_data() if hasattr(alpha, "get_flattened_data") else alpha.getdata()
    px_rgb = out.get_flattened_data() if hasattr(out, "get_flattened_data") else out.getdata()
    if any(a >= 64 and r < 8 and g < 12 and b < 8 for a, (r, g, b) in zip(px_alpha, px_rgb)):
        fixed = [
            (8, 12, 8) if (a >= 64 and r < 8 and g < 12 and b < 8) else (r, g, b)
            for a, (r, g, b) in zip(px_alpha, px_rgb)
        ]
        out.putdata(fixed)
    return out


def _uniform_rgba_sequence(frames: list[Image.Image]) -> list[Image.Image]:
    """Pad all frames in a sequence to a single uniform even `(max_w, max_h)` size."""
    max_w = max(f.width for f in frames)
    max_h = max(f.height for f in frames)
    max_w += max_w % 2
    max_h += max_h % 2
    out: list[Image.Image] = []
    for f in frames:
        rgba = f.convert("RGBA")
        if rgba.size == (max_w, max_h):
            out.append(rgba)
        else:
            canvas = Image.new("RGBA", (max_w, max_h), (0, 0, 0, 0))
            canvas.paste(rgba, (0, 0), rgba)
            out.append(canvas)
    return out


def _dominant_glyph_color(img: Image.Image) -> tuple[int, int, int]:
    """Extract the dominant foreground RGB color from an RGBA glyph (preserving dark-on-light dials)."""
    rgba = img.convert("RGBA")
    total_r = total_g = total_b = count = 0
    opaque_count = 0
    pixels = rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata()
    for r, g, b, a in pixels:
        if a > 128:
            opaque_count += 1
            if (r + g + b) > 40:
                total_r += r
                total_g += g
                total_b += b
                count += 1
    if count > 0:
        return (total_r // count, total_g // count, total_b // count)
    if opaque_count > 0:
        return (16, 16, 16)
    return (248, 250, 252)


def _digit_pool(
    ctx: _Ctx,
    names: list[Any],
    space: float = 0.0,
    use_alpha: bool = False,
) -> tuple[list[Image.Image], int, int, int] | None:
    """Return `(14-frame pool, dx, dy, step_px)` matching DIGIT_GLYPH_CHARS (`-./0123456789:`)."""
    scaled: list[Image.Image] = []
    for name in names[:10]:
        img = ctx.image(name)
        if img is None:
            return None
        scaled.append(ctx.scaled(img).convert("RGBA"))
    if len(scaled) < 10:
        return None

    orig_w = scaled[0].width
    space_px = int(round(space * ctx.scale))
    advance_px = max(2, orig_w + space_px)

    # Crop shared transparent borders (e.g. full-canvas 464x454 sprites) and return (dx, dy) offset.
    dx = dy = 0
    boxes = [g.getchannel("A").getbbox() for g in scaled]
    non_empty = [b for b in boxes if b is not None]
    if non_empty:
        left = min(b[0] for b in non_empty)
        top = min(b[1] for b in non_empty)
        right = max(b[2] for b in non_empty)
        bottom = max(b[3] for b in non_empty)
        if left >= 4 or top >= 4 or (orig_w - right) >= 16:
            scaled = [g.crop((left, top, right, bottom)) for g in scaled]
            dx, dy = left, top
        elif space_px < 0:
            common_crop = min(-space_px, max(0, orig_w - right))
            if common_crop > 0:
                scaled = [g.crop((0, 0, max(2, g.width - common_crop), g.height)) for g in scaled]

    if space_px > 0:
        scaled = [_apply_spacing(g, space_px) for g in scaled]
    elif dx > 0 and advance_px > scaled[0].width:
        # Preserve Zepp's intended spacing between adjacent digits on cropped sprite canvases.
        scaled = [_apply_spacing(g, advance_px - g.width) for g in scaled]

    uniform = _uniform_rgba_sequence(scaled)
    w, h = uniform[0].size
    fg = _dominant_glyph_color(uniform[0])
    font = _load_font(max(8, int(h * 0.72)), bold=True)
    extra_rgb = {ch: _render_glyph(ch, w, h, fg, font) for ch in "-./:"}

    if use_alpha:
        def to_rgba(glyph_rgb: Image.Image) -> Image.Image:
            alpha = glyph_rgb.convert("L").point(lambda p: 255 if p > 8 else 0)
            out = glyph_rgb.convert("RGBA")
            out.putalpha(alpha)
            return out

        pool = [to_rgba(extra_rgb["-"]), to_rgba(extra_rgb["."]), to_rgba(extra_rgb["/"]), *uniform, to_rgba(extra_rgb[":"])]
        return pool, dx, dy, advance_px

    digits_rgb = [_to_rgb_on_black(g, target_size=(w, h)) for g in uniform]
    pool = [extra_rgb["-"], extra_rgb["."], extra_rgb["/"], *digits_rgb, extra_rgb[":"]]
    return pool, dx, dy, advance_px


def _align_x(ctx: _Ctx, props: dict[str, Any], x: int, glyph_w: int, expected_digits: int) -> int:
    w = _num(props.get("w"))
    align = _enum_tail(props.get("align_h"))
    if w is None or align not in ("CENTER_H", "RIGHT"):
        return x
    box = int(round(w * ctx.scale))
    text_w = glyph_w * expected_digits
    if align == "CENTER_H":
        return x + max(0, (box - text_w) // 2)
    return x + max(0, box - text_w)


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


def _detect_source_size(widgets: list[_Widget]) -> int:
    best = 0
    for w in widgets:
        if w.kind == "IMG" and not _is_aod(w.props):
            px, py = _num(w.props.get("x")), _num(w.props.get("y"))
            ww, hh = _num(w.props.get("w")), _num(w.props.get("h"))
            if px == 0 and py == 0 and ww and hh and abs(ww - hh) < 4:
                best = max(best, int(ww))
    return best or 480


def _paste(canvas: Image.Image, img: Image.Image, x: int, y: int) -> None:
    canvas.paste(img, (x, y), img)


def _paste_rotated_pointer(
    canvas: Image.Image,
    pointer: Image.Image,
    center_x: int,
    center_y: int,
    pivot_x: float,
    pivot_y: float,
    angle_deg: float,
) -> None:
    """Bake a rotated subdial pointer onto `canvas` around `(center_x, center_y)`."""
    import math

    rgba = pointer.convert("RGBA")
    radius = int(math.ceil(max(pivot_x, rgba.width - pivot_x, pivot_y, rgba.height - pivot_y))) + 4
    side = max(4, radius * 2)
    stage = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    stage.paste(rgba, (int(round(radius - pivot_x)), int(round(radius - pivot_y))), rgba)
    rotated = stage.rotate(-angle_deg, resample=Image.Resampling.BICUBIC, center=(radius, radius))
    canvas.paste(rotated, (center_x - radius, center_y - radius), rotated)


def _anim_first_frame(ctx: _Ctx, props: dict[str, Any]) -> Image.Image | None:
    prefix = props.get("anim_prefix") or props.get("anim_path")
    ext = props.get("anim_ext", "png")
    if not isinstance(prefix, str):
        return None
    for name in (f"{prefix}_0.{ext}", f"{prefix}_00.{ext}", f"{prefix}0.{ext}", f"{prefix}00.{ext}", f"{prefix}_1.{ext}"):
        if ctx.pkg.find_asset(ctx.assets, name):
            return ctx.image(name)
    return None


def _build_blocks(ctx: _Ctx, widgets: list[_Widget], report: dict[str, Any], bg_bits: int | None) -> list[_BlockInput]:
    mapped: list[str] = report["mapped"]
    skipped: list[dict[str, str]] = report["skipped"]

    background = Image.new("RGBA", (DM58_SIZE, DM58_SIZE), (0, 0, 0, 255))
    blocks: dict[int, _BlockInput] = {}

    def add(block: _BlockInput) -> None:
        if block.type_id in blocks:
            return
        if not (0 <= block.x <= 0xFFFF and 0 <= block.y <= 0xFFFF):
            skipped.append({"type": f"bloque {block.type_id}", "reason": "posición fuera de pantalla"})
            return
        blocks[block.type_id] = block

    img_hand_slots = [BLOCK_HOURS_HAND, BLOCK_MINUTES_HAND, BLOCK_SECONDS_HAND]
    img_hand_idx = 0

    def add_hand(block_id: int, img: Image.Image, cx: int, cy: int, px: float, py: float, label: str) -> None:
        hand = ctx.scaled(img)
        pivot_x, pivot_y = int(round(px * ctx.scale)), int(round(py * ctx.scale))
        hand, pivot_x, pivot_y = _fit_hand(hand, pivot_x, pivot_y)
        width = max(2, 2 * max(pivot_x, hand.width - pivot_x))
        height = hand.height + (hand.height % 2)
        padded = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        padded.paste(hand, (width // 2 - pivot_x, 0), hand)
        add(
            _BlockInput(
                type_id=block_id,
                x=cx,
                y=cy,
                frames=[padded],
                black_is_transparent=True,
                arrow_full=padded.height,
                arrow_center=pivot_y,
                arrow_width=padded.width,
                use_alpha=True,
            )
        )
        mapped.append(label)

    for wd in widgets:
        p, kind = wd.props, wd.kind
        if _is_aod(p):
            continue

        if kind in ("IMG", "IMG_ANIM"):
            img = ctx.image(p.get("src")) if kind == "IMG" else _anim_first_frame(ctx, p)
            x, y = ctx.pos(p.get("x", 0)), ctx.pos(p.get("y", 0))
            if img is None or x is None or y is None:
                skipped.append({"type": kind, "reason": "imagen o posición no resoluble"})
                continue
            if kind == "IMG" and (p.get("center_x") is not None or p.get("angle") is not None):
                cx, cy = ctx.pos(p.get("center_x")), ctx.pos(p.get("center_y"))
                px, py = _num(p.get("pos_x")), _num(p.get("pos_y"))
                if (
                    cx is not None
                    and cy is not None
                    and px is not None
                    and py is not None
                    and img_hand_idx < len(img_hand_slots)
                ):
                    slot_id = img_hand_slots[img_hand_idx]
                    img_hand_idx += 1
                    add_hand(slot_id, img, cx, cy, (cx / ctx.scale) - px, (cy / ctx.scale) - py, f"IMG {p.get('src')} -> manecilla {slot_id}")
                else:
                    skipped.append({"type": kind, "reason": "rotación dinámica"})
                continue
            _paste(background, ctx.scaled(img), x, y)
            mapped.append(f"{kind} {p.get('src') or p.get('anim_prefix')} -> fondo")

        elif kind == "IMG_TIME":
            split_specs = (
                ("hour", BLOCK_HOURS_TENS_DIGITS, BLOCK_HOURS_ONES_DIGITS),
                ("minute", BLOCK_MINUTES_TENS_DIGITS, BLOCK_MINUTES_ONES_DIGITS),
            )
            for prefix, tens_id, ones_id in split_specs:
                arr = p.get(f"{prefix}_array")
                x, y = ctx.pos(p.get(f"{prefix}_startX")), ctx.pos(p.get(f"{prefix}_startY"))
                if not isinstance(arr, list) or x is None or y is None:
                    continue
                res = _digit_pool(ctx, arr, space=float(_num(p.get(f"{prefix}_space")) or 0), use_alpha=False)
                if res is None:
                    skipped.append({"type": "IMG_TIME", "reason": f"{prefix}: faltan imágenes"})
                    continue
                pool, dx, dy, step = res
                x_adj = x + dx
                y_adj = max(0, min(y + dy, DM58_SIZE - pool[3].height))
                x_tens = max(0, min(x_adj, DM58_SIZE - pool[3].width))
                x_ones = max(0, min(x_adj + step, DM58_SIZE - pool[3].width))
                add(_BlockInput(type_id=tens_id, x=x_tens, y=y_adj, frames=pool, black_is_transparent=True, use_alpha=False))
                add(_BlockInput(type_id=ones_id, x=x_ones, y=y_adj, frames=pool, black_is_transparent=True, use_alpha=False))
                mapped.append(f"IMG_TIME {prefix} -> bloques {tens_id}/{ones_id}")

            sec_arr = p.get("second_array")
            sx, sy = ctx.pos(p.get("second_startX")), ctx.pos(p.get("second_startY"))
            if isinstance(sec_arr, list) and sx is not None and sy is not None:
                sec_res = _digit_pool(ctx, sec_arr, float(_num(p.get("second_space")) or 0), use_alpha=True)
                if sec_res is None:
                    skipped.append({"type": "IMG_TIME", "reason": "second: faltan imágenes"})
                else:
                    sec_pool, dx, dy, _ = sec_res
                    sx_adj = max(0, min(sx + dx, DM58_SIZE - sec_pool[3].width * 2))
                    sy_adj = max(0, min(sy + dy, DM58_SIZE - sec_pool[3].height))
                    add(_BlockInput(type_id=BLOCK_SECONDS_DIGITS, x=sx_adj, y=sy_adj, frames=sec_pool, black_is_transparent=True, use_alpha=True))
                    mapped.append(f"IMG_TIME second -> bloque {BLOCK_SECONDS_DIGITS}")

        elif kind == "TIME_POINTER":
            for prefix, block_id in (("hour", BLOCK_HOURS_HAND), ("minute", BLOCK_MINUTES_HAND), ("second", BLOCK_SECONDS_HAND)):
                img = ctx.image(p.get(f"{prefix}_path"))
                cx, cy = ctx.pos(p.get(f"{prefix}_centerX")), ctx.pos(p.get(f"{prefix}_centerY"))
                px, py = _num(p.get(f"{prefix}_posX")), _num(p.get(f"{prefix}_posY"))
                if img is None or cx is None or cy is None or px is None or py is None:
                    continue
                add_hand(block_id, img, cx, cy, px, py, f"TIME_POINTER {prefix} -> manecilla {block_id}")

        elif kind == "IMG_WEEK":
            names = p.get("week_en") or p.get("week_sc")
            x, y = ctx.pos(p.get("x")), ctx.pos(p.get("y"))
            frames = [ctx.image(n) for n in names] if isinstance(names, list) else []
            if len(frames) < 7 or any(f is None for f in frames) or x is None or y is None:
                skipped.append({"type": kind, "reason": "días de la semana incompletos"})
                continue
            # Zepp week_en is Monday..Sunday; DM58 DaysOfWeek (15) expects 14 frames (2x Sunday..Saturday).
            ordered = [frames[6], *frames[:6]]
            scaled = [ctx.scaled(f) for f in ordered if f is not None]
            cropped, wx, wy = _crop_sequence_to_bbox(scaled, x, y)
            uniform = _uniform_rgba_sequence(cropped)
            uni_size = uniform[0].size
            rgb_7 = [_to_rgb_on_black(f, target_size=uni_size) for f in uniform]
            add(
                _BlockInput(
                    type_id=BLOCK_DAYS_OF_WEEK,
                    x=max(0, min(wx, DM58_SIZE - uni_size[0])),
                    y=max(0, min(wy, DM58_SIZE - uni_size[1])),
                    frames=rgb_7 + rgb_7,
                    black_is_transparent=True,
                    use_alpha=False,
                )
            )
            mapped.append("IMG_WEEK -> DaysOfWeek")

        elif kind == "IMG_DATE":
            arr = p.get("day_en_array") or p.get("day_sc_array")
            x, y = ctx.pos(p.get("day_startX")), ctx.pos(p.get("day_startY"))
            day_pool_ref: tuple[list[Image.Image], int, int, int] | None = None
            if isinstance(arr, list) and x is not None and y is not None:
                day_pool_ref = _digit_pool(ctx, arr, float(_num(p.get("day_space")) or 0))
                if day_pool_ref:
                    pool, dx, dy, _ = day_pool_ref
                    x_adj = max(0, min(x + dx, DM58_SIZE - pool[3].width * 2))
                    y_adj = max(0, min(y + dy, DM58_SIZE - pool[3].height))
                    add(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=x_adj, y=y_adj, frames=pool, black_is_transparent=True, use_alpha=False))
                    mapped.append("IMG_DATE día -> DayDigits")
            m_arr = p.get("month_en_array") or p.get("month_sc_array")
            mx, my = ctx.pos(p.get("month_startX")), ctx.pos(p.get("month_startY"))
            if isinstance(m_arr, list) and mx is not None and my is not None:
                if not p.get("month_is_character") and len(m_arr) >= 10:
                    m_res = _digit_pool(ctx, m_arr, float(_num(p.get("month_space")) or 0))
                    if m_res:
                        mpool, mdx, mdy, _ = m_res
                        mx_adj = max(0, min(mx + mdx, DM58_SIZE - mpool[3].width * 2))
                        my_adj = max(0, min(my + mdy, DM58_SIZE - mpool[3].height))
                        add(_BlockInput(type_id=BLOCK_MONTH_IMAGES, x=mx_adj, y=my_adj, frames=mpool, black_is_transparent=True, use_alpha=False))
                        mapped.append("IMG_DATE mes -> MonthImages (11)")
                elif day_pool_ref is not None and (mx > 0 or my > 0):
                    mpool, _, _, _ = day_pool_ref
                    mx_adj = max(0, min(mx, DM58_SIZE - mpool[3].width * 2))
                    my_adj = max(0, min(my, DM58_SIZE - mpool[3].height))
                    add(_BlockInput(type_id=BLOCK_MONTH_IMAGES, x=mx_adj, y=my_adj, frames=mpool, black_is_transparent=True, use_alpha=False))
                    mapped.append("IMG_DATE mes (numérico) -> MonthImages (11)")
                else:
                    skipped.append({"type": kind, "reason": "mes en texto sin dígitos compatibles"})

        elif kind == "TEXT_IMG":
            dtype = _enum_tail(p.get("type"))
            target = _DATA_TYPE_TO_DIGITS.get(dtype)
            arr = p.get("font_array")
            x, y = ctx.pos(p.get("x")), ctx.pos(p.get("y"))
            if target is None or not isinstance(arr, list) or x is None or y is None:
                skipped.append({"type": kind, "reason": f"dato '{dtype or 'texto fijo'}' no soportado"})
                continue
            txt_res = _digit_pool(ctx, arr, float(_num(p.get("h_space")) or 0))
            if txt_res is None:
                skipped.append({"type": kind, "reason": "faltan imágenes de dígitos"})
                continue
            pool, dx, dy, _ = txt_res
            block_id, expected = target
            x_adj = _align_x(ctx, p, x + dx, pool[3].width, expected)
            x_adj = max(0, min(x_adj, max(0, DM58_SIZE - pool[3].width * expected)))
            y_adj = max(0, min(y + dy, DM58_SIZE - pool[3].height))
            add(_BlockInput(type_id=block_id, x=x_adj, y=y_adj, frames=pool, black_is_transparent=True, use_alpha=False))
            mapped.append(f"TEXT_IMG {dtype} -> bloque {block_id}")

        elif kind == "IMG_LEVEL":
            dtype = _enum_tail(p.get("type"))
            arr = p.get("image_array")
            x, y = ctx.pos(p.get("x")), ctx.pos(p.get("y"))
            if not isinstance(arr, list) or x is None or y is None:
                skipped.append({"type": kind, "reason": f"nivel '{dtype}' no resoluble"})
                continue

            if dtype == "WEATHER_CURRENT":
                raw_frames = [ctx.image(n) for n in arr]
                valid_w = [f for f in raw_frames if f is not None and f.getchannel("A").getbbox() is not None]
                if not valid_w:
                    skipped.append({"type": kind, "reason": "iconos de clima vacíos"})
                    continue
                scaled_w = [ctx.scaled(f) for f in raw_frames if f is not None]
                cropped_w, wx, wy = _crop_sequence_to_bbox(scaled_w, x, y)
                uniform_w = _uniform_rgba_sequence(cropped_w)
                uw, uh = uniform_w[0].size
                if uw > MAX_WEATHER_DIM or uh > MAX_WEATHER_DIM:
                    k = MAX_WEATHER_DIM / max(uw, uh)
                    nw = max(2, int(round(uw * k)))
                    nh = max(2, int(round(uh * k)))
                    nw += nw % 2
                    nh += nh % 2
                    uniform_w = [f.resize((nw, nh), Image.Resampling.LANCZOS) for f in uniform_w]
                    uw, uh = nw, nh
                fallback = next((f for f in uniform_w if f.getchannel("A").getbbox() is not None), uniform_w[0])
                mapped_34 = []
                for z_idx in _DM58_34_TO_ZEPP_29:
                    src_f = uniform_w[z_idx] if z_idx < len(uniform_w) else fallback
                    if src_f.getchannel("A").getbbox() is None:
                        src_f = fallback
                    mapped_34.append(_to_rgb_on_black(src_f, target_size=(uw, uh)))
                add(
                    _BlockInput(
                        type_id=BLOCK_WEATHER_IMAGES,
                        x=max(0, min(wx, DM58_SIZE - uw)),
                        y=max(0, min(wy, DM58_SIZE - uh)),
                        frames=mapped_34,
                        black_is_transparent=True,
                        use_alpha=False,
                    )
                )
                mapped.append("IMG_LEVEL WEATHER_CURRENT -> WeatherImages (20)")
                continue

            if dtype == "MOON":
                # DM58 has no lunar-phase block: bake a full-moon frame in Z-order so dial masks don't leave a black hole.
                mid_idx = len(arr) // 2
                moon_img = ctx.image(arr[mid_idx]) if arr else None
                if moon_img is not None:
                    _paste(background, ctx.scaled(moon_img), x, y)
                skipped.append({"type": kind, "reason": "fase lunar fijada en fondo (DM58 no soporta fase lunar dinámica)"})
                continue

            block_id = _DATA_TYPE_TO_LEVEL.get(dtype)
            if block_id is None:
                skipped.append({"type": kind, "reason": f"nivel '{dtype}' no soportado"})
                continue
            frames = [ctx.image(n) for n in arr]
            if any(f is None for f in frames):
                skipped.append({"type": kind, "reason": "faltan imágenes"})
                continue
            if len(frames) > MAX_LEVEL_FRAMES:
                step = (len(frames) - 1) / (MAX_LEVEL_FRAMES - 1)
                frames = [frames[int(round(i * step))] for i in range(MAX_LEVEL_FRAMES)]
            non_empty_frames = [f for f in frames if f is not None and f.getchannel("A").getbbox() is not None]
            if not non_empty_frames:
                skipped.append({"type": kind, "reason": "imágenes vacías"})
                continue
            scaled = [ctx.scaled(f) for f in non_empty_frames]
            cropped, lx, ly = _crop_sequence_to_bbox(scaled, x, y)
            uniform = _uniform_rgba_sequence(cropped)
            uni_size = uniform[0].size
            if uni_size[0] > MAX_LEVEL_DIM or uni_size[1] > MAX_LEVEL_DIM:
                _paste(background, uniform[-1], max(0, min(lx, DM58_SIZE - uni_size[0])), max(0, min(ly, DM58_SIZE - uni_size[1])))
                skipped.append({"type": kind, "reason": f"anillo '{dtype}' ({uni_size[0]}×{uni_size[1]}) demasiado pesado en RAM; fijado en fondo"})
                continue
            add(
                _BlockInput(
                    type_id=block_id,
                    x=max(0, min(lx, DM58_SIZE - uni_size[0])),
                    y=max(0, min(ly, DM58_SIZE - uni_size[1])),
                    frames=[_to_rgb_on_black(f, target_size=uni_size) for f in uniform],
                    black_is_transparent=True,
                    use_alpha=False,
                )
            )
            mapped.append(f"IMG_LEVEL {dtype} -> bloque {block_id}")

        elif kind in ("IMG_POINTER", "DATE_POINTER"):
            # DM58 only supports 3 rotating hands (hour/min/sec): bake subdial pointers in a clean static angle.
            ptr_img = ctx.image(p.get("src"))
            cx, cy = ctx.pos(p.get("center_x")), ctx.pos(p.get("center_y"))
            px = _num(p.get("posX") if "posX" in p else p.get("x"))
            py = _num(p.get("posY") if "posY" in p else p.get("y"))
            start_a = float(_num(p.get("start_angle")) or 0.0)
            end_a = float(_num(p.get("end_angle")) or 360.0)
            dtype = _enum_tail(p.get("type"))
            frac_map = {"BATTERY": 0.25, "MONTH": 0.92, "WEEK": 0.14, "DAY": 0.45}
            frac = frac_map.get(dtype, 0.5)
            if ptr_img is not None and cx is not None and cy is not None and px is not None and py is not None:
                _paste_rotated_pointer(
                    background,
                    ctx.scaled(ptr_img),
                    cx,
                    cy,
                    px * ctx.scale,
                    py * ctx.scale,
                    start_a + frac * (end_a - start_a),
                )
            skipped.append({"type": kind, "reason": f"aguja secundaria '{dtype}' fijada en fondo (DM58 solo admite 3 manecillas)"})

        elif kind in ("WIDGET_DELEGATE", "IMG_CLICK", "BUTTON", "IMG_STATUS", "TEXT", "TEXT_FONT", "FILL_RECT"):
            if kind in ("TEXT", "TEXT_FONT"):
                skipped.append({"type": kind, "reason": "texto con fuente TTF (el reloj no lo soporta)"})
        else:
            skipped.append({"type": kind, "reason": "widget no soportado"})

    bg_rgb = Image.new("RGB", background.size, (0, 0, 0))
    bg_rgb.paste(background, (0, 0), background)
    if bg_bits is not None:
        bg_rgb = ImageOps.posterize(bg_rgb, bg_bits)
    blocks[BLOCK_BACKGROUND] = _BlockInput(
        type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[bg_rgb], black_is_transparent=False, use_alpha=False
    )
    return list(blocks.values())


def clean_name(source_name: str) -> str:
    stem = Path(source_name).name
    if stem.lower().endswith(".zip"):
        stem = stem[:-4]
    stem = HASH_SUFFIX.sub("", stem)
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", stem).strip(" ._") or "watchface"
    return stem[:60]


def convert_source(source: Path, out_dir: Path) -> dict[str, Any]:
    """Convert one Zepp package into ``out_dir/<clean name>.bin`` and return a report."""
    pkg = _Package(source)
    try:
        index_js = pkg.find_index_js()
        if index_js is None:
            reason = "formato compilado (index.bin), no convertible" if pkg.has_compiled_only() else "no contiene watchface/index.js"
            raise ZeppImportError(reason)
        widgets = parse_widgets(pkg.read(index_js).decode("utf-8", "ignore"))
        if not widgets:
            raise ZeppImportError("no se encontraron widgets en index.js")
        src_size = _detect_source_size(widgets)
        ctx = _Ctx(pkg=pkg, assets=pkg.asset_root(index_js), scale=DM58_SIZE / src_size)
        report: dict[str, Any] = {"mapped": [], "skipped": []}

        name = clean_name(source.name)
        spec = WatchfaceSpec(name=name, template="zepp_import")
        best: tuple[bytes, bytes] | None = None
        posterize_used: int | None = None
        for bits in (None, 4, 3):
            report["mapped"], report["skipped"] = [], []
            blocks = _build_blocks(ctx, widgets, report, bits)
            try:
                bin_bytes, png = compile_blocks(spec, blocks)
            except ValueError:
                if bits == 3:
                    raise ZeppImportError(f"la esfera supera el límite de {DM58_MAX_SIZE_BYTES} B incluso reduciendo colores")
                continue
            best, posterize_used = (bin_bytes, png), bits
            if len(bin_bytes) <= SOFT_LIMIT_BYTES:
                break
        if best is None:
            raise ZeppImportError("no se pudo compilar la esfera")
        bin_bytes, png = best
        if posterize_used is not None:
            ctx.warnings.append(f"Fondo reducido a {posterize_used} bits por canal para bajar el peso")
        if len(bin_bytes) > SOFT_LIMIT_BYTES:
            ctx.warnings.append("Esfera pesada: podría reiniciar el reloj. Prueba otra o simplifica el fondo")

        out_dir.mkdir(parents=True, exist_ok=True)
        out_name = f"{name}.bin"
        (out_dir / out_name).write_bytes(bin_bytes)
        info = inspect_watchface_bin(bin_bytes)
        return {
            "ok": True,
            "source": source.name,
            "filename": out_name,
            "size": len(bin_bytes),
            "dial_id_hex": info["dial_id_hex"],
            "source_screen": src_size,
            "scale": round(ctx.scale, 4),
            "mapped": report["mapped"],
            "skipped": report["skipped"],
            "warnings": ctx.warnings,
            "preview_png_b64": base64.b64encode(png).decode("ascii"),
        }
    finally:
        pkg.close()


# ---------------------------------------------------------------------------
# Listing / deleting
# ---------------------------------------------------------------------------


def list_sources(download_dir: Path, out_dir: Path) -> list[dict[str, Any]]:
    download_dir.mkdir(parents=True, exist_ok=True)
    entries = sorted(download_dir.iterdir(), key=lambda p: p.name.lower())
    zip_stems = {p.stem for p in entries if p.is_file() and p.suffix.lower() == ".zip"}
    items: list[dict[str, Any]] = []
    for path in entries:
        if path.name.startswith("."):
            continue
        if path.is_dir() and path.name in zip_stems:
            continue  # extracted copy of a zip listed below
        if path.is_file() and path.suffix.lower() != ".zip":
            continue
        item: dict[str, Any] = {"name": path.name, "kind": "carpeta" if path.is_dir() else "zip"}
        try:
            item["size"] = path.stat().st_size if path.is_file() else sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
            pkg = _Package(path)
            try:
                item["supported"] = pkg.find_index_js() is not None
                if not item["supported"]:
                    item["reason"] = "formato compilado (index.bin)" if pkg.has_compiled_only() else "sin index.js"
            finally:
                pkg.close()
        except (zipfile.BadZipFile, OSError):
            item["supported"] = False
            item["reason"] = "archivo ilegible"
        out_name = f"{clean_name(path.name)}.bin"
        bin_path = out_dir / out_name
        item["converted"] = bin_path.is_file()
        item["outdated"] = False
        if item["converted"]:
            bin_mtime = bin_path.stat().st_mtime
            src_mtime = path.stat().st_mtime if path.is_file() else max((f.stat().st_mtime for f in path.rglob("*") if f.is_file()), default=0.0)
            conv_mtime = Path(__file__).stat().st_mtime
            item["outdated"] = bin_mtime < max(src_mtime, conv_mtime)
            item["filename"] = out_name
            item["bin_size"] = bin_path.stat().st_size
            header = bin_path.read_bytes()[:4]
            if len(header) == 4:
                item["dial_id_hex"] = f"{int.from_bytes(header, 'little'):08x}"
        items.append(item)
    return items


def delete_source(download_dir: Path, out_dir: Path, name: str) -> dict[str, Any]:
    base = download_dir.resolve()
    target = (base / name).resolve()
    if Path(name).name != name or target.parent != base or not target.exists():
        raise ZeppImportError("origen no encontrado")
    removed_bin = False
    bin_path = out_dir / f"{clean_name(name)}.bin"
    if bin_path.is_file():
        bin_path.unlink()
        removed_bin = True
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    # also drop an extracted twin folder of a zip
    twin = base / target.stem
    if target.suffix.lower() == ".zip" and twin.is_dir():
        shutil.rmtree(twin)
    return {"ok": True, "removed": name, "removed_bin": removed_bin}
