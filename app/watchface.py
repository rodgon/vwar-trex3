"""GloryFitPro v3/v4 `.bin` watchface engine and inspector for DM58 (466x466 AMOLED)."""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import struct
import sys
from typing import Any
import zlib

import lz4.block
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"


@lru_cache(maxsize=24)
def _load_asset_image(rel_path: str, mode: str = "RGB") -> Image.Image:
    return Image.open(_ASSETS_DIR / rel_path).convert(mode)


def _load_horological_font(size: int, black: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/lato/Lato-Black.ttf" if black else "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return _load_font(size, bold=True)

FILE_HEADER_FORMAT = "<4sIIHHBBBBBBBB"
BLOCK_DESC_FORMAT = "<HHIHHHHBBBBBBBB"
FRAME_META_FORMAT = "<IHHBBHIBBBB"

FILE_HEADER_SIZE = 24
HEADER_SIZE = FILE_HEADER_SIZE
BLOCK_DESC_SIZE = 24
DESCRIPTOR_SIZE = BLOCK_DESC_SIZE
FRAME_META_SIZE = 20
TABLE_TERMINATOR = b"\x00\x00"
FRAME_MAGIC = (0x02, 0x01, 0xCC, 0xCC)
FRAME_MAGIC_V4 = (0x02, 0x01, 0x00, 0x00)

DEFAULT_OPAQUE_ID = b"DM58"
WATCHFACE_VERSION = 4
CUSTOM_DIAL_ID_MIN = 0x01F00001
CUSTOM_DIAL_ID_SPAN = 0xFFFF  # 0x01F00001..0x01F0FFFF inclusive
DIGIT_GLYPH_CHARS = "-./0123456789:"
WEEKDAY_LABELS = ("DOM", "LUN", "MAR", "MIE", "JUE", "VIE", "SAB")
WEATHER_CODE_ARCHETYPES: tuple[str, ...] = (
    "sun",          # 0: clear
    "partly",       # 1: partly cloudy
    "cloud",        # 2: cloudy / overcast
    "light_rain",   # 3: light rain / drizzle
    "storm",        # 4: thunderstorm
    "storm",        # 5: thunderstorm with hail
    "storm",        # 6: hail
    "rain",         # 7: rain
    "rain",         # 8: heavy rain
    "storm",        # 9: rainstorm
    "light_rain",   # 10: showers
    "rain",         # 11: moderate rain
    "rain",         # 12: torrential rain
    "snow",         # 13: sleet / freezing rain
    "snow",         # 14: light snow
    "snow",         # 15: snow
    "snow",         # 16: heavy snow
    "snow",         # 17: blizzard
    "fog",          # 18: fog
    "snow",         # 19: sleet
    "fog",          # 20: haze / mist
    "fog",          # 21: sand / dust
    "cloud",        # 22: windy
    "cloud",        # 23: gale
    "sun",          # 24: hot
    "snow",         # 25: cold
    "moon",         # 26: clear night
    "partly_night", # 27: partly cloudy night
    "cloud",        # 28: cloudy night
    "light_rain",   # 29: light rain night
    "rain",         # 30: rain night
    "storm",        # 31: storm night
    "snow",         # 32: snow night
    "fog",          # 33: fog night
)
MAX_FILE_SIZE = 1024 * 1024
DM58_MAX_SIZE_BYTES = 679_936  # 0x000a6000 (664 KB hardware limit on DM58 AT328NNV002939)
DM58_MAX_DIGIT_FRAME_BYTES = 65_536  # 64 KB uncompressed LZ4 scratch-buffer ceiling for digit blocks (57/58)

BLOCK_HOURS_HAND = 1
BLOCK_MINUTES_HAND = 2
BLOCK_SECONDS_HAND = 3
BLOCK_HOURS_DIGITS = 4
BLOCK_MINUTES_DIGITS = 5
BLOCK_SECONDS_DIGITS = 6
BLOCK_TIME_DELIMITER = 7
BLOCK_BATTERY_IMAGES = 8
BLOCK_CONNECTION_IMAGES = 9
BLOCK_PREVIEW = 10
BLOCK_DAY_DIGITS = 13
BLOCK_DAYS_OF_WEEK = 15
BLOCK_AM_PM_TEXT = 16
BLOCK_BACKGROUND = 17
BLOCK_PULSE_IMAGES = 18
BLOCK_PULSE_DIGITS = 19
BLOCK_WEATHER_IMAGES = 20
BLOCK_TEMPERATURE_DIGITS = 21
BLOCK_STEPS_DIGITS = 25
BLOCK_CALORIES_DIGITS = 30
BLOCK_STEPS_IMAGES = 32
BLOCK_BATTERY_CHARGE_DIGITS = 33
BLOCK_KILOMETRES_DIGITS = 47
BLOCK_ANIMATION = 51
BLOCK_HOURS_TENS_DIGITS = 57
BLOCK_HOURS_ONES_DIGITS = 58
BLOCK_MINUTES_TENS_DIGITS = 59
BLOCK_MINUTES_ONES_DIGITS = 60
BLOCK_SECONDS_ONES_DIGITS = 62

HAND_BLOCK_IDS = frozenset({BLOCK_HOURS_HAND, BLOCK_MINUTES_HAND, BLOCK_SECONDS_HAND})

BLOCK_NAME_BY_ID: dict[int, str] = {
    BLOCK_HOURS_HAND: "HoursHand",
    BLOCK_MINUTES_HAND: "MinutesHand",
    BLOCK_SECONDS_HAND: "SecondsHand",
    BLOCK_HOURS_DIGITS: "HoursDigits",
    BLOCK_MINUTES_DIGITS: "MinutesDigits",
    BLOCK_SECONDS_DIGITS: "SecondsDigits",
    BLOCK_TIME_DELIMITER: "TimeDelimiter",
    BLOCK_BATTERY_IMAGES: "BatteryImages",
    BLOCK_CONNECTION_IMAGES: "ConnectionImages",
    BLOCK_PREVIEW: "Preview",
    11: "MonthImages",
    12: "MonthDigits",
    BLOCK_DAY_DIGITS: "DayDigits",
    14: "DateDelimiter",
    BLOCK_DAYS_OF_WEEK: "DaysOfWeek",
    BLOCK_AM_PM_TEXT: "AmPmText",
    BLOCK_BACKGROUND: "Background",
    BLOCK_PULSE_IMAGES: "PulseImages",
    BLOCK_PULSE_DIGITS: "PulseDigits",
    BLOCK_WEATHER_IMAGES: "WeatherImages",
    BLOCK_TEMPERATURE_DIGITS: "TemperatureDigits",
    22: "TemperatureUnit",
    23: "DistanceImages",
    24: "DistanceDigits",
    BLOCK_STEPS_DIGITS: "StepsDigits",
    26: "StepsGoalProgress",
    27: "CaloriesImages",
    28: "StepsUnit",
    29: "CaloriesUnit",
    BLOCK_CALORIES_DIGITS: "CaloriesDigits",
    31: "SleepDigits",
    BLOCK_STEPS_IMAGES: "StepsImages",
    BLOCK_BATTERY_CHARGE_DIGITS: "BatteryChargeDigits",
    34: "BatteryPercentSymbol",
    BLOCK_KILOMETRES_DIGITS: "KilometresDigits",
    BLOCK_ANIMATION: "Animation",
    BLOCK_HOURS_TENS_DIGITS: "HoursTensDigits",
    BLOCK_HOURS_ONES_DIGITS: "HoursOnesDigits",
    BLOCK_MINUTES_TENS_DIGITS: "MinutesTensDigits",
    BLOCK_MINUTES_ONES_DIGITS: "MinutesOnesDigits",
    61: "SecondsTensDigits",
    62: "SecondsOnesDigits",
}

TEMPLATE_IDS = (
    "day_night_horizon",
    "swiss_chrono_day_night",
    "vintage_moonphase",
    "dev_terminal",
    "solar_cycle",
    "tactical_chrono",
    "cyber_telemetry",
    "minimal_classic",
)

_TEMPLATE_META: tuple[dict[str, Any], ...] = (
    {
        "id": "day_night_horizon",
        "name": "Horizonte Día/Noche Ultra",
        "description": (
            "Chasis táctico 3D de titanio cepillado y carbono forjado con panorámica alpina "
            "fotorrealista Día↔Noche, dígitos cromados en relieve, segundero perimetral y telemetría."
        ),
        "features": ["day_night", "orbital_seconds", "telemetry", "weather"],
        "default_bg": "#080e1c",
        "default_accent": "#f97316",
        "default_secondary": "#38bdf8",
        "has_animation": True,
        "has_hands": True,
        "has_day_night": True,
        "recommended": True,
    },
    {
        "id": "swiss_chrono_day_night",
        "name": "Cronógrafo Suizo Día/Noche",
        "description": (
            "Alta relojería suiza con esfera antracita sunburst, índices aplicados con lumen, "
            "complicación esmaltada Sol/Luna en oro 24K, agujas Dauphine facetadas y fecha empotrada."
        ),
        "features": ["analog_hands", "day_night", "telemetry", "weather"],
        "default_bg": "#0b0f17",
        "default_accent": "#e5b84b",
        "default_secondary": "#cbd5e1",
        "has_animation": False,
        "has_hands": True,
        "has_day_night": True,
        "recommended": True,
    },
    {
        "id": "vintage_moonphase",
        "name": "VWAR Vintage Lunar",
        "description": (
            "Esfera blanco perla con ondas guilloché 3D, bisel GMT bicolor, subesferas azul marino, "
            "manecillas náuticas luminosas y ventana celestial 4 fases (Amanecer → Día → Atardecer → Noche)."
        ),
        "features": ["day_night", "analog_hands", "telemetry", "weather"],
        "default_bg": "#f4f7fb",
        "default_accent": "#1d4ed8",
        "default_secondary": "#13294b",
        "has_animation": False,
        "has_hands": True,
        "has_day_night": True,
        "recommended": True,
    },
    {
        "id": "dev_terminal",
        "name": "Pizarra Matemática HD",
        "description": (
            "Pizarra verde oscuro de aula en 2x HD con fórmulas matemáticas intactas, escuadra, repisa de madera, "
            "números originales de tiza 2_mark_18 y Globo Terráqueo Solar en ventana arqueada de 4 fases "
            "(Amanecer → Día → Atardecer → Noche)."
        ),
        "features": ["day_night", "telemetry", "weather", "date", "math_chalkboard", "solar_globe"],
        "default_bg": "#0b1a15",
        "default_accent": "#fce084",
        "default_secondary": "#8ed4f6",
        "has_animation": False,
        "has_hands": False,
        "has_day_night": True,
        "recommended": True,
    },
    {
        "id": "solar_cycle",
        "name": "Ciclo Solar 24h",
        "description": (
            "Rueda celeste rotatoria por hardware (Amanecer → Sol → Atardecer → Noche) "
            "con giro continuo en DM58, reloj digital de alto contraste y telemetría completa."
        ),
        "features": ["day_night", "orbital_seconds", "telemetry", "weather"],
        "default_bg": "#060b16",
        "default_accent": "#f59e0b",
        "default_secondary": "#38bdf8",
        "has_animation": True,
        "has_hands": True,
        "has_day_night": True,
        "recommended": True,
    },
    {
        "id": "tactical_chrono",
        "name": "Tactical Chrono",
        "description": (
            "Rugged hybrid analog-digital outdoor chronograph with luminous ARGB6666 hands, "
            "rotating radar core, and compass bezel."
        ),
        "features": ["analog_hands", "animation", "day_night", "compass", "telemetry"],
        "default_bg": "#0b1118",
        "default_accent": "#f59e0b",
        "default_secondary": "#22d3ee",
        "has_animation": True,
        "has_hands": True,
        "has_day_night": True,
        "recommended": False,
    },
    {
        "id": "cyber_telemetry",
        "name": "Cyber Telemetry HUD",
        "description": (
            "High-contrast avionics HUD with scrolling ECG pulse wave, Day/Night ops banner, "
            "distance in km, and orbital scanner."
        ),
        "features": ["ecg_animation", "day_night", "orbital_seconds", "kilometres", "telemetry"],
        "default_bg": "#050914",
        "default_accent": "#22d3ee",
        "default_secondary": "#a855f7",
        "has_animation": True,
        "has_hands": True,
        "has_day_night": True,
        "recommended": False,
    },
    {
        "id": "minimal_classic",
        "name": "Minimal Classic",
        "description": "Clean 5-block digital AMOLED dial with custom background photo support.",
        "features": ["digital_time", "custom_photo"],
        "default_bg": "#0b1120",
        "default_accent": "#f97316",
        "default_secondary": "#38bdf8",
        "has_animation": False,
        "has_hands": False,
        "has_day_night": False,
        "recommended": False,
    },
)

_FONT_BOLD_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
_FONT_REGULAR_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

# Precomputed pixel-packing lookup tables (pure Python, zero NumPy dependency).
_R5_LUT = tuple((v & 0xF8) << 8 for v in range(256))
_G6_LUT = tuple((v & 0xFC) << 3 for v in range(256))
_B5_LUT = tuple(v >> 3 for v in range(256))

_TO_6BIT = tuple((v * 63 + 127) // 255 for v in range(256))
_A6_B0_G = tuple((_TO_6BIT[v] & 0x03) << 6 for v in range(256))
_A6_B0_B = _TO_6BIT
_A6_B1_R = tuple((_TO_6BIT[v] & 0x0F) << 4 for v in range(256))
_A6_B1_G = tuple(_TO_6BIT[v] >> 2 for v in range(256))
_A6_B2_A = tuple(_TO_6BIT[v] << 2 for v in range(256))
_A6_B2_R = tuple(_TO_6BIT[v] >> 4 for v in range(256))

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]


@dataclass
class WatchfaceSpec:
    """Configuration for building a custom DM58 GloryFitPro v3/v4 watchface."""

    name: str = "T-Rex Custom"
    width: int = 466
    height: int = 466
    bg_color: str = "#0b1120"
    accent_color: str = "#f97316"
    text_color: str = "#f8fafc"
    label: str = "VWAR TREX 3"
    show_steps: bool = True
    bg_image_bytes: bytes | None = None
    template: str = "minimal_classic"
    version: int = WATCHFACE_VERSION
    dial_id: int | None = None
    secondary_accent: str = "#38bdf8"
    day_sky_color: str = "#1d4ed8"
    night_sky_color: str = "#090d1f"
    enable_animation: bool = True
    animation_speed_ms: int = 150
    enable_hands: bool = True
    enable_day_night: bool = True
    show_weather: bool = True
    show_heart_rate: bool = True
    show_battery: bool = True
    show_calories: bool = True
    show_date: bool = True
    show_bluetooth: bool = True


@dataclass
class _BlockInput:
    type_id: int
    x: int
    y: int
    frames: list[Image.Image]
    black_is_transparent: bool
    animation_speed: int = 0
    arrow_full: int = 0
    arrow_center: int = 0
    arrow_width: int = 0
    use_alpha: bool | None = None


@dataclass
class _PreEncodedFrame:
    width: int
    height: int
    flag: int
    method: int
    compressed: bytes


def list_templates() -> list[dict[str, Any]]:
    """Return metadata describing all available DM58 watchface templates."""
    return [dict(item) for item in _TEMPLATE_META]


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REGULAR_CANDIDATES
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _parse_hex_color(value: str) -> RGB:
    cleaned = value.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {value!r}")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _blend_rgb(c1: RGB, c2: RGB, t: float) -> RGB:
    clamped = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * clamped),
        int(c1[1] + (c2[1] - c1[1]) * clamped),
        int(c1[2] + (c2[2] - c1[2]) * clamped),
    )


def _ensure_even_width(img: Image.Image, keep_alpha: bool = False) -> Image.Image:
    mode = "RGBA" if keep_alpha else "RGB"
    converted = img if img.mode == mode else img.convert(mode)
    if converted.width % 2 == 0:
        return converted
    fill: RGB | RGBA = (0, 0, 0, 0) if keep_alpha else (0, 0, 0)
    padded = Image.new(mode, (converted.width + 1, converted.height), fill)
    padded.paste(converted, (0, 0))
    return padded


def _frame_needs_alpha(img: Image.Image, use_alpha: bool | None) -> bool:
    if use_alpha is not None:
        return use_alpha
    if img.mode != "RGBA":
        return False
    min_alpha, _ = img.getchannel("A").getextrema()
    return int(min_alpha) < 255


def _image_to_rgb565_le(img: Image.Image) -> bytes:
    """Pack an image into little-endian RGB565 bytes (2 bytes/pixel)."""
    even_img = _ensure_even_width(img, keep_alpha=False)
    raw = even_img.tobytes()
    r_lut, g_lut, b_lut = _R5_LUT, _G6_LUT, _B5_LUT
    pixels = array(
        "H",
        (
            r_lut[r] | g_lut[g] | b_lut[b]
            for r, g, b in zip(raw[0::3], raw[1::3], raw[2::3])
        ),
    )
    if sys.byteorder != "little":
        pixels.byteswap()
    return pixels.tobytes()


def _image_to_argb6666_le(img: Image.Image) -> bytes:
    """Pack an RGBA image into little-endian ARGB6666 bytes (3 bytes/pixel)."""
    even_img = _ensure_even_width(img, keep_alpha=True)
    raw = even_img.tobytes()
    rs = raw[0::4]
    gs = raw[1::4]
    bs = raw[2::4]
    als = raw[3::4]

    out = bytearray(len(rs) * 3)
    out[0::3] = bytes(g0 | b0 for g0, b0 in zip(map(_A6_B0_G.__getitem__, gs), map(_A6_B0_B.__getitem__, bs)))
    out[1::3] = bytes(r1 | g1 for r1, g1 in zip(map(_A6_B1_R.__getitem__, rs), map(_A6_B1_G.__getitem__, gs)))
    out[2::3] = bytes(a2 | r2 for a2, r2 in zip(map(_A6_B2_A.__getitem__, als), map(_A6_B2_R.__getitem__, rs)))
    return bytes(out)


def _pre_encode_frame(img: Image.Image, use_alpha: bool | None) -> _PreEncodedFrame:
    if _frame_needs_alpha(img, use_alpha):
        even_img = _ensure_even_width(img, keep_alpha=True)
        raw = _image_to_argb6666_le(even_img)
        flag, method = 1, 3
    else:
        even_img = _ensure_even_width(img, keep_alpha=False)
        raw = _image_to_rgb565_le(even_img)
        flag, method = 0, 2
    compressed = lz4.block.compress(raw, store_size=False)
    return _PreEncodedFrame(
        width=even_img.width,
        height=even_img.height,
        flag=flag,
        method=method,
        compressed=compressed,
    )


def _pack_frame_with_addr(frame: _PreEncodedFrame, start_address: int, version: int) -> bytes:
    magic = FRAME_MAGIC_V4 if version == 4 else FRAME_MAGIC
    meta = struct.pack(
        FRAME_META_FORMAT,
        start_address,
        frame.width,
        frame.height,
        frame.flag,
        frame.method,
        0,
        len(frame.compressed),
        *magic,
    )
    return meta + frame.compressed


def _resolve_dial_id(spec: WatchfaceSpec) -> int:
    """Return explicit 32-bit dial_id or derive a safe deterministic custom ID."""
    if spec.dial_id is not None:
        return int(spec.dial_id) & 0xFFFFFFFF
    seed = f"{spec.name}|{spec.template}".encode("utf-8")
    return CUSTOM_DIAL_ID_MIN + ((zlib.crc32(seed) & 0xFFFFFFFF) % CUSTOM_DIAL_ID_SPAN)


def _compile_bin(
    width: int,
    height: int,
    blocks: list[_BlockInput],
    version: int = WATCHFACE_VERSION,
    dial_id: int | None = None,
) -> bytes:
    """Compile blocks into a verified DM58 v3/v4 binary with resource deduplication."""
    if version not in (3, 4):
        raise ValueError(f"Unsupported watchface binary version: {version} (expected 3 or 4)")

    ordered = sorted(blocks, key=lambda blk: blk.type_id)
    block_count = len(ordered)
    table_size = block_count * BLOCK_DESC_SIZE + len(TABLE_TERMINATOR)

    frame_stream = bytearray()
    descriptors = bytearray()
    current_addr = FILE_HEADER_SIZE + table_size
    dedup_addrs: dict[tuple[tuple[int, int, int, int, bytes], ...], int] = {}

    for block in ordered:
        if not block.frames:
            raise ValueError(f"Block {block.type_id} must contain at least one frame")

        encoded_seq = [_pre_encode_frame(frame, block.use_alpha) for frame in block.frames]
        first = encoded_seq[0]
        if any((f.width, f.height) != (first.width, first.height) for f in encoded_seq[1:]):
            raise ValueError(
                f"Block {block.type_id} frames must share dimensions ({first.width}x{first.height})"
            )
        dedup_key = tuple(
            (f.width, f.height, f.flag, f.method, f.compressed) for f in encoded_seq
        )
        existing_addr = dedup_addrs.get(dedup_key)

        if existing_addr is not None:
            block_start_addr = existing_addr
        else:
            block_start_addr = current_addr
            dedup_addrs[dedup_key] = block_start_addr
            for frame in encoded_seq:
                chunk = _pack_frame_with_addr(frame, current_addr, version)
                frame_stream.extend(chunk)
                current_addr += len(chunk)

        compiled_x = block.x if block.type_id in HAND_BLOCK_IDS else (block.x & ~1)
        descriptors.extend(
            struct.pack(
                BLOCK_DESC_FORMAT,
                block.type_id,
                first.width,
                block_start_addr,
                first.height,
                compiled_x,
                block.y,
                block.animation_speed,
                len(encoded_seq),
                0 if block.black_is_transparent else 1,
                0,
                0,
                0,
                block.arrow_full,
                block.arrow_center,
                block.arrow_width,
            )
        )

    payload = bytes(descriptors) + TABLE_TERMINATOR + bytes(frame_stream)
    crc32 = zlib.crc32(payload) & 0xFFFFFFFF
    resolved_id = (
        (dial_id & 0xFFFFFFFF)
        if dial_id is not None
        else (CUSTOM_DIAL_ID_MIN + (crc32 % CUSTOM_DIAL_ID_SPAN))
    )
    opaque_bytes = struct.pack("<I", resolved_id)
    header = struct.pack(
        FILE_HEADER_FORMAT,
        opaque_bytes,
        len(payload),
        crc32,
        width,
        height,
        0x00,
        0x01,
        0xFF,
        version,
        block_count,
        0xFF,
        0xFF,
        0xFF,
    )
    binary = header + payload
    if len(binary) > DM58_MAX_SIZE_BYTES:
        raise ValueError(
            f"Compiled watchface size {len(binary)} bytes exceeds DM58 hardware limit ({DM58_MAX_SIZE_BYTES} bytes)"
        )
    return binary


def _render_glyph(
    glyph: str,
    width: int,
    height: int,
    color: RGB,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    outline: RGB | None = None,
) -> Image.Image:
    width += width % 2
    canvas = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    cx, cy = width // 2, height // 2
    if outline is not None:
        for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            draw.text((cx + ox, cy + oy), glyph, fill=outline, font=font, anchor="mm")
    draw.text((cx, cy), glyph, fill=color, font=font, anchor="mm")
    return canvas


def _render_digit_pool(
    chars: str,
    width: int,
    height: int,
    color: RGB,
    bold: bool = True,
    font_scale: float = 0.86,
    outline: RGB | None = None,
) -> list[Image.Image]:
    width += width % 2
    font = _load_font(int(height * font_scale), bold=bold)
    return [_render_glyph(ch, width, height, color, font, outline=outline) for ch in chars]


def _render_days_of_week(
    width: int,
    height: int,
    color: RGB,
    bg_pill: RGB | None = None,
    use_alpha: bool = False,
) -> list[Image.Image]:
    """Render 14 weekday frames (2x 7-day locale cycle) matching DM58 firmware."""
    width += width % 2
    font = _load_font(int(height * 0.72), bold=True)
    week_frames: list[Image.Image] = []
    for label in WEEKDAY_LABELS:
        img = Image.new("RGBA" if use_alpha else "RGB", (width, height), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
        draw = ImageDraw.Draw(img)
        if bg_pill is not None:
            fill_pill: RGB | RGBA = (*bg_pill, 232) if use_alpha else bg_pill
            draw.rounded_rectangle((1, 1, width - 2, height - 2), radius=5, fill=fill_pill)
        fill_txt: RGB | RGBA = (*color, 255) if use_alpha else color
        draw.text((width // 2, height // 2), label, fill=fill_txt, font=font, anchor="mm")
        week_frames.append(img)
    return week_frames + week_frames


def _render_battery_icons(
    width: int,
    height: int,
    accent: RGB,
    text_rgb: RGB,
    use_alpha: bool = False,
) -> list[Image.Image]:
    width += width % 2
    frames: list[Image.Image] = []
    levels = (0.12, 0.35, 0.58, 0.80, 1.0)
    colors = ((239, 68, 68), (249, 115, 22), (250, 204, 21), (34, 197, 94), (52, 211, 153))
    for level, fill_col in zip(levels, colors):
        img = Image.new("RGBA" if use_alpha else "RGB", (width, height), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
        draw = ImageDraw.Draw(img)
        body_r = width - 5
        stroke_col: RGB | RGBA = (*text_rgb, 255) if use_alpha else text_rgb
        bar_rgb = fill_col if level < 0.99 else accent
        bar_col: RGB | RGBA = (*bar_rgb, 255) if use_alpha else bar_rgb
        draw.rounded_rectangle((1, 2, body_r, height - 3), radius=3, outline=stroke_col, width=1)
        draw.rectangle((body_r + 1, height // 3, width - 2, height - height // 3), fill=stroke_col)
        inner_w = max(2, int((body_r - 5) * level))
        draw.rectangle((3, 4, 3 + inner_w, height - 5), fill=bar_col)
        frames.append(img)
    return frames


def _render_connection_icons(size: int, accent: RGB, use_alpha: bool = False) -> list[Image.Image]:
    size += size % 2
    frames: list[Image.Image] = []
    for connected in (False, True):
        img = Image.new("RGBA" if use_alpha else "RGB", (size, size), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
        draw = ImageDraw.Draw(img)
        base_col = accent if connected else (71, 85, 105)
        col: RGB | RGBA = (*base_col, 255) if use_alpha else base_col
        cx, cy = size // 2, size // 2
        r = size // 2 - 4
        pts = [
            (cx - r // 2, cy - r // 2),
            (cx + r // 2, cy + r // 2),
            (cx, cy + r),
            (cx, cy - r),
            (cx + r // 2, cy - r // 2),
            (cx - r // 2, cy + r // 2),
        ]
        draw.line(pts, fill=col, width=2)
        if not connected:
            err_col: RGB | RGBA = (239, 68, 68, 255) if use_alpha else (239, 68, 68)
            draw.line((3, size - 4, size - 4, 3), fill=err_col, width=2)
        frames.append(img)
    return frames


def _render_pulse_icons(size: int, use_alpha: bool = False) -> list[Image.Image]:
    size += size % 2
    scale = 2 if use_alpha else 1
    s = size * scale
    frames: list[Image.Image] = []
    for beat_scale, col in ((0.82, (220, 38, 38)), (1.0, (251, 113, 133))):
        img = Image.new("RGBA" if use_alpha else "RGB", (s, s), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
        draw = ImageDraw.Draw(img)
        cx, cy = s // 2, s // 2
        r = max(3 * scale, int(s * 0.22 * beat_scale))
        fill_col: RGB | RGBA = (*col, 255) if use_alpha else col
        draw.ellipse((cx - r * 2 + scale, cy - r, cx + scale, cy + r), fill=fill_col)
        draw.ellipse((cx - scale, cy - r, cx + r * 2 - scale, cy + r), fill=fill_col)
        draw.polygon(
            [
                (cx - int(r * 1.9), cy + scale),
                (cx + int(r * 1.9), cy + scale),
                (cx, cy + int(r * 2.2)),
            ],
            fill=fill_col,
        )
        frames.append(img.resize((size, size), Image.Resampling.LANCZOS) if use_alpha else img)
    return frames


def _render_steps_icons(size: int, accent: RGB, secondary: RGB, use_alpha: bool = False) -> list[Image.Image]:
    size += size % 2
    frames: list[Image.Image] = []
    for idx in range(5):
        img = Image.new("RGBA" if use_alpha else "RGB", (size, size), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
        draw = ImageDraw.Draw(img)
        pad = 2
        ring_bg: RGB | RGBA = (45, 58, 78, 255) if use_alpha else (45, 58, 78)
        draw.arc((pad, pad, size - pad, size - pad), start=0, end=360, fill=ring_bg, width=3)
        sweep = max(45, int(360 * ((idx + 1) / 5.0)))
        base_col = secondary if idx < 4 else accent
        col: RGB | RGBA = (*base_col, 255) if use_alpha else base_col
        draw.arc((pad, pad, size - pad, size - pad), start=-90, end=-90 + sweep, fill=col, width=3)
        # Minimal footprint chevron inside the ring
        cx, cy = size // 2, size // 2
        draw.ellipse((cx - 4, cy - 4, cx + 1, cy + 2), fill=col)
        draw.ellipse((cx, cy - 1, cx + 5, cy + 5), fill=col)
        frames.append(img)
    return frames


def _render_weather_archetype(mode: str, width: int, height: int, use_alpha: bool = False) -> Image.Image:
    cx, cy = width // 2, height // 2
    img = Image.new("RGBA" if use_alpha else "RGB", (width, height), (0, 0, 0, 0) if use_alpha else (0, 0, 0))
    draw = ImageDraw.Draw(img)

    def cfill(col: RGB) -> RGB | RGBA:
        return (*col, 255) if use_alpha else col

    def _cloud(col: RGB, dy: int = 1) -> None:
        fc = cfill(col)
        draw.ellipse((cx - 10, cy - 3 + dy, cx, cy + 7 + dy), fill=fc)
        draw.ellipse((cx - 5, cy - 7 + dy, cx + 6, cy + 5 + dy), fill=fc)
        draw.ellipse((cx + 1, cy - 3 + dy, cx + 11, cy + 7 + dy), fill=fc)
        draw.rectangle((cx - 7, cy + 1 + dy, cx + 7, cy + 7 + dy), fill=fc)

    if mode in ("sun", "partly"):
        sx, sy = (cx, cy) if mode == "sun" else (cx - 4, cy - 4)
        draw.ellipse((sx - 6, sy - 6, sx + 6, sy + 6), fill=cfill((250, 204, 21)))
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            draw.line(
                (
                    int(sx + 8 * math.cos(rad)),
                    int(sy + 8 * math.sin(rad)),
                    int(sx + 11 * math.cos(rad)),
                    int(sy + 11 * math.sin(rad)),
                ),
                fill=cfill((253, 224, 71)),
                width=2,
            )
    elif mode in ("moon", "partly_night"):
        mx, my = (cx, cy) if mode == "moon" else (cx - 4, cy - 4)
        if use_alpha:
            moon_cut = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            md = ImageDraw.Draw(moon_cut)
            md.ellipse((mx - 7, my - 7, mx + 7, my + 7), fill=(226, 232, 240, 255))
            md.ellipse((mx - 3, my - 8, mx + 9, my + 4), fill=(0, 0, 0, 0))
            img.alpha_composite(moon_cut)
        else:
            draw.ellipse((mx - 7, my - 7, mx + 7, my + 7), fill=(226, 232, 240))
            draw.ellipse((mx - 3, my - 8, mx + 9, my + 4), fill=(0, 0, 0))

    if mode not in ("sun", "moon", "fog"):
        cloud_col = (148, 163, 184) if mode == "storm" else (203, 213, 225)
        _cloud(cloud_col, dy=1)

    if mode == "light_rain":
        for dx in (-4, 3):
            draw.line((cx + dx, cy + 8, cx + dx - 2, cy + 12), fill=cfill((56, 189, 248)), width=2)
    elif mode == "rain":
        for dx in (-6, 0, 6):
            draw.line((cx + dx, cy + 8, cx + dx - 2, cy + 13), fill=cfill((56, 189, 248)), width=2)
    elif mode == "snow":
        for dx in (-6, 0, 6):
            draw.ellipse((cx + dx - 1, cy + 9, cx + dx + 1, cy + 11), fill=cfill((224, 242, 254)))
    elif mode == "storm":
        draw.polygon(
            [(cx, cy + 6), (cx - 3, cy + 11), (cx + 1, cy + 11), (cx - 1, cy + 14), (cx + 4, cy + 9), (cx + 1, cy + 9)],
            fill=cfill((250, 204, 21)),
        )
    elif mode == "fog":
        for row_y, col in ((cy - 5, (148, 163, 184)), (cy, (203, 213, 225)), (cy + 5, (148, 163, 184))):
            draw.line((cx - 10, row_y, cx + 10, row_y), fill=cfill(col), width=2)
    return img


def _render_weather_icons(width: int = 32, height: int = 32, use_alpha: bool = False) -> list[Image.Image]:
    """Render 34 compact weather icon frames mapped to DM58 weather codes 0..33."""
    width += width % 2
    cache: dict[str, Image.Image] = {}
    frames: list[Image.Image] = []
    for mode in WEATHER_CODE_ARCHETYPES:
        icon = cache.get(mode)
        if icon is None:
            icon = _render_weather_archetype(mode, width, height, use_alpha=use_alpha)
            cache[mode] = icon
        frames.append(icon)
    return frames


def _render_sky_dome(
    width: int,
    height: int,
    phase: str,
    day_sky: RGB,
    night_sky: RGB,
    accent: RGB,
    cycle_t: float | None = None,
) -> Image.Image:
    """Render a 2x-supersampled panoramic alpine Day/Night/Dawn/Sunset sky dome.

    Supports `"day"`, `"day_backdrop"`, `"dawn"`, `"sunset"`, `"night"`, `"night_backdrop"`,
    and continuous ``cycle_t`` (0.0..1.0) simulation.
    """
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    sky = Image.new("RGBA", (sw, sh), (10, 14, 28, 255))
    sdraw = ImageDraw.Draw(sky)

    if cycle_t is not None:
        t_cyc = cycle_t % 1.0
        if t_cyc < 0.22:
            phase = "dawn"
            u = t_cyc / 0.22
            top_col = _blend_rgb((18, 28, 68), _blend_rgb(day_sky, (14, 116, 144), 0.25), u * 0.75)
            mid_col = _blend_rgb((182, 74, 112), _blend_rgb(day_sky, (125, 211, 252), 0.45), u * 0.7)
            horizon_col = _blend_rgb((251, 146, 60), (254, 215, 170), u)
            celestial_u = u * 0.35
        elif t_cyc < 0.52:
            phase = "day"
            u = (t_cyc - 0.22) / 0.30
            top_col = _blend_rgb(day_sky, (12, 74, 148), 0.35)
            mid_col = _blend_rgb(day_sky, (96, 195, 252), 0.50)
            horizon_col = (254, 215, 170)
            celestial_u = 0.35 + u * 0.35
        elif t_cyc < 0.74:
            phase = "sunset"
            u = (t_cyc - 0.52) / 0.22
            top_col = _blend_rgb(_blend_rgb(day_sky, (14, 116, 144), 0.25), (16, 20, 56), u)
            mid_col = _blend_rgb((224, 96, 70), (138, 38, 86), u)
            horizon_col = _blend_rgb((249, 115, 22), (225, 68, 52), u)
            celestial_u = 0.70 + u * 0.30
        else:
            phase = "night"
            u = (t_cyc - 0.74) / 0.26
            top_col = _blend_rgb(night_sky, (8, 13, 34), 0.55)
            mid_col = _blend_rgb(night_sky, (22, 38, 82), 0.65)
            horizon_col = (18, 42, 78)
            celestial_u = u
    else:
        celestial_u = 0.5
        if phase in ("day", "day_backdrop"):
            top_col = _blend_rgb(day_sky, (12, 74, 148), 0.35)
            mid_col = _blend_rgb(day_sky, (96, 195, 252), 0.50)
            horizon_col = (254, 215, 170)
        elif phase == "dawn":
            top_col = (24, 34, 84)
            mid_col = (196, 94, 118)
            horizon_col = (253, 186, 116)
        elif phase == "sunset":
            top_col = (20, 30, 74)
            mid_col = (186, 64, 96)
            horizon_col = (249, 115, 22)
        else:  # night / night_backdrop
            top_col = _blend_rgb(night_sky, (8, 13, 34), 0.55)
            mid_col = _blend_rgb(night_sky, (22, 38, 82), 0.65)
            horizon_col = (18, 42, 78)

    # Smooth atmospheric sky gradient (non-black floor so BlackIsTransparent never cuts sky)
    for y in range(0, sh, 2):
        t = y / max(1, sh - 1)
        if t < 0.58:
            col = _blend_rgb(top_col, mid_col, t / 0.58)
        else:
            col = _blend_rgb(mid_col, horizon_col, (t - 0.58) / 0.42)
        col = (max(8, col[0]), max(12, col[1]), max(20, col[2]))
        sdraw.rectangle((0, y, sw - 1, min(sh - 1, y + 1)), fill=(*col, 255))

    is_dayish = phase in ("day", "day_backdrop", "dawn", "sunset")
    overlay = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    if is_dayish:
        if cycle_t is not None:
            sx = int(sw * (0.20 + 0.60 * celestial_u))
            sy = int(sh * (0.56 - 0.30 * math.sin(celestial_u * math.pi)))
            for r, col, a in ((68, (254, 215, 170), 65), (42, (253, 224, 71), 150), (24, (255, 251, 235), 255)):
                odraw.ellipse((sx - r, sy - r, sx + r, sy + r), fill=(*col, a))
        elif phase != "day_backdrop":
            sx = int(sw * (0.72 if phase == "day" else 0.28 if phase == "dawn" else 0.78))
            sy = int(sh * (0.34 if phase == "day" else 0.56))
            for r, col, a in ((68, (254, 215, 170), 65), (42, (253, 224, 71), 150), (24, (255, 251, 235), 255)):
                odraw.ellipse((sx - r, sy - r, sx + r, sy + r), fill=(*col, a))

        # Soft volumetric multi-puff alpine clouds with alpha shading
        cloud_t = ((cycle_t if cycle_t is not None else 0.28) * 2.0) % 1.0
        for off, cy_f, cw, c_alpha in ((0.06, 0.33, 108, 175), (0.62, 0.45, 86, 150)):
            cx_c = int(((cloud_t + off) % 1.0) * (sw + cw) - cw // 2)
            cy_c = int(sh * cy_f)
            odraw.ellipse((cx_c - cw // 2, cy_c - 10, cx_c + cw // 2, cy_c + 14), fill=(214, 230, 248, c_alpha - 25))
            odraw.ellipse((cx_c - cw // 3, cy_c - 22, cx_c + cw // 6, cy_c + 10), fill=(244, 249, 255, c_alpha))
            odraw.ellipse((cx_c - cw // 8, cy_c - 26, cx_c + cw // 3, cy_c + 8), fill=(255, 255, 255, min(230, c_alpha + 25)))
    else:
        # Shimmering multi-band aurora borealis ribbon
        phase_shift = (cycle_t or 0.0) * 16.0
        aurora_pts = [(x, int(sh * 0.34 + 16 * math.sin(x * 0.018 + phase_shift))) for x in range(24, sw - 24, 16)]
        for dy, col, w_line, alpha in (
            (-12, (20, 184, 166), 14, 55),
            (-4, (34, 211, 238), 10, 95),
            (4, (129, 140, 248), 8, 80),
        ):
            odraw.line([(x, y + dy) for x, y in aurora_pts], fill=(*col, alpha), width=w_line)
        # Multi-magnitude starfield
        star_coords = (
            (92, 54, 3), (144, 38, 2), (188, 72, 2), (242, 34, 3), (296, 62, 2),
            (352, 30, 3), (410, 56, 2), (468, 44, 3), (504, 82, 2), (132, 96, 2),
            (318, 92, 2), (434, 94, 2), (212, 48, 2), (386, 74, 2),
        )
        for idx_s, (sx, sy, sr) in enumerate(star_coords):
            if sx < sw - 12 and sy < sh - 44:
                tw = 250 if ((int((cycle_t or 0.0) * 24) + idx_s) % 3) != 0 else 150
                odraw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(tw, tw, 255, 235))
        if phase != "night_backdrop":
            if cycle_t is not None:
                mx = int(sw * (0.28 + 0.48 * celestial_u))
                my = int(sh * (0.42 - 0.16 * math.sin(celestial_u * math.pi)))
            else:
                mx, my = int(sw * 0.76), int(sh * 0.30)
            odraw.ellipse((mx - 36, my - 36, mx + 36, my + 36), fill=(186, 230, 253, 55))
            moon_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            ml_draw = ImageDraw.Draw(moon_layer)
            ml_draw.ellipse((mx - 24, my - 24, mx + 24, my + 24), fill=(241, 245, 249, 255))
            ml_draw.ellipse((mx - 12, my - 28, mx + 32, my + 16), fill=(0, 0, 0, 0))
            overlay.alpha_composite(moon_layer)

    sky.alpha_composite(overlay)

    # 4-layer alpine mountain panorama with atmospheric perspective & sunlit snow facets
    mt_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    mdraw = ImageDraw.Draw(mt_layer)

    # Layer 1: Distant atmospheric peaks
    distant_ridge = [
        (0, sh),
        (0, int(sh * 0.66)),
        (int(sw * 0.14), int(sh * 0.48)),
        (int(sw * 0.28), int(sh * 0.62)),
        (int(sw * 0.45), int(sh * 0.40)),
        (int(sw * 0.60), int(sh * 0.58)),
        (int(sw * 0.77), int(sh * 0.43)),
        (int(sw * 0.90), int(sh * 0.56)),
        (sw, int(sh * 0.64)),
        (sw, sh),
    ]
    dist_col = _blend_rgb(mid_col, (34, 62, 102), 0.58) if is_dayish else (20, 32, 62)
    mdraw.polygon(distant_ridge, fill=(*dist_col, 235))

    # Layer 2: Mid-range sharp alpine peaks + illuminated snow ridges
    mid_peaks = [
        (0, sh),
        (0, int(sh * 0.74)),
        (int(sw * 0.19), int(sh * 0.52)),
        (int(sw * 0.35), int(sh * 0.69)),
        (int(sw * 0.54), int(sh * 0.45)),
        (int(sw * 0.71), int(sh * 0.65)),
        (int(sw * 0.85), int(sh * 0.52)),
        (sw, int(sh * 0.72)),
        (sw, sh),
    ]
    mid_mt_col = (26, 48, 82) if phase in ("day", "day_backdrop") else (48, 34, 64) if phase in ("dawn", "sunset") else (15, 25, 48)
    mdraw.polygon(mid_peaks, fill=(*mid_mt_col, 255))

    # Sunlit snow facets on the right-facing slopes of the 3 main peaks
    snow_col = (232, 242, 254, 215) if phase in ("day", "day_backdrop") else (254, 215, 170, 195) if phase in ("dawn", "sunset") else (148, 178, 214, 125)
    for px_f, py_f, rx_f, ry_f in (
        (0.19, 0.52, 0.25, 0.61),
        (0.54, 0.45, 0.62, 0.56),
        (0.85, 0.52, 0.91, 0.62),
    ):
        px0, py0 = int(sw * px_f), int(sh * py_f)
        rx0, ry0 = int(sw * rx_f), int(sh * ry_f)
        mdraw.polygon([(px0, py0), (rx0, ry0), (int(px0 + (rx0 - px0) * 0.38), int(py0 + (ry0 - py0) * 0.82))], fill=snow_col)

    # Layer 3: Near dark-slate ridge
    near_ridge = [
        (0, sh),
        (0, int(sh * 0.84)),
        (int(sw * 0.22), int(sh * 0.67)),
        (int(sw * 0.42), int(sh * 0.81)),
        (int(sw * 0.66), int(sh * 0.65)),
        (int(sw * 0.86), int(sh * 0.79)),
        (sw, int(sh * 0.85)),
        (sw, sh),
    ]
    near_col = (14, 24, 42) if phase in ("day", "day_backdrop") else (22, 16, 34) if phase in ("dawn", "sunset") else (10, 16, 32)
    mdraw.polygon(near_ridge, fill=(*near_col, 255))

    # Layer 4: Subtle alpine lake shimmer strip at the base of the dome
    lake_y0 = int(sh * 0.88)
    for ly in range(lake_y0, sh, 2):
        lt = (ly - lake_y0) / max(1, sh - lake_y0)
        lcol = _blend_rgb(near_col, horizon_col, 0.24 * (1.0 - lt * 0.6))
        mdraw.rectangle((0, ly, sw - 1, min(sh - 1, ly + 1)), fill=(*lcol, 245))
    for ry, x0, x1 in ((int(sh * 0.91), int(sw * 0.24), int(sw * 0.76)), (int(sh * 0.95), int(sw * 0.34), int(sw * 0.66))):
        mdraw.line((x0, ry, x1, ry), fill=(*horizon_col, 85), width=2)

    sky.alpha_composite(mt_layer)

    # Mask top dome into an arched panoramic window (pure black outside dome -> transparent)
    mask_hi = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(mask_hi).chord((2, 2, sw - 3, sh * 2 - 3), start=180, end=360, fill=255)
    black_hi = Image.new("RGB", (sw, sh), (0, 0, 0))
    dome_hi = Image.composite(sky.convert("RGB"), black_hi, mask_hi)

    # Double-beveled titanium + luminous accent dome arch
    rdraw = ImageDraw.Draw(dome_hi)
    rim_col = (
        _blend_rgb(accent, (248, 250, 252), 0.35)
        if phase in ("day", "day_backdrop")
        else (251, 146, 60)
        if phase in ("dawn", "sunset")
        else (56, 189, 248)
    )
    rdraw.arc((2, 2, sw - 3, sh * 2 - 3), start=181, end=359, fill=(38, 52, 74), width=6)
    rdraw.arc((5, 5, sw - 6, sh * 2 - 6), start=181, end=359, fill=rim_col, width=3)

    return dome_hi.resize((width, height), Image.Resampling.LANCZOS)


def _render_sky_animation(
    width: int,
    height: int,
    day_sky: RGB,
    night_sky: RGB,
    accent: RGB,
    frame_count: int = 16,
) -> list[Image.Image]:
    """Render opaque RGB565 Dawn->Day->Sunset->Night panoramic sky dome frames."""
    width += width % 2
    return [
        _render_sky_dome(
            width,
            height,
            "day",
            day_sky,
            night_sky,
            accent,
            cycle_t=idx / max(1, frame_count),
        )
        for idx in range(frame_count)
    ]


def _render_radar_animation(size: int, accent: RGB, secondary: RGB, frame_count: int = 12) -> list[Image.Image]:
    """Render a rotating tactical radar sweep core in RGB565 (pure black background transparent)."""
    size += size % 2
    cx, cy = size // 2, size // 2
    max_r = size // 2 - 4
    frames: list[Image.Image] = []

    for idx in range(frame_count):
        img = Image.new("RGB", (size, size), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        angle_deg = idx * (360.0 / frame_count) - 90.0

        pulse_r = int(max_r * (0.30 + 0.65 * (idx / frame_count)))
        pulse_col = _blend_rgb((16, 24, 36), secondary, max(0.25, 1.0 - idx / frame_count))
        draw.ellipse((cx - pulse_r, cy - pulse_r, cx + pulse_r, cy + pulse_r), outline=pulse_col, width=2)

        for step in range(4):
            trail_start = angle_deg - step * 10.0
            trail_end = trail_start + 11.0
            c = _blend_rgb((12, 20, 32), secondary, max(0.22, 0.72 - step * 0.16))
            draw.pieslice((4, 4, size - 4, size - 4), start=trail_start, end=trail_end, fill=c)

        rad = math.radians(angle_deg + 10.0)
        draw.line(
            (cx, cy, int(cx + max_r * math.cos(rad)), int(cy + max_r * math.sin(rad))),
            fill=accent,
            width=2,
        )
        frames.append(img)
    return frames


def _render_ecg_animation(width: int, height: int, accent: RGB, secondary: RGB, frame_count: int = 12) -> list[Image.Image]:
    """Render a scrolling glowing biometric ECG telemetry waveform in RGB565 (black transparent)."""
    width += width % 2
    mid_y = height // 2 + 2
    beat_shape = (
        (0.00, 0.0), (0.18, 0.0), (0.24, -0.18), (0.30, 0.0),
        (0.36, 0.16), (0.42, -0.82), (0.48, 0.45), (0.54, 0.0),
        (0.64, -0.25), (0.74, 0.0), (1.00, 0.0),
    )

    def _sample_wave(u: float) -> float:
        u = u % 1.0
        for (x0, y0), (x1, y1) in zip(beat_shape, beat_shape[1:]):
            if x0 <= u <= x1:
                span = max(1e-6, x1 - x0)
                return y0 + (y1 - y0) * ((u - x0) / span)
        return 0.0

    frames: list[Image.Image] = []
    amp = height * 0.42
    for idx in range(frame_count):
        img = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        shift = idx / frame_count
        scan_x = int(width * ((idx + 1) / frame_count))

        draw.line((6, mid_y, width - 6, mid_y), fill=_blend_rgb((12, 18, 30), secondary, 0.35), width=1)

        pts: list[tuple[int, int]] = []
        for x in range(8, width - 8, 4):
            u = (x / width) * 2.0 - shift
            y = int(mid_y + _sample_wave(u) * amp)
            pts.append((x, max(4, min(height - 5, y))))

        draw.line(pts, fill=_blend_rgb((12, 18, 30), secondary, 0.55), width=4)
        draw.line(pts, fill=accent, width=2)

        dot_x = max(10, min(width - 10, scan_x))
        dot_y = int(mid_y + _sample_wave((dot_x / width) * 2.0 - shift) * amp)
        draw.ellipse((dot_x - 4, dot_y - 4, dot_x + 4, dot_y + 4), fill=_blend_rgb(accent, (255, 255, 255), 0.45))
        draw.ellipse((dot_x - 2, dot_y - 2, dot_x + 2, dot_y + 2), fill=(255, 255, 255))
        frames.append(img)
    return frames


def _render_celestial_sun_moon_hand(accent: RGB, secondary: RGB) -> tuple[Image.Image, int]:
    """Render a 2x-supersampled ARGB6666 orbiting Sun & Moon horology complication (SecondsHand)."""
    w, h = 48, 104
    scale = 2
    sw, sh = w * scale, h * scale
    cx, cy = sw // 2, sh // 2
    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Fine metallic orbital meridian & brushed-gold center jewel
    draw.line((cx, 38, cx, sh - 38), fill=(*secondary, 65), width=2)
    draw.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), fill=(15, 23, 42, 245), outline=(*accent, 235), width=3)
    draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=(255, 251, 235, 255))

    # Top: radiant multi-layer Golden Sun with 12 rays
    sun_y = 36
    sun_glow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sg = ImageDraw.Draw(sun_glow)
    sg.ellipse((cx - 34, sun_y - 34, cx + 34, sun_y + 34), fill=(251, 146, 60, 75))
    sg.ellipse((cx - 24, sun_y - 24, cx + 24, sun_y + 24), fill=(253, 224, 71, 150))
    for i in range(12):
        ang = math.radians(i * 30.0)
        x0 = cx + int(math.cos(ang) * 18)
        y0 = sun_y + int(math.sin(ang) * 18)
        x1 = cx + int(math.cos(ang) * 29)
        y1 = sun_y + int(math.sin(ang) * 29)
        sg.line((x0, y0, x1, y1), fill=(253, 224, 71, 225), width=3)
    sg.ellipse((cx - 16, sun_y - 16, cx + 16, sun_y + 16), fill=(254, 249, 195, 255))
    img.alpha_composite(sun_glow)

    # Bottom: crisp silver Crescent Moon + cool lunar halo + 3 micro-stars
    moon_y = sh - 36
    moon_halo = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    mh = ImageDraw.Draw(moon_halo)
    mh.ellipse((cx - 26, moon_y - 26, cx + 26, moon_y + 26), fill=(56, 189, 248, 65))
    for sx, sy, sr in ((cx - 28, moon_y - 8, 3), (cx + 26, moon_y + 4, 3), (cx - 18, moon_y + 20, 2)):
        mh.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(224, 242, 254, 235))
    img.alpha_composite(moon_halo)

    moon_cut = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    mc = ImageDraw.Draw(moon_cut)
    mc.ellipse((cx - 16, moon_y - 16, cx + 16, moon_y + 16), fill=(241, 245, 249, 255))
    mc.ellipse((cx - 7, moon_y - 20, cx + 23, moon_y + 10), fill=(0, 0, 0, 0))
    img.alpha_composite(moon_cut)

    return img.resize((w, h), Image.Resampling.LANCZOS), h // 2


def _render_orbital_seconds_hand(accent: RGB, secondary: RGB) -> tuple[Image.Image, int]:
    """Render an ARGB6666 luminous orbital seconds pip hand pointing to 12 o'clock."""
    w, h = 24, 226
    pivot_y = 220
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = w // 2
    # Outer glowing orbital bead at radius ~212px from pivot
    draw.ellipse((cx - 9, 2, cx + 9, 20), fill=(*accent, 90))
    draw.ellipse((cx - 6, 5, cx + 6, 17), fill=(*accent, 215))
    draw.ellipse((cx - 3, 8, cx + 3, 14), fill=(255, 255, 255, 255))
    # Subtle micro pointer tail
    draw.line((cx, 19, cx, 30), fill=(*secondary, 175), width=2)
    return img, pivot_y


def _render_tactical_hands(accent: RGB, text_rgb: RGB, secondary: RGB) -> tuple[tuple[Image.Image, int], ...]:
    """Render luminous ARGB6666 Hour, Minute, and Second analog hands pointing to 12 o'clock."""
    # Hour hand: bold skeletonized tactical sword
    hw, hh, h_pivot = 28, 148, 124
    hour_img = Image.new("RGBA", (hw, hh), (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hour_img)
    hcx = hw // 2
    hdraw.polygon([(hcx, 6), (hcx + 8, 34), (hcx + 6, h_pivot + 18), (hcx - 6, h_pivot + 18), (hcx - 8, 34)], fill=(*text_rgb, 245))
    hdraw.polygon([(hcx, 18), (hcx + 3, 40), (hcx + 3, h_pivot - 14), (hcx - 3, h_pivot - 14), (hcx - 3, 40)], fill=(*secondary, 235))
    hdraw.ellipse((hcx - 8, h_pivot - 8, hcx + 8, h_pivot + 8), fill=(30, 41, 59, 255), outline=(*text_rgb, 255), width=2)

    # Minute hand: tapered luminous precision blade
    mw, mh, m_pivot = 22, 198, 170
    min_img = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    mdraw = ImageDraw.Draw(min_img)
    mcx = mw // 2
    mdraw.polygon([(mcx, 4), (mcx + 6, 26), (mcx + 4, m_pivot + 20), (mcx - 4, m_pivot + 20), (mcx - 6, 26)], fill=(*text_rgb, 248))
    mdraw.line((mcx, 18, mcx, m_pivot - 16), fill=(*accent, 240), width=3)
    mdraw.ellipse((mcx - 6, m_pivot - 6, mcx + 6, m_pivot + 6), fill=(15, 23, 42, 255), outline=(*accent, 255), width=2)

    # Second hand: slender accent needle with luminous tip and counterweight ring
    sw, sh, s_pivot = 16, 224, 184
    sec_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(sec_img)
    scx = sw // 2
    sdraw.line((scx, 8, scx, sh - 8), fill=(*accent, 250), width=2)
    sdraw.ellipse((scx - 5, 6, scx + 5, 16), fill=(*accent, 220))
    sdraw.ellipse((scx - 2, 9, scx + 2, 13), fill=(255, 255, 255, 255))
    sdraw.ellipse((scx - 5, sh - 22, scx + 5, sh - 12), outline=(*accent, 240), width=2)
    sdraw.ellipse((scx - 4, s_pivot - 4, scx + 4, s_pivot + 4), fill=(*accent, 255))

    return ((hour_img, h_pivot), (min_img, m_pivot), (sec_img, s_pivot))


def _render_base_canvas(spec: WatchfaceSpec, width: int, height: int, scrim_alpha: int = 120) -> Image.Image:
    bg_rgb = _parse_hex_color(spec.bg_color)
    accent_rgb = _parse_hex_color(spec.accent_color)
    if spec.bg_image_bytes:
        with Image.open(BytesIO(spec.bg_image_bytes)) as src:
            base = ImageOps.fit(src.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)
        scrim = Image.new("RGBA", (width, height), (*bg_rgb, scrim_alpha))
        return Image.alpha_composite(base.convert("RGBA"), scrim).convert("RGB")

    base = Image.new("RGB", (width, height), bg_rgb)
    draw = ImageDraw.Draw(base)
    cx, cy = width // 2, height // 2
    max_r = int(min(width, height) * 0.49)
    inner_rgb = _blend_rgb(bg_rgb, accent_rgb, 0.14)
    for idx in range(24):
        t = idx / 23.0
        r = int(max_r * (1.0 - t))
        if r > 0:
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_blend_rgb(bg_rgb, inner_rgb, t))
    return base


def _draw_precision_bezel(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    outer_r: int,
    accent: RGB,
    secondary: RGB,
    text_rgb: RGB,
    compass_labels: bool = False,
) -> None:
    draw.ellipse((cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r), outline=_blend_rgb(accent, (40, 50, 68), 0.45), width=2)
    draw.ellipse((cx - outer_r + 12, cy - outer_r + 12, cx + outer_r - 12, cy + outer_r - 12), outline=(30, 41, 59), width=1)
    for idx in range(60):
        deg = idx * 6 - 90
        rad = math.radians(deg)
        is_cardinal = idx % 15 == 0
        is_hour = idx % 5 == 0
        r0 = outer_r - (13 if is_cardinal else 9 if is_hour else 5)
        x0, y0 = int(cx + r0 * math.cos(rad)), int(cy + r0 * math.sin(rad))
        x1, y1 = int(cx + outer_r * math.cos(rad)), int(cy + outer_r * math.sin(rad))
        col = accent if is_cardinal else (text_rgb if is_hour else (71, 85, 105))
        draw.line((x0, y0, x1, y1), fill=col, width=3 if is_cardinal else (2 if is_hour else 1))

    if compass_labels:
        c_font = _load_font(14, bold=True)
        for label, deg, col in (("N", -90, accent), ("E", 0, secondary), ("S", 90, secondary), ("W", 180, secondary)):
            rad = math.radians(deg)
            lx = int(cx + (outer_r - 24) * math.cos(rad))
            ly = int(cy + (outer_r - 24) * math.sin(rad))
            draw.text((lx, ly), label, fill=col, font=c_font, anchor="mm")


def _build_minimal_classic_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build the backward-compatible 5-block minimal classic watchface."""
    bg_rgb = _parse_hex_color(spec.bg_color)
    accent_rgb = _parse_hex_color(spec.accent_color)
    text_rgb = _parse_hex_color(spec.text_color)

    background = _render_base_canvas(spec, width, height, scrim_alpha=96)
    draw = ImageDraw.Draw(background)
    cx, cy = width // 2, height // 2
    outer_r = int(min(width, height) * 0.475)
    inner_r = int(min(width, height) * 0.445)
    ring_dim = _blend_rgb(bg_rgb, accent_rgb, 0.45)

    draw.ellipse((cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r), outline=accent_rgb, width=3)
    draw.ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r), outline=ring_dim, width=1)
    for deg in range(0, 360, 30):
        rad = math.radians(deg)
        r0 = outer_r - (10 if deg % 90 == 0 else 6)
        draw.line(
            (int(cx + r0 * math.cos(rad)), int(cy + r0 * math.sin(rad)), int(cx + outer_r * math.cos(rad)), int(cy + outer_r * math.sin(rad))),
            fill=accent_rgb if deg % 90 == 0 else text_rgb,
            width=3 if deg % 90 == 0 else 1,
        )

    if spec.label:
        label_font = _load_font(max(14, int(height * 0.043)), bold=True)
        draw.text((cx, int(height * 0.24)), spec.label.upper(), fill=accent_rgb, font=label_font, anchor="mm")

    if spec.show_steps:
        bar_w = int(width * 0.34)
        bar_y = int(height * 0.67)
        draw.line((cx - bar_w // 2, bar_y, cx + bar_w // 2, bar_y), fill=ring_dim, width=2)
        sub_font = _load_font(max(12, int(height * 0.032)), bold=True)
        draw.text((cx, int(height * 0.72)), "STEPS", fill=text_rgb, font=sub_font, anchor="mm")

    digit_w = max(24, int(round(width * 46 / 466)))
    digit_w += digit_w % 2
    digit_h = max(40, int(round(height * 76 / 466)))
    colon_w = max(12, int(round(width * 18 / 466)))
    colon_w += colon_w % 2

    digit_frames = _render_digit_pool(DIGIT_GLYPH_CHARS, digit_w, digit_h, text_rgb, bold=True, font_scale=0.88)
    colon_frames = _render_digit_pool(":", colon_w, digit_h, accent_rgb, bold=True, font_scale=0.88)

    total_time_w = digit_w * 4 + colon_w
    time_x = max(0, (width - total_time_w) // 2)
    time_y = max(0, int(height * 0.386))
    colon_x = time_x + digit_w * 2
    minutes_x = colon_x + colon_w

    return [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
        _BlockInput(type_id=BLOCK_HOURS_DIGITS, x=time_x, y=time_y, frames=digit_frames, black_is_transparent=True, use_alpha=False),
        _BlockInput(type_id=BLOCK_MINUTES_DIGITS, x=minutes_x, y=time_y, frames=digit_frames, black_is_transparent=True, use_alpha=False),
        _BlockInput(type_id=BLOCK_TIME_DELIMITER, x=colon_x, y=time_y, frames=colon_frames, black_is_transparent=True, use_alpha=False),
    ]


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / max(1e-6, edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def _render_horizon_twilight_overlay() -> tuple[Image.Image, int, int]:
    """Render a translucent ARGB6666 twilight atmospheric layer (< 60 KB) for Horizon Ultra.

    Placed at ``(dome_x + 13, dome_y)`` (`260x76` -> 59,280 B in ARGB6666, safely < 64 KB):
      - Over Night (`07..09`, 57='0'): blends into cool rose-violet alpine dawn with fading moon.
      - Over Day   (`17..19`, 57='1'): blends into vibrant fiery coral-orange/amber sunset.
    """
    mask = _load_asset_image("horizon_ultra/window_mask.png", "L")
    ox, oy, ow, oh = 13, 0, 260, 76
    sub_mask = mask.crop((ox, oy, ox + ow, oy + oh))
    ov = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
    px, mpx = ov.load(), sub_mask.load()
    sx, sy = 176, 52

    for y in range(oh):
        t = y / max(1, oh - 1)
        v_fade = 1.0 - _smoothstep(42.0, float(oh - 1), float(y))
        u = _smoothstep(0.0, 1.0, t)
        r = int(205 + 50 * u)
        g = int(42 + 128 * (u ** 1.15))
        b = int(78 - 46 * u)
        base_a = (108.0 + 78.0 * _smoothstep(0.0, 0.72, t)) * v_fade
        for x in range(ow):
            mv = mpx[x, y]
            if mv < 16:
                continue
            cr, cg, cb, ca = r, g, b, base_a
            dist = math.hypot((x - sx) * 0.80, (y - sy) * 1.15)
            if dist < 62.0:
                gu = (1.0 - dist / 62.0) ** 2.0
                cr = min(255, int(cr + (255 - cr) * gu))
                cg = min(255, int(cg + (232 - cg) * gu))
                cb = min(255, int(cb + (135 - cb) * gu))
                ca = min(232.0, ca + 92.0 * gu * v_fade)
            a_final = int(ca * (mv / 255.0))
            if a_final > 2:
                px[x, y] = (cr, cg, cb, a_final)
    return ov, ox, oy


def _build_4phase_24h_layers(
    day_img: Image.Image,
    twilight_img: Image.Image,
    night_img: Image.Image | None = None,
) -> tuple[list[Image.Image], list[Image.Image]]:
    """Build two 14-frame DIGIT_GLYPH_CHARS pools for 4 distinct 24h phases on DM58.

    Combined with Night baked into Background (17):
      - 00:00..06:59 ('0'): Night (either transparent ARGB6666 or seamless Night+bezel RGB565)
      - 07:00..09:59 ('0' + '7'..'9'): Dawn (58 ARGB6666 twilight blends over Night)
      - 10:00..16:59 ('1' + '0'..'6'): Day (57 shows full sunlit Day; 58 is transparent)
      - 17:00..19:59 ('1' + '7'..'9'): Sunset (58 ARGB6666 twilight blends over Day)
      - 20:00..23:59 ('2'): Night (either transparent ARGB6666 or seamless Night+bezel RGB565)
    """
    if day_img.mode == "RGBA":
        blank_tens = Image.new("RGBA", day_img.size, (0, 0, 0, 0))
    else:
        blank_tens = Image.new("RGB", day_img.size, (0, 0, 0))
    tens_frames: list[Image.Image] = []
    for ch in DIGIT_GLYPH_CHARS:
        if ch == "1":
            tens_frames.append(day_img)
        elif night_img is not None and ch in ("0", "2"):
            tens_frames.append(night_img)
        else:
            tens_frames.append(blank_tens)
    if twilight_img.mode == "RGBA":
        blank_ones = Image.new("RGBA", twilight_img.size, (0, 0, 0, 0))
    else:
        blank_ones = Image.new("RGB", twilight_img.size, (0, 0, 0))
    ones_frames = [twilight_img if ch in ("7", "8", "9") else blank_ones for ch in DIGIT_GLYPH_CHARS]
    return tens_frames, ones_frames


def _render_metallic_digit_pool(
    chars: str,
    width: int,
    height: int,
    top_color: RGB,
    bottom_color: RGB,
    font_scale: float = 0.88,
    use_alpha: bool = False,
) -> list[Image.Image]:
    """Render 2x-supersampled 3D machined-chrome metallic digits (RGB565 or ARGB6666)."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    font = _load_horological_font(int(sh * font_scale), black=True)

    # Multi-stop brushed platinum-chrome reflection gradient
    spec_top = _blend_rgb(top_color, (255, 255, 255), 0.75)
    upper_mid = _blend_rgb(top_color, (218, 228, 240), 0.45)
    horizon_band = _blend_rgb(bottom_color, (112, 128, 150), 0.55)
    lower_glow = _blend_rgb(top_color, bottom_color, 0.35)

    grad = Image.new("RGB", (sw, sh), (0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    for y in range(sh):
        t = y / max(1, sh - 1)
        if t < 0.38:
            col = _blend_rgb(spec_top, upper_mid, t / 0.38)
        elif t < 0.54:
            col = _blend_rgb(upper_mid, horizon_band, (t - 0.38) / 0.16)
        else:
            col = _blend_rgb(horizon_band, lower_glow, (t - 0.54) / 0.46)
        gdraw.line((0, y, sw - 1, y), fill=col)

    black = Image.new("RGB", (sw, sh), (0, 0, 0))
    frames: list[Image.Image] = []
    for ch in chars:
        mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(mask).text((sw // 2, sh // 2), ch, fill=255, font=font, anchor="mm")
        shadow_mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(shadow_mask).text((sw // 2 + 2, sh // 2 + 4), ch, fill=190, font=font, anchor="mm")
        if use_alpha:
            rgba = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            sh_layer = Image.new("RGBA", (sw, sh), (10, 14, 22, 0))
            sh_layer.putalpha(shadow_mask)
            fg_layer = grad.convert("RGBA")
            fg_layer.putalpha(mask)
            rgba.alpha_composite(sh_layer)
            rgba.alpha_composite(fg_layer)
            frames.append(rgba.resize((width, height), Image.Resampling.LANCZOS))
        else:
            shadow_fill = Image.new("RGB", (sw, sh), (14, 18, 26))
            canvas = Image.composite(shadow_fill, black, shadow_mask)
            canvas = Image.composite(grad, canvas, mask)
            frames.append(canvas.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_perimeter_seconds_hand(accent: RGB, secondary: RGB) -> tuple[Image.Image, int]:
    """Render a 2x-supersampled ARGB6666 perimeter radar/chronograph seconds pointer for Estilo A.

    Stays strictly on the outer tick ring (r = 178..214) so it never obstructs the alpine panorama.
    """
    scale = 2
    w_1x, h_1x = 22, 224
    pivot_1x = 212
    sw, sh = w_1x * scale, h_1x * scale
    scx = sw // 2
    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer luminous amber-orange diamond/chevron riding the 60-minute bezel track
    tip_y = 6
    draw.ellipse((scx - 16, tip_y - 2, scx + 16, tip_y + 30), fill=(*accent, 80))
    draw.polygon(
        [(scx, tip_y), (scx + 11, tip_y + 20), (scx, tip_y + 34), (scx - 11, tip_y + 20)],
        fill=(*accent, 255),
    )
    draw.polygon(
        [(scx, tip_y + 5), (scx + 5, tip_y + 18), (scx, tip_y + 26), (scx - 5, tip_y + 18)],
        fill=(255, 248, 220, 240),
    )
    # Crisp hairline tick extension inward toward chapter ring
    draw.line((scx, tip_y + 34, scx, tip_y + 62), fill=(*accent, 225), width=3)
    draw.line((scx, tip_y + 62, scx, tip_y + 78), fill=(*secondary, 130), width=2)

    return img.resize((w_1x, h_1x), Image.Resampling.LANCZOS), pivot_1x


def _build_day_night_horizon_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build Estilo A: 'Horizonte Día/Noche Ultra' (Garmin MARQ / T-Rex Ultra 3D Titanium + Photorealistic Alpine)."""
    accent = _parse_hex_color(spec.accent_color)
    secondary = _parse_hex_color(spec.secondary_accent)
    text_rgb = _parse_hex_color(spec.text_color)

    cx, cy = width // 2, height // 2
    scale = 2
    sw, sh = width * scale, height * scale
    scx = sw // 2

    if spec.bg_image_bytes:
        base_1x = _render_base_canvas(spec, width, height, scrim_alpha=125)
        bg_hi = base_1x.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
    else:
        chassis = _load_asset_image("horizon_ultra/chassis.png", "RGB")
        if chassis.size != (width, height):
            chassis = chassis.resize((width, height), Image.Resampling.LANCZOS)
        bg_hi = chassis.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")

    # Refined recessed obsidian-glass instrument overlays on the lower forged-carbon dial (y=204..408)
    overlay = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    # Glowing sculpted tactical colon at x=233 (scx), y=244 (between HH and MM)
    for cy_dot in (466, 514):
        odraw.ellipse((scx - 16, cy_dot - 16, scx + 16, cy_dot + 16), fill=(*accent, 85))
        odraw.rounded_rectangle((scx - 7, cy_dot - 8, scx + 7, cy_dot + 8), radius=4, fill=(*accent, 255))
        odraw.ellipse((scx - 3, cy_dot - 4, scx + 3, cy_dot + 2), fill=(255, 250, 235, 230))

    # Subtle titanium hairline under time
    odraw.line((184, 574, sw - 184, 574), fill=(148, 163, 184, 75), width=2)
    odraw.line((scx - 56, 574, scx + 56, 574), fill=(*accent, 175), width=2)

    # Dual recessed tactical telemetry pods (Left: PASOS, Right: BPM) — tucked cleanly inside inner dial ring
    pod_fill = (10, 14, 22, 185)
    pod_border = (148, 163, 184, 105)
    for x0, y0, x1, y1 in ((168, 638, 454, 712), (478, 638, 764, 712)):
        odraw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=pod_fill, outline=pod_border, width=2)
        odraw.line((x0 + 20, y0 + 2, x1 - 20, y0 + 2), fill=(255, 255, 255, 60), width=2)

    # Lower centered status bar (BT + Battery + KCAL) — widened cleanly so 3-slot right-aligned digits never touch % or KCAL
    odraw.rounded_rectangle((236, 724, 696, 774), radius=18, fill=(10, 14, 22, 195), outline=(*accent, 120), width=2)
    odraw.line((258, 726, 674, 726), fill=(255, 255, 255, 50), width=2)

    micro_font = _load_horological_font(20, black=False)
    tiny_font = _load_horological_font(16, black=False)
    if spec.show_date and spec.show_weather:
        odraw.line((472, 584, 472, 626), fill=(148, 163, 184, 110), width=2)
    if spec.show_weather:
        odraw.text((676, 606), "°C", fill=(*secondary, 235), font=micro_font, anchor="mm")
    if spec.show_steps:
        odraw.text((436, 654), "PASOS", fill=(*secondary, 200), font=tiny_font, anchor="rm")
    if spec.show_heart_rate:
        odraw.text((740, 654), "BPM", fill=(248, 113, 113, 215), font=tiny_font, anchor="rm")
    if spec.show_battery:
        odraw.text((464, 749), "%", fill=(*secondary, 220), font=tiny_font, anchor="mm")
    if spec.show_calories:
        odraw.text((532, 749), "KCAL", fill=(*accent, 235), font=tiny_font, anchor="mm")
    if spec.label:
        odraw.text((scx, 790), spec.label.upper()[:18], fill=(180, 194, 210, 195), font=tiny_font, anchor="mm")

    bg_hi.alpha_composite(overlay)
    background = bg_hi.resize((width, height), Image.Resampling.LANCZOS).convert("RGB")

    # Photorealistic 4-phase 24h Alpine panoramas inside chamfered chassis window (89, 83, 288x115):
    # Each digit block frame is kept strictly < 64 KB uncompressed for DM58 ATS3085L LZ4 scratch buffer:
    #   - Background (17): Night baked inside exact 284x112 region so perimeter 1-3 px rim is identical across phases
    #   - 57 ('0','2' = Night, '1' = Day; RGB565 284x112 = 63,616 B): composited onto the chassis bezel
    #     so corners match the surrounding titanium frame pixel-for-pixel (DM58 draws RGB565 opaquely)
    #   - 58 ('7','8','9', ARGB6666 260x76 = 59,280 B): Translucent twilight (Dawn over Night / Sunset over Day)
    dome_x, dome_y = 89, 83
    crop_x, crop_y, crop_w, crop_h = 90, dome_y, 284, 112
    day_pano = _load_asset_image("horizon_ultra/sky_day.png", "RGB")
    night_pano = _load_asset_image("horizon_ultra/sky_night.png", "RGB")
    dome_mask = _load_asset_image("horizon_ultra/window_mask.png", "L")

    # Restrict panorama paste strictly to the 284x112 region covered by tid=57 so perimeter edge pixels never mismatch
    inner_mask = Image.new("L", dome_mask.size, 0)
    ix0, iy0 = crop_x - dome_x, crop_y - dome_y
    inner_mask.paste(dome_mask.crop((ix0, iy0, ix0 + crop_w, iy0 + crop_h)), (ix0, iy0))

    bg_day = background.copy()
    bg_day.paste(day_pano, (dome_x, dome_y), inner_mask)
    bg_night = background.copy()
    bg_night.paste(night_pano, (dome_x, dome_y), inner_mask)

    background = bg_night if spec.enable_day_night else bg_day

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    if spec.enable_day_night:
        day_crop = bg_day.crop((crop_x, crop_y, crop_x + crop_w, crop_y + crop_h))
        night_crop = bg_night.crop((crop_x, crop_y, crop_x + crop_w, crop_y + crop_h))
        twilight_ov, tw_dx, tw_dy = _render_horizon_twilight_overlay()
        tens_frames, ones_frames = _build_4phase_24h_layers(day_crop, twilight_ov, night_img=night_crop)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_TENS_DIGITS,
                x=crop_x,
                y=crop_y,
                frames=tens_frames,
                black_is_transparent=False,
                use_alpha=False,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_ONES_DIGITS,
                x=dome_x + tw_dx,
                y=dome_y + tw_dy,
                frames=ones_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )

    # Official DM58 HoursDigits (4) + MinutesDigits (5) in ARGB6666 (matches marco.bin)
    big_digits = _render_metallic_digit_pool(
        DIGIT_GLYPH_CHARS,
        50,
        70,
        top_color=text_rgb,
        bottom_color=_blend_rgb(text_rgb, secondary, 0.28),
        font_scale=0.88,
        use_alpha=True,
    )
    blocks.append(_BlockInput(type_id=BLOCK_HOURS_DIGITS, x=118, y=208, frames=big_digits, black_is_transparent=True, use_alpha=True))
    blocks.append(_BlockInput(type_id=BLOCK_MINUTES_DIGITS, x=248, y=208, frames=big_digits, black_is_transparent=True, use_alpha=True))

    small_digits = _render_alpha_digit_pool(DIGIT_GLYPH_CHARS, 14, 22, text_rgb, bold=True, font_scale=0.84)
    pill_bg = (22, 30, 44)

    if spec.show_date:
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=132, y=292, frames=_render_days_of_week(58, 22, accent, bg_pill=pill_bg, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=196, y=292, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=246, y=287, frames=_render_weather_icons(30, 30, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=282, y=292, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_IMAGES, x=94, y=326, frames=_render_steps_icons(26, accent, secondary, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=126, y=330, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_heart_rate:
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_IMAGES, x=250, y=327, frames=_render_pulse_icons(24, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_DIGITS, x=282, y=330, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_bluetooth:
        blocks.append(_BlockInput(type_id=BLOCK_CONNECTION_IMAGES, x=126, y=364, frames=_render_connection_icons(20, secondary, use_alpha=True), black_is_transparent=True, use_alpha=True))
    if spec.show_battery:
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_IMAGES, x=150, y=366, frames=_render_battery_icons(30, 16, accent, text_rgb, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=182, y=364, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_calories:
        blocks.append(_BlockInput(type_id=BLOCK_CALORIES_DIGITS, x=286, y=364, frames=small_digits, black_is_transparent=True, use_alpha=True))
    if spec.enable_hands or spec.enable_animation:
        sec_img, sec_pivot = _render_perimeter_seconds_hand(accent, secondary)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_SECONDS_HAND,
                x=cx,
                y=cy,
                frames=[sec_img],
                black_is_transparent=True,
                arrow_full=sec_img.height,
                arrow_center=sec_pivot,
                arrow_width=sec_img.width,
                use_alpha=True,
            )
        )
    return blocks


def _render_swiss_sun_moon_plates(accent: RGB) -> tuple[Image.Image, Image.Image, Image.Image]:
    """Render 2x-supersampled Swiss haute-horlogerie enamel Day, Golden Hour & Night plates masked to the cloud window."""
    mask_1x = _load_asset_image("swiss_chrono/window_mask.png", "L")
    w_1x, h_1x = mask_1x.size
    scale = 2
    sw, sh = w_1x * scale, h_1x * scale
    mask_hi = mask_1x.resize((sw, sh), Image.Resampling.LANCZOS)

    gold_bright = (254, 240, 170)
    gold_mid = accent if accent[0] > 180 else (229, 184, 75)
    gold_deep = (168, 118, 32)

    def make_enamel(top_c: RGB, bot_c: RGB, mode: str) -> Image.Image:
        plate = Image.new("RGBA", (sw, sh), (0, 0, 0, 255))
        pdraw = ImageDraw.Draw(plate)
        for y in range(sh):
            t = y / max(1, sh - 1)
            col = _blend_rgb(top_c, bot_c, t)
            pdraw.line((0, y, sw - 1, y), fill=(*col, 255))

        # Subtle sunburst guilloche rays from center-bottom of window
        cx_w, cy_w = sw // 2, int(sh * 0.92)
        ray_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        rdraw = ImageDraw.Draw(ray_layer)
        for deg in range(-165, -14, 5):
            rad = math.radians(deg)
            x1 = cx_w + int(math.cos(rad) * sw * 0.72)
            y1 = cy_w + int(math.sin(rad) * sw * 0.72)
            rdraw.line((cx_w, cy_w, x1, y1), fill=(255, 255, 255, 18 if mode != "night" else 12), width=2)
        plate.alpha_composite(ray_layer)

        cel = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        cdraw = ImageDraw.Draw(cel)
        scx, scy = sw // 2, int(sh * (0.44 if mode != "golden" else 0.62))

        if mode in ("day", "golden"):
            sun_core = gold_mid if mode == "day" else (249, 115, 22)
            sun_hi = gold_bright if mode == "day" else (254, 215, 130)
            for r_glow, alpha in ((72, 42), (52, 78), (34, 130)):
                cdraw.ellipse((scx - r_glow, scy - r_glow, scx + r_glow, scy + r_glow), fill=(*sun_hi, alpha))
            for i in range(16):
                ang = math.radians(i * 22.5)
                is_long = i % 2 == 0
                r_out = 54 if is_long else 38
                r_in = 22
                w_half = 0.08 if is_long else 0.06
                tip = (scx + math.cos(ang) * r_out, scy + math.sin(ang) * r_out)
                p1 = (scx + math.cos(ang - w_half) * r_in, scy + math.sin(ang - w_half) * r_in)
                p2 = (scx + math.cos(ang + w_half) * r_in, scy + math.sin(ang + w_half) * r_in)
                cdraw.polygon([tip, p1, p2], fill=(*sun_core, 245))
            cdraw.ellipse((scx - 24, scy - 24, scx + 24, scy + 24), fill=(*gold_deep, 255))
            cdraw.ellipse((scx - 21, scy - 21, scx + 21, scy + 21), fill=(*sun_core, 255))
            cdraw.ellipse((scx - 14, scy - 16, scx + 12, scy + 10), fill=(*sun_hi, 235))
            for sx, sy, sr in ((scx - 98, scy - 8, 3), (scx + 96, scy - 10, 3), (scx - 74, scy - 34, 2), (scx + 76, scy - 32, 2)):
                cdraw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(*sun_hi, 200))
        else:
            # Deep cobalt midnight enamel with 24K Gold sculpted Crescent Moon + 4-point gold stars
            for r_glow, alpha in ((58, 32), (40, 62)):
                cdraw.ellipse((scx - r_glow, scy - r_glow, scx + r_glow, scy + r_glow), fill=(*gold_bright, alpha))
            moon_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            mdraw = ImageDraw.Draw(moon_layer)
            mdraw.ellipse((scx - 28, scy - 28, scx + 28, scy + 28), fill=(*gold_mid, 255))
            mdraw.ellipse((scx - 24, scy - 25, scx + 22, scy + 21), fill=(*gold_bright, 235))
            carve = Image.new("L", (sw, sh), 255)
            ImageDraw.Draw(carve).ellipse((scx - 12, scy - 31, scx + 40, scy + 21), fill=0)
            m_alpha = moon_layer.split()[3]
            final_alpha = Image.new("L", (sw, sh), 0)
            ma_px, cv_px, fa_px = m_alpha.load(), carve.load(), final_alpha.load()
            for yy in range(sh):
                for xx in range(sw):
                    if ma_px[xx, yy] and cv_px[xx, yy]:
                        fa_px[xx, yy] = ma_px[xx, yy]
            moon_layer.putalpha(final_alpha)
            cel.alpha_composite(moon_layer)
            for sx, sy, sr in (
                (scx - 96, scy + 12, 7),
                (scx - 66, scy - 20, 5),
                (scx - 122, scy + 30, 4),
                (scx + 68, scy - 16, 6),
                (scx + 102, scy + 10, 7),
                (scx + 128, scy + 28, 4),
                (scx - 36, scy - 38, 4),
                (scx + 36, scy - 36, 4),
            ):
                cdraw.polygon([(sx, sy - sr), (sx + 2, sy), (sx, sy + sr), (sx - 2, sy)], fill=(*gold_bright, 235))
                cdraw.polygon([(sx - sr, sy), (sx, sy + 2), (sx + sr, sy), (sx, sy - 2)], fill=(*gold_bright, 235))

        plate.alpha_composite(cel)
        out_hi = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        out_hi.paste(plate, (0, 0), mask_hi)
        return out_hi.resize((w_1x, h_1x), Image.Resampling.LANCZOS)

    day_plate = make_enamel((18, 64, 146), (42, 118, 206), mode="day")
    night_plate = make_enamel((10, 18, 46), (22, 38, 86), mode="night")

    # Translucent ARGB6666 twilight enamel overlay (218x87 -> 56,898 B < 64 KB):
    # Blends over Night (07..09) into cool rose-violet dawn, and over Day (17..19) into fiery orange-gold sunset.
    tw_overlay = Image.new("RGBA", (w_1x, h_1x), (0, 0, 0, 0))
    tpx = tw_overlay.load()
    mpx = mask_1x.load()
    sx, sy = w_1x // 2, int(h_1x * 0.68)
    for y in range(h_1x):
        t = y / max(1, h_1x - 1)
        u = _smoothstep(0.0, 1.0, t)
        r = int(198 + 57 * u)
        g = int(42 + 122 * (u ** 1.15))
        b = int(96 - 62 * u)
        base_a = 112.0 + 68.0 * u
        for x in range(w_1x):
            mv = mpx[x, y]
            if mv < 16:
                continue
            cr, cg, cb, ca = r, g, b, base_a
            dist = math.hypot((x - sx) * 0.72, (y - sy) * 1.15)
            if dist < 56.0:
                gu = (1.0 - dist / 56.0) ** 1.9
                cr = min(255, int(cr + (255 - cr) * gu))
                cg = min(255, int(cg + (225 - cg) * gu))
                cb = min(255, int(cb + (125 - cb) * gu))
                ca = min(228.0, ca + 75.0 * gu)
            a_final = int(ca * (mv / 255.0))
            if a_final > 2:
                tpx[x, y] = (cr, cg, cb, a_final)

    return day_plate, tw_overlay, night_plate


def _render_swiss_dauphine_hands(accent: RGB) -> tuple[tuple[Image.Image, int], tuple[Image.Image, int], tuple[Image.Image, int]]:
    """Render 2x-supersampled Swiss faceted Dauphine rhodium-steel Hour/Minute hands + Breguet Seconds hand."""
    scale = 2

    def make_dauphine(w_1x: int, h_1x: int, pivot_1x: int, tail_1x: int) -> tuple[Image.Image, int]:
        sw, sh = w_1x * scale, h_1x * scale
        scx, spiv = sw // 2, pivot_1x * scale
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        tip_y = 6
        base_y = spiv + tail_1x * scale
        half_w = sw // 2 - 4

        # Subtle soft shadow offset
        draw.polygon(
            [(scx + 2, tip_y + 3), (scx + half_w + 2, spiv + 2), (scx + 2, base_y + 3), (scx - half_w + 2, spiv + 2)],
            fill=(0, 0, 0, 115),
        )
        # Left illuminated rhodium-silver facet
        draw.polygon([(scx, tip_y), (scx - half_w, spiv), (scx, base_y)], fill=(242, 246, 252, 255))
        # Right shaded gunmetal-steel facet (true 3D Dauphine center ridge)
        draw.polygon([(scx, tip_y), (scx + half_w, spiv), (scx, base_y)], fill=(138, 150, 168, 255))
        # Pale-ice Super-LumiNova center strip
        lume_w = max(3, half_w // 4)
        draw.polygon(
            [(scx, tip_y + 26), (scx + lume_w, spiv - 28), (scx - lume_w, spiv - 28)],
            fill=(214, 245, 255, 235),
        )
        # Polished center collar
        draw.ellipse((scx - 10, spiv - 10, scx + 10, spiv + 10), fill=(220, 228, 238, 255), outline=(64, 74, 88, 255), width=2)
        return img.resize((w_1x, h_1x), Image.Resampling.LANCZOS), pivot_1x

    hour_hand = make_dauphine(26, 146, 120, 22)
    minute_hand = make_dauphine(22, 196, 170, 22)

    # Sweeping Swiss Seconds Hand with open Breguet ring counterbalance
    w_s, h_s, piv_s = 18, 232, 184
    sw, sh = w_s * scale, h_s * scale
    scx, spiv = sw // 2, piv_s * scale
    sec = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(sec)
    gold_col = accent if accent[0] > 180 else (229, 184, 75)
    # Shadow
    sdraw.line((scx + 2, 10, scx + 2, sh - 18), fill=(0, 0, 0, 95), width=4)
    # Main ultra-slim needle
    sdraw.polygon([(scx, 6), (scx + 3, spiv), (scx - 3, spiv)], fill=(*gold_col, 255))
    sdraw.line((scx, spiv, scx, sh - 22), fill=(*gold_col, 255), width=4)
    # Open circular Breguet counterbalance ring
    sdraw.ellipse((scx - 10, sh - 32, scx + 10, sh - 12), outline=(*gold_col, 255), width=4)
    # Center pinion jewel cap
    sdraw.ellipse((scx - 11, spiv - 11, scx + 11, spiv + 11), fill=(*gold_col, 255), outline=(92, 68, 24, 255), width=2)
    sdraw.ellipse((scx - 5, spiv - 5, scx + 5, spiv + 5), fill=(254, 244, 195, 255))
    second_hand = (sec.resize((w_s, h_s), Image.Resampling.LANCZOS), piv_s)

    return hour_hand, minute_hand, second_hand


def _build_swiss_chrono_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build Estilo B: 'Cronógrafo Suizo Día/Noche' (Haute Horlogerie Analog + Sun/Moon Enamel + Recessed Date)."""
    accent = _parse_hex_color(spec.accent_color)
    secondary = _parse_hex_color(spec.secondary_accent)
    text_rgb = _parse_hex_color(spec.text_color)

    cx, cy = width // 2, height // 2
    scale = 2
    sw, sh = width * scale, height * scale
    scx = sw // 2

    if spec.bg_image_bytes:
        base_1x = _render_base_canvas(spec, width, height, scrim_alpha=125)
        bg_hi = base_1x.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
    else:
        chassis = _load_asset_image("swiss_chrono/chassis.png", "RGB")
        if chassis.size != (width, height):
            chassis = chassis.resize((width, height), Image.Resampling.LANCZOS)
        bg_hi = chassis.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")

    overlay = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    tiny_font = _load_horological_font(15, black=False)
    micro_font = _load_horological_font(18, black=False)
    gold_trim = accent if accent[0] > 180 else (218, 178, 86)

    # Discreet Swiss engravings & twin horological sub-registers on the lower sunburst dial
    if spec.label:
        odraw.text((scx, 514), spec.label.upper()[:16], fill=(208, 216, 228, 195), font=tiny_font, anchor="mm")

    # Fine hairline divider between Sun/Moon day-weather row and lower sub-registers
    odraw.line((290, 588, sw - 290, 588), fill=(156, 170, 190, 75), width=2)
    odraw.line((scx - 42, 588, scx + 42, 588), fill=(*gold_trim, 145), width=2)

    if spec.show_weather:
        odraw.text((646, 558), "°C", fill=(*secondary, 225), font=micro_font, anchor="mm")

    # Twin recessed Geneva sub-register frames (Left: PASOS at x=336, Right: BAT % at x=600)
    sub_fill = (12, 16, 24, 170)
    sub_outer = (158, 170, 188, 115)
    sub_inner = (*gold_trim, 85)
    if spec.show_steps:
        odraw.rounded_rectangle((264, 600, 408, 696), radius=24, fill=sub_fill, outline=sub_outer, width=2)
        odraw.rounded_rectangle((268, 604, 404, 692), radius=21, outline=sub_inner, width=1)
        odraw.text((336, 619), "PASOS", fill=(182, 194, 212, 200), font=tiny_font, anchor="mm")
    if spec.show_battery:
        odraw.rounded_rectangle((528, 600, 672, 696), radius=24, fill=sub_fill, outline=sub_outer, width=2)
        odraw.rounded_rectangle((532, 604, 668, 692), radius=21, outline=sub_inner, width=1)
        odraw.text((600, 619), "BAT %", fill=(182, 194, 212, 200), font=tiny_font, anchor="mm")
    if spec.show_date:
        # Double-stepped beveled Geneva Grande Date aperture at 6 o'clock (center x=468, y=660)
        odraw.rounded_rectangle((426, 630, 510, 692), radius=10, fill=(14, 18, 26, 225), outline=(*gold_trim, 170), width=2)
        odraw.rounded_rectangle((430, 634, 506, 688), radius=7, outline=(220, 228, 240, 110), width=1)

    bg_hi.alpha_composite(overlay)
    background = bg_hi.resize((width, height), Image.Resampling.LANCZOS).convert("RGB")

    # Ornate enamel 4-phase 24h Sun/Golden/Moon plates inside exact cloud aperture (130, 113, 218x87)
    win_x, win_y = 130, 113
    day_plate, golden_plate, night_plate = _render_swiss_sun_moon_plates(accent)
    _paste_frame(background, night_plate if spec.enable_day_night else day_plate, win_x, win_y, black_is_transparent=True)

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    if spec.enable_day_night:
        tens_frames, ones_frames = _build_4phase_24h_layers(day_plate, golden_plate)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_TENS_DIGITS,
                x=win_x,
                y=win_y,
                frames=tens_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_ONES_DIGITS,
                x=win_x,
                y=win_y,
                frames=ones_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )

    # 2x-supersampled ARGB6666 horological numerals & alpha widgets (no jagged edges or black boxes on DM58)
    silver_digits = _render_alpha_digit_pool(DIGIT_GLYPH_CHARS, 14, 20, (238, 243, 250), bold=False, font_scale=0.84)
    date_digits = _render_alpha_digit_pool(DIGIT_GLYPH_CHARS, 14, 20, (248, 250, 254), bold=True, font_scale=0.86)
    pill_bg = (16, 22, 32)
    gold_txt = accent if accent[0] > 180 else (232, 192, 102)

    # Day cartouche + Weather/Temp row (y=268) & Recessed Geneva sub-registers (y=320)
    if spec.show_date:
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=148, y=268, frames=_render_days_of_week(56, 20, gold_txt, bg_pill=pill_bg, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=220, y=320, frames=date_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=242, y=264, frames=_render_weather_icons(26, 26, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=272, y=268, frames=silver_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=140, y=320, frames=silver_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_battery:
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=280, y=320, frames=silver_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_bluetooth:
        blocks.append(_BlockInput(type_id=BLOCK_CONNECTION_IMAGES, x=224, y=296, frames=_render_connection_icons(18, secondary, use_alpha=True), black_is_transparent=True, use_alpha=True))

    # Hardware-rotated Luxury Dauphine Analog Hands
    if spec.enable_hands:
        (h_img, h_piv), (m_img, m_piv), (s_img, s_piv) = _render_swiss_dauphine_hands(accent)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_HAND,
                x=cx,
                y=cy,
                frames=[h_img],
                black_is_transparent=True,
                arrow_full=h_img.height,
                arrow_center=h_piv,
                arrow_width=h_img.width,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_MINUTES_HAND,
                x=cx,
                y=cy,
                frames=[m_img],
                black_is_transparent=True,
                arrow_full=m_img.height,
                arrow_center=m_piv,
                arrow_width=m_img.width,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_SECONDS_HAND,
                x=cx,
                y=cy,
                frames=[s_img],
                black_is_transparent=True,
                arrow_full=s_img.height,
                arrow_center=s_piv,
                arrow_width=s_img.width,
                use_alpha=True,
            )
        )

    return blocks


def _render_alpha_digit_pool(
    chars: str,
    width: int,
    height: int,
    color: RGB,
    bold: bool = True,
    font_scale: float = 0.84,
) -> list[Image.Image]:
    """Render 2x-supersampled ARGB6666 anti-aliased digits for clean contrast on light dials."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    font = _load_horological_font(int(sh * font_scale), black=bold)
    frames: list[Image.Image] = []
    for ch in chars:
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        draw.text((sw // 2, sh // 2), ch, fill=(*color, 255), font=font, anchor="mm")
        frames.append(canvas.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_vintage_moonphase_frames(
    width: int = 106,
    height: int = 50,
    use_alpha: bool = True,
) -> list[Image.Image]:
    """Render 14 daily moonphase frames (2x 7-day cycle) for DM58 DaysOfWeek (15).

    Kept compact (`106x50` ARGB6666 -> 15,900 B/frame, strictly < 64 KB per frame)
    with clean RGBA alpha outside the scalloped arch so DM58 renders block 15
    crisply on light dials without black-corner colorkey artifacts.
    """
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    cx = sw // 2

    # Build classic scalloped double-cloud moonphase aperture mask
    mask_hi = Image.new("L", (sw, sh), 0)
    md = ImageDraw.Draw(mask_hi)
    arch_r = sw // 2 - 4
    md.pieslice((cx - arch_r, 4, cx + arch_r, 4 + arch_r * 2), start=180, end=360, fill=255)
    cloud_r = int(sw * 0.255)
    md.ellipse((cx - int(sw * 0.27) - cloud_r, sh - int(cloud_r * 0.72), cx - int(sw * 0.27) + cloud_r, sh + int(cloud_r * 1.28)), fill=0)
    md.ellipse((cx + int(sw * 0.27) - cloud_r, sh - int(cloud_r * 0.72), cx + int(sw * 0.27) + cloud_r, sh + int(cloud_r * 1.28)), fill=0)

    base_hi = Image.new("RGBA", (sw, sh), (0, 0, 0, 0)) if use_alpha else Image.new("RGB", (sw, sh), (0, 0, 0))

    phase_configs = (
        ("new", 0.0),
        ("wax_crescent", 0.22),
        ("first_quarter", 0.50),
        ("wax_gibbous", 0.78),
        ("full", 1.0),
        ("wan_gibbous", -0.78),
        ("last_quarter", -0.50),
    )
    stars = (
        (cx - 66, 42, 4), (cx - 46, 24, 3), (cx - 26, 36, 3),
        (cx + 28, 34, 3), (cx + 48, 22, 4), (cx + 68, 44, 3),
        (cx - 74, 64, 3), (cx + 74, 62, 3), (cx - 2, 14, 3),
    )
    lbl_font = _load_horological_font(15, black=True)

    week_frames: list[Image.Image] = []
    for (_pname, phase_val), day_lbl in zip(phase_configs, WEEKDAY_LABELS):
        plate = Image.new("RGBA", (sw, sh), (14, 24, 58, 255))
        pdraw = ImageDraw.Draw(plate)
        pdraw.rectangle((0, sh // 2, sw - 1, sh - 1), fill=(22, 38, 82, 255))

        for sx, sy, sr in stars:
            pdraw.polygon([(sx, sy - sr), (sx + 2, sy), (sx, sy + sr), (sx - 2, sy)], fill=(238, 246, 255, 240))
            pdraw.polygon([(sx - sr, sy), (sx, sy + 2), (sx + sr, sy), (sx, sy - 2)], fill=(238, 246, 255, 240))

        mx, my, mr = cx, int(sh * 0.44), 30
        illum = abs(phase_val)
        if illum > 0.05:
            glow_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow_layer)
            for dr, a_mul in ((12, 24), (7, 42), (3, 64)):
                gd.ellipse((mx - mr - dr, my - mr - dr, mx + mr + dr, my + mr + dr), fill=(125, 211, 252, int(a_mul * illum)))
            plate.alpha_composite(glow_layer)

        moon_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        mpx = moon_img.load()
        for yy in range(my - mr - 1, my + mr + 2):
            dy = (yy - my) / float(mr)
            if abs(dy) > 1.0:
                continue
            x_span = math.sqrt(max(0.0, 1.0 - dy * dy))
            for xx in range(mx - mr - 1, mx + mr + 2):
                dx = (xx - mx) / float(mr)
                r2 = dx * dx + dy * dy
                if r2 > 1.0:
                    continue
                shade = 0.72 + 0.28 * math.sqrt(max(0.0, 1.0 - r2))
                maria = 0.90 if ((math.sin(dx * 5.2 + 0.8) * math.cos(dy * 4.4 - 0.5)) > 0.35) else 1.0
                if phase_val == 0.0:
                    lit = 0.55 if r2 > 0.84 else 0.0
                elif phase_val == 1.0:
                    lit = 1.0
                elif phase_val > 0.0:
                    tx = (1.0 - 2.0 * phase_val) * x_span
                    lit = max(0.0, min(1.0, 0.5 + (dx - tx) * 9.0))
                else:
                    tx = (2.0 * abs(phase_val) - 1.0) * x_span
                    lit = max(0.0, min(1.0, 0.5 + (tx - dx) * 9.0))

                lit_col = (int(120 * shade * maria), int(228 * shade * maria), int(255 * shade * maria))
                c = _blend_rgb((20, 32, 62), lit_col, lit)
                mpx[xx, yy] = (c[0], c[1], c[2], 255)
        plate.alpha_composite(moon_img)

        out_hi = base_hi.copy()
        if use_alpha:
            out_hi.paste(plate, (0, 0), mask_hi)
            od = ImageDraw.Draw(out_hi)
            od.arc((cx - arch_r, 4, cx + arch_r, 4 + arch_r * 2), start=180, end=360, fill=(130, 160, 194, 255), width=3)
            od.rounded_rectangle((cx - 22, sh - 20, cx + 22, sh - 2), radius=6, fill=(18, 32, 60, 255), outline=(120, 168, 218, 255), width=2)
            od.text((cx, sh - 11), day_lbl, fill=(232, 244, 255, 255), font=lbl_font, anchor="mm")
        else:
            out_hi.paste(plate.convert("RGB"), (0, 0), mask_hi)
            od = ImageDraw.Draw(out_hi)
            od.arc((cx - arch_r, 4, cx + arch_r, 4 + arch_r * 2), start=180, end=360, fill=(130, 160, 194), width=3)
            od.rounded_rectangle((cx - 22, sh - 20, cx + 22, sh - 2), radius=6, fill=(18, 32, 60), outline=(120, 168, 218), width=2)
            od.text((cx, sh - 11), day_lbl, fill=(232, 244, 255), font=lbl_font, anchor="mm")
        week_frames.append(out_hi.resize((width, height), Image.Resampling.LANCZOS))

    return week_frames + week_frames


def _render_vintage_power_reserve_needles(width: int = 104, height: int = 54) -> list[Image.Image]:
    """Render 5 ARGB6666 rotating cobalt pointer frames for the 6h Power Reserve subdial (BatteryImages 8)."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    piv_x, piv_y = sw // 2, 16
    # Angles from right (0% -> +58 deg from down? No: 0 deg=right, 90=down, 180=left)
    # 0% = 22 deg (right-lower), 25% = 56 deg, 50% = 90 deg (down), 75% = 124 deg, 100% = 158 deg (left-lower)
    angles_deg = (22.0, 56.0, 90.0, 124.0, 158.0)
    colors = ((220, 38, 38), (234, 88, 12), (29, 99, 220), (29, 99, 220), (22, 163, 74))
    frames: list[Image.Image] = []
    for deg, col in zip(angles_deg, colors):
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        rad = math.radians(deg)
        tip_len = 50.0
        tail_len = 12.0
        ux, uy = math.cos(rad), math.sin(rad)
        px, py = -uy, ux
        tip = (piv_x + ux * tip_len, piv_y + uy * tip_len)
        left = (piv_x + px * 5.5, piv_y + py * 5.5)
        right = (piv_x - px * 5.5, piv_y - py * 5.5)
        tail = (piv_x - ux * tail_len, piv_y - uy * tail_len)
        # Soft drop shadow
        d.polygon([(x + 2, y + 3) for x, y in (tip, left, tail, right)], fill=(15, 23, 42, 95))
        # Faceted cobalt pointer
        d.polygon([tip, left, tail, right], fill=(*col, 255))
        d.polygon([tip, left, (piv_x, piv_y)], fill=(*_blend_rgb(col, (255, 255, 255), 0.35), 245))
        # Steel hub cap
        d.ellipse((piv_x - 8, piv_y - 8, piv_x + 8, piv_y + 8), fill=(52, 66, 86, 255), outline=(226, 236, 248, 255), width=2)
        d.ellipse((piv_x - 3, piv_y - 3, piv_x + 3, piv_y + 3), fill=(240, 248, 255, 255))
        frames.append(img.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_vintage_steps_gauge(size: int = 104, accent: RGB = (29, 99, 220)) -> list[Image.Image]:
    """Render 5 ARGB6666 subdial progress arc frames for the 9h Activity subdial (StepsImages 32)."""
    size += size % 2
    scale = 2
    s = size * scale
    pad = 5
    frames: list[Image.Image] = []
    for idx in range(5):
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        sweep = int(360 * ((idx + 1) / 5.0))
        col = accent if idx < 4 else (22, 163, 74)
        d.arc((pad, pad, s - pad, s - pad), start=-90, end=-90 + sweep, fill=(*col, 230), width=8)
        # Small tip marker dot at end of arc
        end_rad = math.radians(-90 + sweep)
        r_mid = s // 2 - pad - 4
        tx = s // 2 + int(math.cos(end_rad) * r_mid)
        ty = s // 2 + int(math.sin(end_rad) * r_mid)
        d.ellipse((tx - 6, ty - 6, tx + 6, ty + 6), fill=(255, 255, 255, 245), outline=(*col, 255), width=2)
        frames.append(img.resize((size, size), Image.Resampling.LANCZOS))
    return frames


def _render_vintage_celestial_plates(
    width: int = 136,
    height: int = 68,
) -> tuple[Image.Image, Image.Image, Image.Image]:
    """Render 2x-supersampled ARGB6666 Day, Twilight overlay & Night plates for the 6 o'clock scalloped aperture.

    Sized `136x68` (`27,744 B` per frame in ARGB6666, well under 64 KB):
      - Night (`20..06`, baked in Background 17): photorealistic cratered moon & starry sapphire enamel sky.
      - Dawn  (`07..09`, 58 ARGB6666 over Night): warm rose-violet & golden horizon dawn glow.
      - Day   (`10..16`, 57 ARGB6666): radiant 24K golden sun & sunlit clouds on cerulean enamel sky.
      - Sunset(`17..19`, 58 ARGB6666 over Day): fiery coral-amber & magenta dusk glow.
    """
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    cx = sw // 2

    # Classic scalloped double-cloud horological aperture mask (2x for smooth anti-aliased edges)
    mask_hi = Image.new("L", (sw, sh), 0)
    md = ImageDraw.Draw(mask_hi)
    arch_r = sw // 2 - 4
    md.pieslice((cx - arch_r, 4, cx + arch_r, 4 + arch_r * 2), start=180, end=360, fill=255)
    cloud_r = int(sw * 0.255)
    md.ellipse((cx - int(sw * 0.27) - cloud_r, sh - int(cloud_r * 0.72), cx - int(sw * 0.27) + cloud_r, sh + int(cloud_r * 1.28)), fill=0)
    md.ellipse((cx + int(sw * 0.27) - cloud_r, sh - int(cloud_r * 0.72), cx + int(sw * 0.27) + cloud_r, sh + int(cloud_r * 1.28)), fill=0)

    def build_plate(asset_rel: str) -> Image.Image:
        src = _load_asset_image(asset_rel, "RGB").resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
        out_hi = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        out_hi.paste(src, (0, 0), mask_hi)
        # Subtle inner shadow rim along the upper arch for realistic recessed enamel depth
        od = ImageDraw.Draw(out_hi)
        od.arc((cx - arch_r, 4, cx + arch_r, 4 + arch_r * 2), start=180, end=360, fill=(18, 41, 75, 220), width=4)
        return out_hi.resize((width, height), Image.Resampling.LANCZOS)

    day_plate = build_plate("vintage_lunar/sky_day.png")
    night_plate = build_plate("vintage_lunar/sky_night.png")

    # Translucent ARGB6666 twilight atmospheric overlay (blends over Night for Dawn and over Day for Sunset)
    mask_1x = mask_hi.resize((width, height), Image.Resampling.LANCZOS)
    tw_overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    tpx = tw_overlay.load()
    mpx = mask_1x.load()
    sx, sy = int(width * 0.56), int(height * 0.62)
    for y in range(height):
        t = y / max(1, height - 1)
        u = _smoothstep(0.0, 1.0, t)
        r = int(206 + 49 * u)
        g = int(46 + 124 * (u ** 1.12))
        b = int(96 - 62 * u)
        base_a = 110.0 + 70.0 * u
        for x in range(width):
            mv = mpx[x, y]
            if mv < 16:
                continue
            cr, cg, cb, ca = r, g, b, base_a
            dist = math.hypot((x - sx) * 0.78, (y - sy) * 1.15)
            if dist < 44.0:
                gu = (1.0 - dist / 44.0) ** 1.9
                cr = min(255, int(cr + (255 - cr) * gu))
                cg = min(255, int(cg + (228 - cg) * gu))
                cb = min(255, int(cb + (132 - cb) * gu))
                ca = min(230.0, ca + 78.0 * gu)
            a_final = int(ca * (mv / 255.0))
            if a_final > 2:
                tpx[x, y] = (cr, cg, cb, a_final)

    return day_plate, tw_overlay, night_plate


def _render_vintage_breguet_hands(accent: RGB) -> tuple[tuple[Image.Image, int], tuple[Image.Image, int], tuple[Image.Image, int]]:
    """Render 4x-supersampled ARGB6666 3D metallic blued-steel luminous hands + faceted pointer seconds hand.

    Uses true 3D beveled metallic gradients, soft Gaussian-blurred drop shadows, recessed pearl-white
    Super-LumiNova inlays, and a domed brushed-steel center pinion to match photorealistic dial artwork.
    """
    scale = 4

    def make_nautical_hand(w_1x: int, h_1x: int, piv_1x: int) -> tuple[Image.Image, int]:
        sw, sh = w_1x * scale, h_1x * scale
        scx, spiv = sw // 2, piv_1x * scale
        tip_y = 6 * scale
        tail_y = min(sh - 6 * scale, spiv + 14 * scale)
        shoulder_y = tip_y + 11 * scale
        half_w = max(5 * scale, sw // 2 - 4 * scale)

        blade_pts = [
            (scx, tip_y),
            (scx - half_w, shoulder_y),
            (scx - int(half_w * 0.88), spiv),
            (scx, tail_y),
            (scx + int(half_w * 0.88), spiv),
            (scx + half_w, shoulder_y),
        ]

        # 1. Realistic soft Gaussian-blurred drop shadow floating beneath the hand
        shadow_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        shd = ImageDraw.Draw(shadow_layer)
        shd.polygon([(x + 3 * scale // 2, y + 2 * scale) for x, y in blade_pts], fill=(10, 22, 44, 118))
        shd.ellipse(
            (scx - 7 * scale + 3 * scale // 2, spiv - 7 * scale + 2 * scale, scx + 7 * scale + 3 * scale // 2, spiv + 7 * scale + 2 * scale),
            fill=(10, 22, 44, 130),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=2.2 * scale))

        # 2. True 3D metallic blued-steel faceted blade (per-pixel left/right slope shading + bevel glint)
        blade_mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(blade_mask).polygon(blade_pts, fill=255)
        blade_img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        bpx = blade_img.load()
        mpx = blade_mask.load()
        y_span = max(1, tail_y - tip_y)
        for yy in range(max(0, tip_y - 1), min(sh, tail_y + 2)):
            vt = (yy - tip_y) / float(y_span)
            # Subtle brushed longitudinal sheen along the length of the steel blade
            sheen = 1.0 + 0.14 * math.sin(vt * math.pi * 2.2 - 0.5)
            for xx in range(max(0, scx - half_w - 2), min(sw, scx + half_w + 3)):
                if mpx[xx, yy] == 0:
                    continue
                dx = (xx - scx) / float(max(1, half_w))
                if dx <= 0.0:
                    # Illuminated left bevel: specular steel-blue -> deep royal navy
                    u = min(1.0, abs(dx))
                    col = _blend_rgb((92, 134, 192), (18, 44, 86), u ** 0.78)
                    if 0.78 <= u <= 0.96:
                        col = _blend_rgb(col, (168, 200, 238), 0.45)
                else:
                    # Shaded right bevel: rich midnight blued-steel -> crisp dark edge
                    u = min(1.0, dx)
                    col = _blend_rgb((28, 58, 108), (9, 22, 46), u ** 0.72)
                bpx[xx, yy] = (
                    min(255, int(col[0] * sheen)),
                    min(255, int(col[1] * sheen)),
                    min(255, int(col[2] * sheen)),
                    255,
                )

        # Crisp dark blued-steel micro-contour around blade
        bd = ImageDraw.Draw(blade_img)
        bd.polygon(blade_pts, outline=(12, 28, 56, 235), width=max(2, scale // 2))
        # Fine polished rhodium ridge along left upper chamfer
        bd.line((scx, tip_y + scale, scx - half_w + scale, shoulder_y), fill=(196, 220, 248, 200), width=max(2, scale // 2))

        # 3. Recessed pearl-white Super-LumiNova inlay with subtle inner depth bevel
        lume_w = max(2 * scale, int(half_w * 0.46))
        ly0 = shoulder_y + 2 * scale
        ly1 = spiv - 11 * scale
        bd.rounded_rectangle(
            (scx - lume_w - scale // 2, ly0 - scale // 2, scx + lume_w + scale // 2, ly1 + scale // 2),
            radius=lume_w,
            fill=(10, 24, 48, 240),
        )
        # Soft vertical pearl gradient inside the luminous strip
        lume_mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(lume_mask).rounded_rectangle(
            (scx - lume_w, ly0, scx + lume_w, ly1),
            radius=max(2, lume_w - 1),
            fill=255,
        )
        lmpx = lume_mask.load()
        lspan = max(1, ly1 - ly0)
        for yy in range(ly0, ly1 + 1):
            t = (yy - ly0) / float(lspan)
            base_c = _blend_rgb((254, 255, 255), (226, 236, 248), t * 0.65)
            for xx in range(scx - lume_w, scx + lume_w + 1):
                if lmpx[xx, yy] == 0:
                    continue
                # Subtle inner concave shading near the edges of the lume channel
                edge_d = abs(xx - scx) / float(max(1, lume_w))
                c = _blend_rgb(base_c, (194, 210, 228), (edge_d ** 2.4) * 0.42)
                bpx[xx, yy] = (c[0], c[1], c[2], 255)

        # 4. 3D domed metallic center pinion cap
        cap_r = 7 * scale
        for rr in range(cap_r, 0, -1):
            t = rr / float(cap_r)
            c = _blend_rgb((124, 158, 206), (12, 28, 56), t ** 0.85)
            bd.ellipse((scx - rr, spiv - rr, scx + rr, spiv + rr), fill=(*c, 255))
        bd.ellipse((scx - cap_r, spiv - cap_r, scx + cap_r, spiv + cap_r), outline=(188, 210, 238, 220), width=max(2, scale // 2))
        # Subtle specular light catch at upper-left of pinion cap
        bd.ellipse((scx - 3 * scale, spiv - 3 * scale, scx - scale // 2, spiv - scale // 2), fill=(240, 248, 255, 210))

        img = Image.alpha_composite(shadow_layer, blade_img)
        return img.resize((w_1x, h_1x), Image.Resampling.LANCZOS), piv_1x

    hour_hand = make_nautical_hand(30, 140, 124)
    minute_hand = make_nautical_hand(26, 192, 176)

    # 4x-supersampled slim blued-steel sweeping seconds hand with sharp faceted luminous triangle pointer
    w_s, h_s, piv_s = 22, 236, 186
    sw, sh = w_s * scale, h_s * scale
    scx, spiv = sw // 2, piv_s * scale

    sec_shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    ssd = ImageDraw.Draw(sec_shadow)
    ssd.line((scx + 3 * scale // 2, 10 * scale, scx + 3 * scale // 2, sh - 10 * scale), fill=(10, 22, 44, 105), width=2 * scale)
    ty0, ty1 = 18 * scale, 36 * scale
    ssd.polygon(
        [(scx + 3 * scale // 2, ty0 + 2 * scale), (scx - 5 * scale + 3 * scale // 2, ty1 + 2 * scale), (scx + 5 * scale + 3 * scale // 2, ty1 + 2 * scale)],
        fill=(10, 22, 44, 115),
    )
    sec_shadow = sec_shadow.filter(ImageFilter.GaussianBlur(radius=1.6 * scale))

    sec_blade = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sec_blade)
    # Tapered needle shaft (deep sapphire-navy with fine metallic highlight on left side)
    sd.polygon([(scx, 4 * scale), (scx - scale, spiv), (scx - int(1.5 * scale), sh - 9 * scale), (scx, sh - 7 * scale), (scx + int(1.5 * scale), sh - 9 * scale), (scx + scale, spiv)], fill=(14, 34, 68, 255))
    sd.line((scx - scale // 2, 6 * scale, scx - scale // 2, sh - 10 * scale), fill=(96, 138, 196, 210), width=max(1, scale // 2))
    # Faceted luminous arrow/triangle pointer near tip
    sd.polygon([(scx, ty0), (scx - 5 * scale, ty1), (scx + 5 * scale, ty1)], fill=(14, 34, 68, 255), outline=(86, 124, 178, 215))
    sd.polygon([(scx, ty0 + 4 * scale), (scx - 3 * scale, ty1 - 2 * scale), (scx + 3 * scale, ty1 - 2 * scale)], fill=(248, 252, 255, 255))
    # Domed polished rhodium/navy center rivet cap
    riv_r = 5 * scale
    for rr in range(riv_r, 0, -1):
        t = rr / float(riv_r)
        c = _blend_rgb((240, 246, 255), (22, 48, 92), t ** 0.9)
        sd.ellipse((scx - rr, spiv - rr, scx + rr, spiv + rr), fill=(*c, 255))
    sd.ellipse((scx - riv_r, spiv - riv_r, scx + riv_r, spiv + riv_r), outline=(14, 32, 64, 240), width=max(2, scale // 2))

    sec = Image.alpha_composite(sec_shadow, sec_blade)
    second_hand = (sec.resize((w_s, h_s), Image.Resampling.LANCZOS), piv_s)

    return hour_hand, minute_hand, second_hand


def _build_vintage_moonphase_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build 'VWAR Vintage Lunar': Pearl-white wave-guilloche GMT dial + 4-phase celestial window at 6 o'clock."""
    accent = _parse_hex_color(spec.accent_color)
    navy_ink = (18, 41, 75)
    slate_ink = (62, 82, 112)
    white_ink = (246, 250, 255)
    ice_accent = accent if accent[2] > 140 else (96, 178, 248)

    cx, cy = width // 2, height // 2
    scale = 2
    sw, sh = width * scale, height * scale
    scx = sw // 2

    # 1. Load photorealistic pearl-white horizontal wave-guilloche GMT dial in 2x HD (or custom user image)
    if spec.bg_image_bytes:
        base_1x = _render_base_canvas(spec, width, height, scrim_alpha=110)
        bg_hi = base_1x.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
    else:
        chassis = _load_asset_image("vintage_lunar/white_wave_chassis.png", "RGB")
        if chassis.size != (sw, sh):
            chassis = chassis.resize((sw, sh), Image.Resampling.LANCZOS)
        bg_hi = chassis.convert("RGBA")

    overlay = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    brand_font = _load_horological_font(28, black=True)
    tiny_font = _load_horological_font(15, black=True)
    micro_font = _load_horological_font(14, black=True)

    # Brand engraving under 12 o'clock (matching reference layout)
    title_txt = (spec.label.strip() or "VWAR TREX 3").upper()[:16]
    odraw.text((scx, 282), title_txt, fill=(*navy_ink, 245), font=brand_font, anchor="mm")

    # Recessed silver-beveled Day-of-Week window directly beneath brand (center x=233, y=172 -> 2x: 466, 344)
    if spec.show_date:
        odraw.rounded_rectangle((406, 320, 526, 368), radius=8, fill=(250, 252, 255, 245), outline=(146, 162, 184, 235), width=3)
        odraw.rounded_rectangle((410, 324, 522, 364), radius=6, outline=(*navy_ink, 95), width=1)

    # Left Navy Subdial markings (center 132, 233 -> 2x: 264, 466): BPM (top) + PASOS (bottom)
    if spec.show_heart_rate:
        odraw.text((264, 386), "BPM", fill=(182, 206, 238, 225), font=micro_font, anchor="mm")
    if spec.show_steps:
        odraw.line((204, 458, 324, 458), fill=(150, 182, 224, 115), width=2)
        odraw.text((264, 530), "PASOS", fill=(182, 206, 238, 225), font=micro_font, anchor="mm")

    # Right Navy Subdial markings (center 333, 233 -> 2x: 666, 466): Weather/°C (top) + BAT % (bottom)
    if spec.show_weather:
        odraw.text((720, 424), "°C", fill=(188, 214, 245, 235), font=tiny_font, anchor="mm")
    if spec.show_battery:
        odraw.line((606, 458, 726, 458), fill=(150, 182, 224, 115), width=2)
        odraw.text((706, 494), "%", fill=(188, 214, 245, 235), font=tiny_font, anchor="mm")
        odraw.text((666, 530), "BAT", fill=(182, 206, 238, 225), font=micro_font, anchor="mm")

    # Subtle silver-framed beveled rim around 6 o'clock scalloped celestial aperture (166, 260, 136x68 -> 2x: 332, 520, 272x136)
    ap_x, ap_y, ap_w, ap_h = 166, 260, 136, 68
    ap_cx, ap_cy = (ap_x + ap_w // 2) * scale, ap_y * scale
    ap_r = (ap_w * scale) // 2 - 4
    odraw.arc((ap_cx - ap_r - 2, ap_cy + 2, ap_cx + ap_r + 2, ap_cy + 6 + ap_r * 2), start=180, end=360, fill=(138, 154, 178, 230), width=5)

    # Crisp date readout below the 6 o'clock celestial aperture (cleanly above the 6 o'clock silver baton)
    if spec.show_date:
        odraw.text((scx, 668), "DIA", fill=(*slate_ink, 235), font=tiny_font, anchor="mm")

    bg_hi.alpha_composite(overlay)
    background = bg_hi.resize((width, height), Image.Resampling.LANCZOS).convert("RGB")

    # 2. High-res 4-phase celestial window at 6 o'clock (166, 266, 136x68 ARGB6666 = 27,744 B < 64 KB)
    day_plate, twilight_plate, night_plate = _render_vintage_celestial_plates(ap_w, ap_h)
    _paste_frame(background, night_plate if spec.enable_day_night else day_plate, ap_x, ap_y, black_is_transparent=True)

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    if spec.enable_day_night:
        tens_frames, ones_frames = _build_4phase_24h_layers(day_plate, twilight_plate)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_TENS_DIGITS,
                x=ap_x,
                y=ap_y,
                frames=tens_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_ONES_DIGITS,
                x=ap_x,
                y=ap_y,
                frames=ones_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )

    # Anti-aliased ARGB6666 digits: bright white for navy subdials, deep navy for pearl-white date
    sub_digits = _render_alpha_digit_pool(DIGIT_GLYPH_CHARS, 12, 18, white_ink, bold=True, font_scale=0.86)
    date_digits = _render_alpha_digit_pool(DIGIT_GLYPH_CHARS, 14, 20, navy_ink, bold=True, font_scale=0.88)

    if spec.show_date:
        blocks.append(
            _BlockInput(
                type_id=BLOCK_DAYS_OF_WEEK,
                x=204,
                y=162,
                frames=_render_days_of_week(58, 20, navy_ink, bg_pill=None, use_alpha=True),
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_DAY_DIGITS,
                x=220,
                y=342,
                frames=date_digits,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
    if spec.show_steps:
        blocks.append(
            _BlockInput(
                type_id=BLOCK_STEPS_IMAGES,
                x=80,
                y=181,
                frames=_render_vintage_steps_gauge(104, ice_accent),
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_STEPS_DIGITS,
                x=104,
                y=238,
                frames=sub_digits,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
    if spec.show_heart_rate:
        blocks.append(
            _BlockInput(
                type_id=BLOCK_PULSE_IMAGES,
                x=104,
                y=204,
                frames=_render_pulse_icons(18, use_alpha=True),
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_PULSE_DIGITS,
                x=124,
                y=204,
                frames=sub_digits,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
    if spec.show_weather:
        blocks.append(
            _BlockInput(
                type_id=BLOCK_WEATHER_IMAGES,
                x=292,
                y=198,
                frames=_render_weather_icons(26, 26, use_alpha=True),
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_TEMPERATURE_DIGITS,
                x=316,
                y=203,
                frames=sub_digits,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
    if spec.show_battery:
        blocks.append(
            _BlockInput(
                type_id=BLOCK_BATTERY_CHARGE_DIGITS,
                x=306,
                y=238,
                frames=sub_digits,
                black_is_transparent=True,
                use_alpha=True,
            )
        )

    # Hardware-rotated Nautical Deep-Navy Luminous Hands
    if spec.enable_hands:
        (h_img, h_piv), (m_img, m_piv), (s_img, s_piv) = _render_vintage_breguet_hands(navy_ink)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_HAND,
                x=cx,
                y=cy,
                frames=[h_img],
                black_is_transparent=True,
                arrow_full=h_img.height,
                arrow_center=h_piv,
                arrow_width=h_img.width,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_MINUTES_HAND,
                x=cx,
                y=cy,
                frames=[m_img],
                black_is_transparent=True,
                arrow_full=m_img.height,
                arrow_center=m_piv,
                arrow_width=m_img.width,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_SECONDS_HAND,
                x=cx,
                y=cy,
                frames=[s_img],
                black_is_transparent=True,
                arrow_full=s_img.height,
                arrow_center=s_piv,
                arrow_width=s_img.width,
                use_alpha=True,
            )
        )

    return blocks


def _build_tactical_chrono_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build the hybrid analog-digital rugged outdoor Tactical Chrono watchface."""
    bg_rgb = _parse_hex_color(spec.bg_color)
    accent = _parse_hex_color(spec.accent_color)
    secondary = _parse_hex_color(spec.secondary_accent)
    text_rgb = _parse_hex_color(spec.text_color)

    background = _render_base_canvas(spec, width, height, scrim_alpha=150)
    draw = ImageDraw.Draw(background)
    cx, cy = width // 2, height // 2
    _draw_precision_bezel(draw, cx, cy, 224, accent, secondary, text_rgb, compass_labels=True)

    # Rugged subdial rings (9 o'clock Steps, 3 o'clock Pulse, 6 o'clock Digital)
    sub_fill = _blend_rgb(bg_rgb, (20, 30, 46), 0.65)
    sub_rim = _blend_rgb(bg_rgb, secondary, 0.45)
    draw.ellipse((46, 182, 146, 282), fill=sub_fill, outline=sub_rim, width=2)
    draw.ellipse((320, 182, 420, 282), fill=sub_fill, outline=sub_rim, width=2)
    draw.rounded_rectangle((158, 320, 308, 362), radius=10, fill=sub_fill, outline=_blend_rgb(bg_rgb, accent, 0.5), width=2)
    draw.ellipse((cx - 82, cy - 82, cx + 82, cy + 82), outline=(30, 41, 59), width=1)

    micro_font = _load_font(11, bold=True)
    colon_font = _load_font(28, bold=True)
    draw.text((96, 198), "STEPS", fill=secondary, font=micro_font, anchor="mm")
    draw.text((370, 198), "BPM", fill=(251, 113, 133), font=micro_font, anchor="mm")
    draw.text((cx, 340), ":", fill=accent, font=colon_font, anchor="mm")
    if spec.label:
        draw.text((cx, 414), spec.label.upper()[:16], fill=_blend_rgb(text_rgb, accent, 0.45), font=micro_font, anchor="mm")

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    if spec.enable_day_night:
        badge_font = _load_font(13, bold=True)
        day_badge = Image.new("RGB", (112, 26), (0, 0, 0))
        db = ImageDraw.Draw(day_badge)
        db.rounded_rectangle((1, 1, 110, 24), radius=8, fill=(45, 32, 12), outline=accent, width=1)
        db.text((56, 13), "DAY · AM", fill=accent, font=badge_font, anchor="mm")

        night_badge = Image.new("RGB", (112, 26), (0, 0, 0))
        nb = ImageDraw.Draw(night_badge)
        nb.rounded_rectangle((1, 1, 110, 24), radius=8, fill=(14, 26, 48), outline=secondary, width=1)
        nb.text((56, 13), "NIGHT · PM", fill=secondary, font=badge_font, anchor="mm")
        blocks.append(
            _BlockInput(
                type_id=BLOCK_AM_PM_TEXT,
                x=176,
                y=72,
                frames=[day_badge, night_badge, day_badge, night_badge],
                black_is_transparent=True,
                use_alpha=False,
            )
        )

    if spec.enable_animation:
        radar_frames = _render_radar_animation(156, accent, secondary, frame_count=12)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_ANIMATION,
                x=(cx - 78) & ~1,
                y=cy - 78,
                frames=radar_frames,
                black_is_transparent=True,
                animation_speed=max(60, spec.animation_speed_ms),
                use_alpha=False,
            )
        )

    # Deduplicated 6 o'clock digital readout (57..60)
    sub_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 24, 34, text_rgb, bold=True, font_scale=0.84)
    for blk_id, x_pos in (
        (BLOCK_HOURS_TENS_DIGITS, 174),
        (BLOCK_HOURS_ONES_DIGITS, 200),
        (BLOCK_MINUTES_TENS_DIGITS, 242),
        (BLOCK_MINUTES_ONES_DIGITS, 268),
    ):
        blocks.append(_BlockInput(type_id=blk_id, x=x_pos, y=324, frames=sub_digits, black_is_transparent=True, use_alpha=False))

    # Deduplicated compact telemetry digits
    small_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 14, 20, text_rgb, bold=True, font_scale=0.84)

    if spec.show_bluetooth:
        blocks.append(_BlockInput(type_id=BLOCK_CONNECTION_IMAGES, x=146, y=74, frames=_render_connection_icons(22, secondary), black_is_transparent=True, use_alpha=False))
    if spec.show_battery:
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_IMAGES, x=296, y=76, frames=_render_battery_icons(32, 18, accent, text_rgb), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=212, y=106, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=148, y=100, frames=_render_weather_icons(32, 32), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=270, y=106, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_IMAGES, x=84, y=210, frames=_render_steps_icons(24, accent, secondary), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=60, y=240, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_heart_rate:
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_IMAGES, x=358, y=210, frames=_render_pulse_icons(24), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_DIGITS, x=348, y=240, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_date:
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=142, y=372, frames=_render_days_of_week(54, 20, accent, bg_pill=sub_fill), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=202, y=372, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_calories:
        blocks.append(_BlockInput(type_id=BLOCK_CALORIES_DIGITS, x=258, y=372, frames=small_digits, black_is_transparent=True, use_alpha=False))

    if spec.enable_hands:
        hands = _render_tactical_hands(accent, text_rgb, secondary)
        for blk_id, (hand_img, pivot_y) in zip((BLOCK_HOURS_HAND, BLOCK_MINUTES_HAND, BLOCK_SECONDS_HAND), hands):
            blocks.append(
                _BlockInput(
                    type_id=blk_id,
                    x=cx,
                    y=cy,
                    frames=[hand_img],
                    black_is_transparent=True,
                    arrow_full=hand_img.height,
                    arrow_center=pivot_y,
                    arrow_width=hand_img.width,
                    use_alpha=True,
                )
            )
    return blocks


def _build_cyber_telemetry_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build the high-contrast Cyber Telemetry HUD watchface with ECG wave and km readout."""
    bg_rgb = _parse_hex_color(spec.bg_color)
    accent = _parse_hex_color(spec.accent_color)
    secondary = _parse_hex_color(spec.secondary_accent)
    text_rgb = _parse_hex_color(spec.text_color)

    background = _render_base_canvas(spec, width, height, scrim_alpha=165)
    draw = ImageDraw.Draw(background)
    cx, cy = width // 2, height // 2
    _draw_precision_bezel(draw, cx, cy, 224, accent, secondary, text_rgb)

    # HUD avionics brackets & segmented telemetry frames
    hud_box = _blend_rgb(bg_rgb, (16, 26, 48), 0.7)
    draw.arc((18, 18, width - 18, height - 18), start=210, end=330, fill=accent, width=3)
    draw.arc((18, 18, width - 18, height - 18), start=30, end=150, fill=secondary, width=3)
    draw.rounded_rectangle((96, 240, 370, 298), radius=10, fill=hud_box, outline=_blend_rgb(bg_rgb, accent, 0.55), width=1)
    draw.rounded_rectangle((68, 306, 226, 344), radius=8, fill=hud_box, outline=_blend_rgb(bg_rgb, secondary, 0.45), width=1)
    draw.rounded_rectangle((240, 306, 398, 344), radius=8, fill=hud_box, outline=_blend_rgb(bg_rgb, accent, 0.45), width=1)
    draw.rounded_rectangle((96, 352, 370, 390), radius=8, fill=hud_box, outline=(45, 58, 84), width=1)

    colon_font = _load_font(58, bold=True)
    micro_font = _load_font(11, bold=True)
    draw.text((cx, 152), ":", fill=accent, font=colon_font, anchor="mm")
    draw.text((168, 379), "KM", fill=accent, font=micro_font, anchor="mm")
    draw.text((266, 379), "KCAL", fill=secondary, font=micro_font, anchor="mm")
    draw.text((346, 379), "%", fill=accent, font=micro_font, anchor="mm")
    if spec.label:
        draw.text((cx, 414), spec.label.upper()[:18], fill=_blend_rgb(text_rgb, accent, 0.4), font=micro_font, anchor="mm")

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    if spec.enable_day_night:
        hdr_font = _load_font(13, bold=True)
        am_bar = Image.new("RGB", (212, 30), (0, 0, 0))
        ad = ImageDraw.Draw(am_bar)
        ad.rounded_rectangle((1, 1, 210, 28), radius=8, fill=(10, 34, 52), outline=accent, width=1)
        ad.text((106, 15), "SOLAR HUD // AM", fill=accent, font=hdr_font, anchor="mm")

        pm_bar = Image.new("RGB", (212, 30), (0, 0, 0))
        pd = ImageDraw.Draw(pm_bar)
        pd.rounded_rectangle((1, 1, 210, 28), radius=8, fill=(28, 14, 48), outline=secondary, width=1)
        pd.text((106, 15), "NIGHT OPS // PM", fill=secondary, font=hdr_font, anchor="mm")
        blocks.append(
            _BlockInput(
                type_id=BLOCK_AM_PM_TEXT,
                x=126,
                y=56,
                frames=[am_bar, pm_bar, am_bar, pm_bar],
                black_is_transparent=True,
                use_alpha=False,
            )
        )

    if spec.enable_animation:
        ecg_frames = _render_ecg_animation(260, 52, accent, secondary, frame_count=12)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_ANIMATION,
                x=102,
                y=243,
                frames=ecg_frames,
                black_is_transparent=True,
                animation_speed=max(60, min(140, spec.animation_speed_ms)),
                use_alpha=False,
            )
        )

    # Bold HUD split time digits (deduplicated)
    big_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 48, 76, text_rgb, bold=True, font_scale=0.88, outline=_blend_rgb(bg_rgb, accent, 0.35))
    for blk_id, x_pos in (
        (BLOCK_HOURS_TENS_DIGITS, 120),
        (BLOCK_HOURS_ONES_DIGITS, 170),
        (BLOCK_MINUTES_TENS_DIGITS, 248),
        (BLOCK_MINUTES_ONES_DIGITS, 298),
    ):
        blocks.append(_BlockInput(type_id=blk_id, x=x_pos, y=114, frames=big_digits, black_is_transparent=True, use_alpha=False))

    small_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 14, 22, text_rgb, bold=True, font_scale=0.84)
    km_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 14, 22, accent, bold=True, font_scale=0.84)

    if spec.show_date:
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=106, y=202, frames=_render_days_of_week(58, 22, accent, bg_pill=hud_box), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=170, y=202, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=210, y=197, frames=_render_weather_icons(32, 32), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=246, y=202, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_battery:
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_IMAGES, x=298, y=204, frames=_render_battery_icons(32, 18, accent, text_rgb), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=296, y=358, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_bluetooth:
        blocks.append(_BlockInput(type_id=BLOCK_CONNECTION_IMAGES, x=338, y=202, frames=_render_connection_icons(22, secondary), black_is_transparent=True, use_alpha=False))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_IMAGES, x=78, y=312, frames=_render_steps_icons(26, accent, secondary), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=112, y=314, frames=small_digits, black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_KILOMETRES_DIGITS, x=110, y=358, frames=km_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_heart_rate:
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_IMAGES, x=254, y=313, frames=_render_pulse_icons(24), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_DIGITS, x=286, y=314, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_calories:
        blocks.append(_BlockInput(type_id=BLOCK_CALORIES_DIGITS, x=204, y=358, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.enable_hands:
        sec_img, sec_pivot = _render_orbital_seconds_hand(accent, secondary)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_SECONDS_HAND,
                x=cx,
                y=cy,
                frames=[sec_img],
                black_is_transparent=True,
                arrow_full=sec_img.height,
                arrow_center=sec_pivot,
                arrow_width=sec_img.width,
                use_alpha=True,
            )
        )
    return blocks


def _render_solar_cycle_wheel(diameter: int = 216) -> tuple[Image.Image, int]:
    """Render a 4-phase celestial wheel (Dawn → Sun/Day → Sunset → Night) for DM58 SecondsHand (3)."""
    scale = 2
    size = diameter * scale
    cx = cy = size // 2
    radius = (size // 2) - 4

    # Angular 4-quadrant sky palette: 0=Top(Day), 90=Right(Sunset), 180=Bottom(Night), 270=Left(Dawn)
    stops = (
        (0.0, (24, 148, 242), (125, 211, 252)),     # Noon / Day (azure -> sky)
        (90.0, (234, 88, 12), (190, 24, 93)),       # Sunset (orange -> magenta)
        (180.0, (7, 11, 30), (20, 32, 68)),         # Night (midnight -> indigo)
        (270.0, (251, 113, 133), (253, 224, 71)),   # Dawn (rose -> gold)
        (360.0, (24, 148, 242), (125, 211, 252)),
    )

    def sample_sky(deg: float, radial: float) -> RGB:
        d = deg % 360.0
        for idx in range(len(stops) - 1):
            a0, outer0, inner0 = stops[idx]
            a1, outer1, inner1 = stops[idx + 1]
            if a0 <= d <= a1:
                t = (d - a0) / max(1.0, a1 - a0)
                outer = _blend_rgb(outer0, outer1, t)
                inner = _blend_rgb(inner0, inner1, t)
                return _blend_rgb(inner, outer, min(1.0, max(0.0, radial)))
        return (24, 148, 242)

    wheel = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = wheel.load()
    r_sq = radius * radius
    edge_sq = (radius - 3) * (radius - 3)
    for y in range(size):
        dy = y - cy
        dy_sq = dy * dy
        for x in range(size):
            dx = x - cx
            dist_sq = dx * dx + dy_sq
            if dist_sq > r_sq:
                continue
            dist = math.sqrt(dist_sq)
            deg = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0
            col = sample_sky(deg, dist / radius)
            if dist_sq >= edge_sq:
                col = _blend_rgb(col, (248, 250, 252), 0.35)
            px[x, y] = (col[0], col[1], col[2], 255)

    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 1) Top (Day / Sun)
    sun_x, sun_y = cx, cy - int(radius * 0.56)
    for r_glow, alpha in ((44, 70), (32, 130)):
        draw.ellipse((sun_x - r_glow, sun_y - r_glow, sun_x + r_glow, sun_y + r_glow), fill=(254, 240, 138, alpha))
    for i in range(12):
        ang = math.radians(i * 30.0)
        x0 = sun_x + int(math.cos(ang) * 26)
        y0 = sun_y + int(math.sin(ang) * 26)
        x1 = sun_x + int(math.cos(ang) * 38)
        y1 = sun_y + int(math.sin(ang) * 38)
        draw.line((x0, y0, x1, y1), fill=(253, 224, 71, 220), width=4)
    draw.ellipse((sun_x - 22, sun_y - 22, sun_x + 22, sun_y + 22), fill=(254, 249, 195, 255))
    # Fluffy day clouds
    for clx, cly in ((cx - 64, cy - 88), (cx + 58, cy - 76)):
        draw.ellipse((clx - 22, cly - 10, clx + 22, cly + 10), fill=(255, 255, 255, 200))
        draw.ellipse((clx - 10, cly - 18, clx + 14, cly + 4), fill=(255, 255, 255, 215))

    # 2) Right (Sunset)
    set_x, set_y = cx + int(radius * 0.56), cy
    draw.ellipse((set_x - 34, set_y - 34, set_x + 34, set_y + 34), fill=(251, 146, 60, 115))
    draw.ellipse((set_x - 20, set_y - 20, set_x + 20, set_y + 20), fill=(249, 115, 22, 255))
    draw.ellipse((set_x - 12, set_y - 12, set_x + 12, set_y + 12), fill=(254, 215, 170, 235))
    draw.rectangle((set_x - 36, set_y + 8, set_x + 36, set_y + 14), fill=(190, 24, 93, 185))

    # 3) Bottom (Night / Crescent Moon + Stars)
    moon_x, moon_y = cx, cy + int(radius * 0.56)
    draw.ellipse((moon_x - 32, moon_y - 32, moon_x + 32, moon_y + 32), fill=(186, 230, 253, 70))
    for sx, sy, sr in (
        (cx - 58, cy + 82, 4),
        (cx - 34, cy + 122, 3),
        (cx + 46, cy + 92, 4),
        (cx + 68, cy + 56, 3),
        (cx - 72, cy + 44, 3),
        (cx + 28, cy + 132, 3),
    ):
        draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(248, 250, 252, 235))

    # 4) Left (Dawn / Rising Sun)
    dawn_x, dawn_y = cx - int(radius * 0.56), cy
    draw.ellipse((dawn_x - 34, dawn_y - 34, dawn_x + 34, dawn_y + 34), fill=(253, 224, 71, 100))
    draw.ellipse((dawn_x - 20, dawn_y - 20, dawn_x + 20, dawn_y + 20), fill=(253, 186, 116, 255))
    draw.ellipse((dawn_x - 11, dawn_y - 11, dawn_x + 11, dawn_y + 11), fill=(254, 249, 195, 245))
    draw.ellipse((dawn_x - 36, dawn_y + 10, dawn_x + 24, dawn_y + 24), fill=(251, 113, 133, 170))

    # Center horology pivot hub
    draw.ellipse((cx - 26, cy - 26, cx + 26, cy + 26), fill=(15, 23, 42, 245), outline=(245, 158, 11, 255), width=4)
    draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=(248, 250, 252, 255))

    wheel.alpha_composite(overlay)
    moon_cut = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    m_draw = ImageDraw.Draw(moon_cut)
    m_draw.ellipse((moon_x - 20, moon_y - 20, moon_x + 20, moon_y + 20), fill=(241, 245, 249, 255))
    m_draw.ellipse((moon_x - 10, moon_y - 24, moon_x + 26, moon_y + 12), fill=(0, 0, 0, 0))
    wheel.alpha_composite(moon_cut)

    final_img = wheel.resize((diameter, diameter), Image.Resampling.LANCZOS)
    return final_img, diameter // 2


def _build_solar_cycle_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build native DM58 watchface with hardware-rotating Dawn→Day→Sunset→Night celestial wheel."""
    bg_rgb = _parse_hex_color(spec.bg_color)
    accent = _parse_hex_color(spec.accent_color)
    secondary = _parse_hex_color(spec.secondary_accent)
    text_rgb = _parse_hex_color(spec.text_color)
    cx = width // 2
    wheel_cy = 146

    if spec.bg_image_bytes:
        background = _load_custom_background(spec.bg_image_bytes, width, height)
    else:
        background = Image.new("RGB", (width, height), bg_rgb)
        bg_draw = ImageDraw.Draw(background)
        for step_r in range(width // 2, 40, -14):
            t = 1.0 - (step_r / (width / 2))
            ring_col = _blend_rgb(bg_rgb, secondary, 0.14 * t)
            bg_draw.ellipse((cx - step_r, height // 2 - step_r, cx + step_r, height // 2 + step_r), fill=ring_col)

    draw = ImageDraw.Draw(background)
    # Outer bezel ticks
    for deg in range(0, 360, 6):
        rad = math.radians(deg - 90)
        is_major = deg % 30 == 0
        r_out = min(width, height) // 2 - 4
        r_in = r_out - (12 if is_major else 5)
        col = accent if (deg % 90 == 0) else _blend_rgb(bg_rgb, text_rgb, 0.45 if is_major else 0.2)
        draw.line(
            (cx + int(math.cos(rad) * r_in), height // 2 + int(math.sin(rad) * r_in), cx + int(math.cos(rad) * r_out), height // 2 + int(math.sin(rad) * r_out)),
            fill=col,
            width=2 if is_major else 1,
        )

    # Recessed celestial porthole frame at (233, 146), radius 112 (wheel is 216x216 -> r=108)
    draw.ellipse((cx - 114, wheel_cy - 114, cx + 114, wheel_cy + 114), fill=(5, 9, 20), outline=_blend_rgb(bg_rgb, accent, 0.75), width=3)
    draw.ellipse((cx - 110, wheel_cy - 110, cx + 110, wheel_cy + 110), outline=_blend_rgb(bg_rgb, secondary, 0.55), width=1)
    # Top pointer triangle showing active phase of the rotating sky wheel
    draw.polygon([(cx, wheel_cy - 108), (cx - 8, wheel_cy - 120), (cx + 8, wheel_cy - 120)], fill=accent)

    # Time colon between 57/58 and 59/60 at y=264..328
    draw.rounded_rectangle((cx - 5, 278, cx + 5, 290), radius=3, fill=accent)
    draw.rounded_rectangle((cx - 5, 304, cx + 5, 316), radius=3, fill=accent)

    # Telemetry card backgrounds
    card_fill = _blend_rgb(bg_rgb, (20, 34, 56), 0.55)
    card_border = _blend_rgb(bg_rgb, secondary, 0.4)
    draw.rounded_rectangle((74, 368, 224, 404), radius=10, fill=card_fill, outline=card_border, width=1)
    draw.rounded_rectangle((240, 368, 392, 404), radius=10, fill=card_fill, outline=card_border, width=1)

    label_font = _load_font(13, bold=True)
    draw.text((cx, 424), spec.label[:20], fill=_blend_rgb(text_rgb, secondary, 0.45), font=label_font, anchor="mm")

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]

    # Hardware-rotated 4-phase celestial wheel (Dawn -> Day -> Sunset -> Night)
    wheel_img, wheel_pivot = _render_solar_cycle_wheel(216)
    blocks.append(
        _BlockInput(
            type_id=BLOCK_SECONDS_HAND,
            x=cx,
            y=wheel_cy,
            frames=[wheel_img],
            black_is_transparent=True,
            arrow_full=wheel_img.height,
            arrow_center=wheel_pivot,
            arrow_width=wheel_img.width,
            use_alpha=True,
        )
    )

    big_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 44, 64, text_rgb, bold=True, font_scale=0.88, outline=(10, 18, 34))
    for blk_id, bx in (
        (BLOCK_HOURS_TENS_DIGITS, 130),
        (BLOCK_HOURS_ONES_DIGITS, 178),
        (BLOCK_MINUTES_TENS_DIGITS, 244),
        (BLOCK_MINUTES_ONES_DIGITS, 292),
    ):
        blocks.append(_BlockInput(type_id=blk_id, x=bx, y=264, frames=big_digits, black_is_transparent=True, use_alpha=False))

    small_digits = _render_digit_pool(DIGIT_GLYPH_CHARS, 16, 22, text_rgb, bold=True, font_scale=0.85)
    if spec.show_bluetooth:
        blocks.append(_BlockInput(type_id=BLOCK_CONNECTION_IMAGES, x=156, y=10, frames=_render_connection_icons(20, secondary), black_is_transparent=True, use_alpha=False))
    if spec.show_battery:
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_IMAGES, x=188, y=12, frames=_render_battery_icons(32, 16, accent, text_rgb), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=228, y=10, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_date:
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=122, y=336, frames=_render_days_of_week(62, 22, accent), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=190, y=336, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=258, y=332, frames=_render_weather_icons(30, 30), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=294, y=336, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_IMAGES, x=86, y=373, frames=_render_steps_icons(26, accent, secondary), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=120, y=375, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_heart_rate:
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_IMAGES, x=254, y=374, frames=_render_pulse_icons(24), black_is_transparent=True, use_alpha=False))
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_DIGITS, x=286, y=375, frames=small_digits, black_is_transparent=True, use_alpha=False))
    if spec.show_calories:
        blocks.append(_BlockInput(type_id=BLOCK_CALORIES_DIGITS, x=336, y=375, frames=small_digits, black_is_transparent=True, use_alpha=False))

    return blocks


def _load_sketch_font(size: int, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/Courier_New_Bold.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/Andale_Mono.ttf",
        )
        if mono
        else (
            "/usr/share/fonts/truetype/msttcorefonts/Comic_Sans_MS_Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        )
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return _load_horological_font(size, black=True)


def _render_sketch_digit_pool(
    chars: str,
    width: int,
    height: int,
    color: RGB,
    glow: RGB | None = None,
    font_scale: float = 0.84,
) -> list[Image.Image]:
    """Render 2x-supersampled ARGB6666 hand-marker numerals with subtle chalk glow for Dev Terminal Sketch."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    font = _load_sketch_font(int(sh * font_scale), mono=False)
    frames: list[Image.Image] = []
    for ch in chars:
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        if glow is not None:
            g_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            gd = ImageDraw.Draw(g_layer)
            gd.text((sw // 2, sh // 2), ch, fill=(*glow, 115), font=font, anchor="mm")
            g_layer = g_layer.filter(ImageFilter.GaussianBlur(radius=2.5))
            canvas.alpha_composite(g_layer)
        d = ImageDraw.Draw(canvas)
        d.text((sw // 2, sh // 2), ch, fill=(*color, 255), font=font, anchor="mm")
        frames.append(canvas.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_sketch_weekdays(width: int = 162, height: int = 34, color: RGB = (255, 110, 56)) -> list[Image.Image]:
    """Render 14 ARGB6666 hand-marker Spanish weekday frames for DM58 DaysOfWeek (15)."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    font = _load_sketch_font(int(sh * 0.72), mono=False)
    labels = ("Domingo", "Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado")
    week_frames: list[Image.Image] = []
    for lbl in labels:
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        g_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(g_layer).text((sw // 2, sh // 2), lbl, fill=(*color, 120), font=font, anchor="mm")
        g_layer = g_layer.filter(ImageFilter.GaussianBlur(radius=2.5))
        canvas.alpha_composite(g_layer)
        ImageDraw.Draw(canvas).text((sw // 2, sh // 2), lbl, fill=(*color, 255), font=font, anchor="mm")
        week_frames.append(canvas.resize((width, height), Image.Resampling.LANCZOS))
    return week_frames + week_frames


_DEV_TERMINAL_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "dev_terminal"


def _load_dev_terminal_digit_pool(
    prefix: str,
    width: int,
    height: int,
    tint: RGB | None = None,
) -> list[Image.Image]:
    """Load original 2_mark_18 hand-brushed chalk numerals (t_* or p_*) in crisp ARGB6666."""
    width += width % 2
    fallback_color = tint or (248, 250, 244)
    if not (_DEV_TERMINAL_ASSETS_DIR / f"{prefix}_0.png").exists():
        return _render_sketch_digit_pool(DIGIT_GLYPH_CHARS, width, height, fallback_color, font_scale=0.86)

    scale = 2
    sw, sh = width * scale, height * scale
    fallback_font = _load_sketch_font(int(sh * 0.78), mono=False)
    frames: list[Image.Image] = []
    for ch in DIGIT_GLYPH_CHARS:
        sprite_path: Path | None = None
        if ch.isdigit():
            sprite_path = _DEV_TERMINAL_ASSETS_DIR / f"{prefix}_{ch}.png"
        elif ch == ".":
            cand = _DEV_TERMINAL_ASSETS_DIR / "k_dot.png"
            if cand.exists():
                sprite_path = cand
        elif ch == ":":
            cand = _DEV_TERMINAL_ASSETS_DIR / "t_colon.png"
            if cand.exists():
                sprite_path = cand

        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        if sprite_path is not None and sprite_path.exists():
            raw = Image.open(sprite_path).convert("RGBA")
            # Fit inside target box with balanced padding while preserving original chalk aspect ratio
            if ch == ".":
                bbox = raw.getbbox()
                if bbox:
                    raw = raw.crop(bbox)
                dot_h = max(6, int(sh * 0.24))
                dot_w = max(6, int(raw.width * (dot_h / max(1, raw.height))))
                resized = raw.resize((dot_w, dot_h), Image.Resampling.LANCZOS)
                px = (sw - dot_w) // 2
                py = sh - dot_h - max(4, int(sh * 0.08))
            else:
                bbox = raw.getbbox()
                if bbox:
                    raw = raw.crop(bbox)
                pad_x = max(2, int(sw * 0.06))
                pad_y = max(2, int(sh * 0.06))
                max_w = max(4, sw - 2 * pad_x)
                max_h = max(4, sh - 2 * pad_y)
                ratio = min(max_w / max(1, raw.width), max_h / max(1, raw.height))
                nw = max(2, int(round(raw.width * ratio)))
                nh = max(2, int(round(raw.height * ratio)))
                resized = raw.resize((nw, nh), Image.Resampling.LANCZOS)
                px = (sw - nw) // 2
                py = (sh - nh) // 2
            if tint is not None:
                _, _, _, alpha = resized.split()
                tinted = Image.new("RGBA", resized.size, (*tint, 255))
                tinted.putalpha(alpha)
                resized = tinted
            canvas.paste(resized, (px, py), resized)
        else:
            ImageDraw.Draw(canvas).text((sw // 2, sh // 2), ch, fill=(*fallback_color, 245), font=fallback_font, anchor="mm")

        frames.append(canvas.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_chalk_hourly_diagrams(width: int = 98, height: int = 64) -> list[Image.Image]:
    """Render 14 ARGB6666 frames for DM58 HoursOnesDigits (58): 10 distinct chalk math diagrams rotating every hour."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    cx, cy = sw // 2, sh // 2
    chalk_white: RGB = (246, 249, 242)
    chalk_yellow: RGB = (252, 224, 132)
    chalk_sky: RGB = (142, 212, 246)
    chalk_coral: RGB = (252, 165, 118)
    chalk_mint: RGB = (134, 232, 184)
    lbl_font = _load_sketch_font(19, mono=True)
    blank = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    frames: list[Image.Image] = []
    for ch in DIGIT_GLYPH_CHARS:
        if not ch.isdigit():
            frames.append(blank.copy())
            continue
        idx = int(ch)
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gl = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gd = ImageDraw.Draw(gl)
        d = ImageDraw.Draw(canvas)

        if idx == 0:
            # 0: Cartesian Parabola y = x^2
            d.line((28, sh - 24, sw - 24, sh - 24), fill=(*chalk_white, 210), width=3)
            d.line((cx, 12, cx, sh - 10), fill=(*chalk_white, 210), width=3)
            d.line([(cx - 7, 22), (cx, 12), (cx + 7, 22)], fill=(*chalk_white, 210), width=3)
            d.line([(sw - 34, sh - 30), (sw - 24, sh - 24), (sw - 34, sh - 18)], fill=(*chalk_white, 210), width=3)
            pts = [(cx + dx, sh - 24 - int(0.026 * dx * dx)) for dx in range(-54, 55, 4)]
            gd.line(pts, fill=(*chalk_yellow, 110), width=7)
            d.line(pts, fill=(*chalk_yellow, 245), width=4)
            d.text((sw - 42, 24), "x²", fill=(*chalk_yellow, 235), font=lbl_font, anchor="mm")
        elif idx == 1:
            # 1: Euler's Identity e^(iπ)+1=0 + unit circle
            gd.ellipse((cx - 42, cy - 38, cx + 42, cy + 46), outline=(*chalk_sky, 95), width=6)
            d.ellipse((cx - 42, cy - 38, cx + 42, cy + 46), outline=(*chalk_sky, 230), width=3)
            d.line((cx - 56, cy + 4, cx + 56, cy + 4), fill=(*chalk_white, 175), width=2)
            d.line((cx, cy - 48, cx, cy + 52), fill=(*chalk_white, 175), width=2)
            d.ellipse((cx - 48, cy - 2, cx - 36, cy + 10), fill=(*chalk_yellow, 250))
            d.text((cx, 18), "e^iπ+1=0", fill=(*chalk_white, 245), font=lbl_font, anchor="mm")
        elif idx == 2:
            # 2: Golden Ratio Fibonacci Spiral φ
            pts = []
            for step in range(48):
                ang = step * 0.24
                r = 3.2 * (1.175 ** (ang / 1.5))
                px = cx + int(math.cos(ang) * r)
                py = cy + 6 + int(math.sin(ang) * r * 0.85)
                if 14 <= px <= sw - 14 and 10 <= py <= sh - 10:
                    pts.append((px, py))
            if len(pts) >= 2:
                gd.line(pts, fill=(*chalk_yellow, 110), width=7)
                d.line(pts, fill=(*chalk_yellow, 245), width=4)
            d.rectangle((cx - 48, cy - 34, cx + 48, cy + 38), outline=(*chalk_white, 130), width=2)
            d.text((34, 24), "φ", fill=(*chalk_yellow, 245), font=lbl_font, anchor="mm")
        elif idx == 3:
            # 3: 3D Isometric Cube
            front = [(cx - 34, cy - 16), (cx + 16, cy - 16), (cx + 16, cy + 34), (cx - 34, cy + 34)]
            back = [(cx - 12, cy - 38), (cx + 38, cy - 38), (cx + 38, cy + 12), (cx - 12, cy + 12)]
            gd.polygon(front, outline=(*chalk_sky, 95), width=6)
            d.polygon(front, outline=(*chalk_sky, 245), width=3)
            d.polygon(back, outline=(*chalk_white, 165), width=2)
            for p1, p2 in zip(front, back):
                d.line((p1, p2), fill=(*chalk_sky, 230), width=3)
            d.text((sw - 28, sh - 20), "V=a³", fill=(*chalk_white, 220), font=lbl_font, anchor="mm")
        elif idx == 4:
            # 4: Dual Harmonic Waves sin(x) & cos(x)
            d.line((18, cy, sw - 18, cy), fill=(*chalk_white, 175), width=2)
            s_pts = [(x, cy - int(math.sin((x - 24) * 0.085) * 34)) for x in range(22, sw - 20, 4)]
            c_pts = [(x, cy - int(math.cos((x - 24) * 0.085) * 28)) for x in range(22, sw - 20, 4)]
            gd.line(s_pts, fill=(*chalk_mint, 105), width=7)
            d.line(s_pts, fill=(*chalk_mint, 245), width=4)
            d.line(c_pts, fill=(*chalk_yellow, 220), width=3)
            d.text((cx, 16), "sin/cos", fill=(*chalk_mint, 235), font=lbl_font, anchor="mm")
        elif idx == 5:
            # 5: Visual Pythagoras (right triangle + squares)
            tri = [(cx - 26, cy + 28), (cx + 28, cy + 28), (cx - 26, cy - 26)]
            gd.polygon(tri, outline=(*chalk_coral, 110), width=7)
            d.polygon(tri, outline=(*chalk_coral, 245), width=4)
            d.rectangle((cx - 26, cy + 14, cx - 12, cy + 28), outline=(*chalk_white, 220), width=2)
            d.rectangle((cx - 58, cy - 26, cx - 26, cy + 28), outline=(*chalk_yellow, 170), width=2)
            d.rectangle((cx - 26, cy + 28, cx + 28, cy + 52), outline=(*chalk_sky, 170), width=2)
            d.text((cx + 38, cy - 16), "c²", fill=(*chalk_coral, 245), font=lbl_font, anchor="mm")
        elif idx == 6:
            # 6: Bohr Atomic Orbitals
            for ang, col in ((0, chalk_sky), (60, chalk_yellow), (120, chalk_mint)):
                orb = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
                ImageDraw.Draw(orb).ellipse((cx - 56, cy - 20, cx + 56, cy + 20), outline=(*col, 235), width=3)
                orb = orb.rotate(ang, center=(cx, cy), resample=Image.Resampling.BICUBIC)
                canvas.alpha_composite(orb)
            gd.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), fill=(*chalk_coral, 140))
            d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=(*chalk_coral, 255))
            d.ellipse((cx + 46, cy - 6, cx + 56, cy + 4), fill=(*chalk_yellow, 255))
        elif idx == 7:
            # 7: Gaussian Bell Curve
            base_y = sh - 24
            d.line((18, base_y, sw - 18, base_y), fill=(*chalk_white, 210), width=3)
            pts = []
            for x in range(22, sw - 20, 4):
                z = (x - cx) / 28.0
                y = base_y - int(76 * math.exp(-0.5 * z * z))
                pts.append((x, y))
            for x, y in pts[::3]:
                if abs(x - cx) <= 28:
                    d.line((x, y + 3, x, base_y - 2), fill=(*chalk_sky, 120), width=2)
            gd.line(pts, fill=(*chalk_sky, 110), width=7)
            d.line(pts, fill=(*chalk_sky, 245), width=4)
            d.text((sw - 34, 24), "σ", fill=(*chalk_white, 235), font=lbl_font, anchor="mm")
        elif idx == 8:
            # 8: Optical Prism + Pastel Chalk Spectrum
            prism = [(cx - 4, cy - 38), (cx - 42, cy + 32), (cx + 34, cy + 32)]
            gd.polygon(prism, outline=(*chalk_white, 100), width=6)
            d.polygon(prism, outline=(*chalk_white, 245), width=3)
            d.line((16, cy + 10, cx - 22, cy - 2), fill=(*chalk_white, 235), width=4)
            for k, col in enumerate((chalk_coral, chalk_yellow, chalk_mint, chalk_sky)):
                d.line((cx + 12, cy - 4 + k * 5, sw - 16, cy - 16 + k * 14), fill=(*col, 240), width=3)
        else:
            # 9: Kepler Elliptical Orbit / Ringed Planet
            gd.ellipse((cx - 64, cy - 26, cx + 64, cy + 26), outline=(*chalk_white, 90), width=6)
            d.ellipse((cx - 64, cy - 26, cx + 64, cy + 26), outline=(*chalk_white, 210), width=3)
            d.ellipse((cx - 24, cy - 16, cx + 8, cy + 16), fill=(*chalk_yellow, 235), outline=(*chalk_coral, 240), width=2)
            d.ellipse((cx + 46, cy - 12, cx + 60, cy + 2), fill=(*chalk_sky, 250))
            for sx, sy in ((30, 22), (sw - 32, 20), (34, sh - 22)):
                d.ellipse((sx - 3, sy - 3, sx + 3, sy + 3), fill=(*chalk_yellow, 230))

        gl = gl.filter(ImageFilter.GaussianBlur(radius=3.0))
        gl.alpha_composite(canvas)
        frames.append(gl.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _render_chalk_sine_animation(width: int = 62, height: int = 50, frame_count: int = 8) -> list[Image.Image]:
    """Render 8 smooth ARGB6666 chalk sine-wave animation frames for DM58 Animation (51) at 3 o'clock."""
    width += width % 2
    scale = 2
    sw, sh = width * scale, height * scale
    cy = sh // 2
    chalk_white: RGB = (244, 248, 242)
    chalk_sky: RGB = (142, 212, 246)
    chalk_yellow: RGB = (252, 224, 132)

    frames: list[Image.Image] = []
    for f_idx in range(frame_count):
        phase = (2.0 * math.pi * f_idx) / frame_count
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gl = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        gd = ImageDraw.Draw(gl)
        d = ImageDraw.Draw(canvas)

        # Crisp chalk axes
        d.line((10, cy, sw - 10, cy), fill=(*chalk_white, 190), width=3)
        d.line((20, 12, 20, sh - 12), fill=(*chalk_white, 190), width=3)

        # Travelling sine wave
        pts = []
        for x in range(14, sw - 12, 3):
            t = (x - 20) / float(sw - 34)
            y = cy - int(math.sin(t * 2.0 * math.pi - phase) * (sh * 0.34))
            pts.append((x, y))
        gd.line(pts, fill=(*chalk_sky, 115), width=7)
        d.line(pts, fill=(*chalk_white, 245), width=4)

        # Glowing chalk tracer dot riding along the wave
        dot_x = 20 + int(((f_idx / frame_count) * 0.88 + 0.06) * (sw - 34))
        dot_t = (dot_x - 20) / float(sw - 34)
        dot_y = cy - int(math.sin(dot_t * 2.0 * math.pi - phase) * (sh * 0.34))
        gd.ellipse((dot_x - 10, dot_y - 10, dot_x + 10, dot_y + 10), fill=(*chalk_yellow, 155))
        d.ellipse((dot_x - 6, dot_y - 6, dot_x + 6, dot_y + 6), fill=(*chalk_yellow, 255))

        gl = gl.filter(ImageFilter.GaussianBlur(radius=2.5))
        gl.alpha_composite(canvas)
        frames.append(gl.resize((width, height), Image.Resampling.LANCZOS))
    return frames


def _make_chalk_arch_mask(width: int, height: int) -> Image.Image:
    """Create a 2x anti-aliased arched window mask (semicircle top hugging the globe, flat rounded base)."""
    bw, bh = width * 2, height * 2
    m2 = Image.new("L", (bw, bh), 0)
    md = ImageDraw.Draw(m2)
    r_top = bw // 2 - 2
    md.ellipse((2, 2, bw - 3, 2 + r_top * 2), fill=255)
    md.rounded_rectangle((2, 2 + r_top, bw - 3, bh - 3), radius=22, fill=255)
    md.rectangle((2, 2 + r_top, bw - 3, bh - 26), fill=255)
    return m2.resize((width, height), Image.Resampling.LANCZOS)


def _draw_chalk_arch_frame(
    draw_glow: ImageDraw.ImageDraw,
    draw_ov: ImageDraw.ImageDraw,
    gx: int,
    gy: int,
    gw: int,
    gh: int,
    chalk_gold: RGB,
    chalk_white: RGB,
) -> None:
    """Draw a double brass-and-chalk arched window frame in 2x canvas coordinates."""
    x0, y0, x1, y1 = gx * 2, gy * 2, (gx + gw) * 2, (gy + gh) * 2
    for target, col, w_px, pad in (
        (draw_glow, (*chalk_gold, 110), 9, 4),
        (draw_ov, (*chalk_gold, 230), 4, 2),
        (draw_ov, (*chalk_white, 115), 2, 8),
    ):
        px0, py0, px1, py1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
        pr = (px1 - px0) // 2
        cr = 22 + pad
        target.arc((px0, py0, px1, py0 + pr * 2), start=180, end=360, fill=col, width=w_px)
        target.line((px0, py0 + pr, px0, py1 - cr), fill=col, width=w_px)
        target.line((px1, py0 + pr, px1, py1 - cr), fill=col, width=w_px)
        target.arc((px0, py1 - cr * 2, px0 + cr * 2, py1), start=90, end=180, fill=col, width=w_px)
        target.arc((px1 - cr * 2, py1 - cr * 2, px1, py1), start=0, end=90, fill=col, width=w_px)
        target.line((px0 + cr, py1, px1 - cr, py1), fill=col, width=w_px)


def _render_chalk_solar_globe_plates(
    width: int = 132,
    height: int = 162,
) -> tuple[Image.Image, Image.Image, Image.Image]:
    """Render arched ARGB6666 Day, translucent Twilight, and Night plates for the Solar World Globe (< 64 KB)."""
    width += width % 2
    mask = _make_chalk_arch_mask(width, height)
    asset_names = {
        "dawn": _DEV_TERMINAL_ASSETS_DIR / "globe_dawn.png",
        "day": _DEV_TERMINAL_ASSETS_DIR / "globe_day.png",
        "sunset": _DEV_TERMINAL_ASSETS_DIR / "globe_sunset.png",
        "night": _DEV_TERMINAL_ASSETS_DIR / "globe_night.png",
    }
    if all(p.exists() for p in asset_names.values()):
        raw = {
            k: Image.open(p).convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
            for k, p in asset_names.items()
        }
    else:
        raw = {
            "dawn": _render_sky_dome(width, height, "dawn", (72, 162, 232), (10, 22, 48), (249, 115, 22)),
            "day": _render_sky_dome(width, height, "day", (72, 162, 232), (10, 22, 48), (249, 115, 22)),
            "sunset": _render_sky_dome(width, height, "sunset", (72, 162, 232), (10, 22, 48), (249, 115, 22)),
            "night": _render_sky_dome(width, height, "night", (72, 162, 232), (10, 22, 48), (249, 115, 22)),
        }

    day_rgba = raw["day"].convert("RGBA")
    day_rgba.putalpha(mask)
    night_rgba = raw["night"].convert("RGBA")
    night_rgba.putalpha(mask)

    twilight_rgba = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    pw = raw["dawn"].load()
    ps = raw["sunset"].load()
    pm = mask.load()
    pt = twilight_rgba.load()
    for y in range(height):
        t = y / max(1, height - 1)
        # Boost horizon sun clarity around y ~ 0.65 so sunrise/sunset sun glows distinctly in both phases
        a_base = min(0.86, 0.68 + 0.16 * max(0.0, 1.0 - abs(t - 0.65) * 3.2))
        for x in range(width):
            mv = pm[x, y]
            if mv == 0:
                continue
            wr, wg, wb = pw[x, y]
            sr, sg, sb = ps[x, y]
            pt[x, y] = (
                int(wr * 0.42 + sr * 0.58),
                int(wg * 0.42 + sg * 0.58),
                int(wb * 0.42 + sb * 0.58),
                int(round(a_base * mv)),
            )
    return day_rgba, twilight_rgba, night_rgba


def _build_dev_terminal_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    """Build 'Pizarra Matemática HD' (Option B1): intact chalkboard formulas, right-of-time BAT oval, and arched 4-phase Solar Globe."""
    chalk_white: RGB = (248, 250, 244)
    chalk_yellow: RGB = (252, 224, 132)
    chalk_sky: RGB = (142, 212, 246)
    chalk_mint: RGB = (134, 232, 184)
    chalk_gold: RGB = (228, 194, 118)

    scale = 2
    sw, sh = width * scale, height * scale

    # 1. Photorealistic deep forest-green classroom chalkboard with ALL original math formulas intact
    chalk_bg_path = _DEV_TERMINAL_ASSETS_DIR / "chalkboard_bg.png"
    if spec.bg_image_bytes:
        base_1x = _render_base_canvas(spec, width, height, scrim_alpha=150)
        bg_hi = base_1x.resize((sw, sh), Image.Resampling.LANCZOS).convert("RGBA")
    elif chalk_bg_path.exists():
        bg_hi = Image.open(chalk_bg_path).convert("RGBA").resize((sw, sh), Image.Resampling.LANCZOS)
        # Subtle dark slate readability veil only in the empty center/lower canvas
        veil = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(veil).ellipse((130, 210, sw - 130, sh - 140), fill=(6, 15, 11, 84))
        veil = veil.filter(ImageFilter.GaussianBlur(radius=38))
        bg_hi.alpha_composite(veil)
    else:
        bg_hi = Image.new("RGBA", (sw, sh), (11, 26, 21, 255))

    glow_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    gl = ImageDraw.Draw(glow_layer)
    ov = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    mono_xs = _load_sketch_font(17, mono=True)
    hand_sm = _load_sketch_font(21, mono=False)

    # Hand-brushed original chalk colon between HH (84..172) and MM (208..296) -> center 1x (190, 146)
    colon_path = _DEV_TERMINAL_ASSETS_DIR / "t_colon.png"
    if colon_path.exists():
        c_raw = Image.open(colon_path).convert("RGBA")
        c_bbox = c_raw.getbbox()
        if c_bbox:
            c_raw = c_raw.crop(c_bbox)
        ch_h = 72
        ch_w = max(12, int(round(c_raw.width * (ch_h / max(1, c_raw.height)))))
        c_res = c_raw.resize((ch_w, ch_h), Image.Resampling.LANCZOS)
        ov.paste(c_res, (190 * scale - ch_w // 2, 146 * scale - ch_h // 2), c_res)
    else:
        for cy_dot in (136 * scale, 156 * scale):
            d.ellipse((190 * scale - 7, cy_dot - 7, 190 * scale + 7, cy_dot + 7), fill=(*chalk_white, 245))

    # Blue Chalk Battery Oval cleanly to the RIGHT of Time (1x: 310..398, 124..168; below ∑ and above sine wave)
    if spec.show_battery:
        gl.ellipse((620, 248, 796, 336), outline=(*chalk_sky, 95), width=8)
        d.ellipse((620, 248, 796, 336), fill=(8, 20, 18, 150), outline=(*chalk_sky, 235), width=4)
        d.ellipse((626, 253, 790, 331), outline=(*chalk_sky, 110), width=2)
        d.text((708, 266), "BAT", fill=(*chalk_sky, 240), font=mono_xs, anchor="mm")
        d.text((760, 300), "%", fill=(*chalk_sky, 245), font=hand_sm, anchor="mm")

    # Double organic hand-drawn chalk underline under Time + BAT (2x: y=376..388)
    gl.line((178, 376, 784, 372), fill=(*chalk_white, 65), width=7)
    d.line((178, 376, 784, 372), fill=(*chalk_white, 225), width=4)
    d.line((196, 388, 766, 384), fill=(*chalk_white, 170), width=3)

    # Arched brass-and-chalk window frame for the 4-phase Solar World Globe (1x: 236, 222, 132x162 = 64,152 B < 64 KB)
    gx, gy, gw, gh = 236, 222, 132, 162
    _draw_chalk_arch_frame(gl, d, gx, gy, gw, gh, chalk_gold, chalk_white)

    # Left Chalk Date Oval (1x: 86..168, 212..254 -> 2x: 172..336, 424..508)
    if spec.show_date:
        gl.ellipse((172, 424, 336, 508), outline=(*chalk_yellow, 95), width=8)
        d.ellipse((172, 424, 336, 508), fill=(12, 22, 16, 135), outline=(*chalk_yellow, 235), width=4)
        d.text((254, 442), "DIA", fill=(*chalk_yellow, 240), font=mono_xs, anchor="mm")

    # Weather °C label (1x: x=178, y=278 -> 2x: 356, 556)
    if spec.show_weather:
        d.text((356, 556), "°C", fill=(*chalk_sky, 240), font=hand_sm, anchor="mm")

    # Left-column Telemetry Chalk Icons (Steps footprints, Distance route arrow + km)
    if spec.show_steps:
        sx, sy = 208, 684
        d.ellipse((sx - 12, sy - 10, sx - 1, sy + 6), outline=(*chalk_sky, 245), width=4)
        d.ellipse((sx + 2, sy - 4, sx + 13, sy + 12), outline=(*chalk_sky, 245), width=4)
    rx, ry = 232, 748
    d.line([(rx - 12, ry + 10), (rx - 4, ry - 4), (rx + 5, ry + 2), (rx + 12, ry - 10)], fill=(*chalk_mint, 245), width=4)
    d.line([(rx + 5, ry - 10), (rx + 12, ry - 10), (rx + 12, ry - 3)], fill=(*chalk_mint, 245), width=4)
    d.text((422, 750), "km", fill=(*chalk_mint, 230), font=mono_xs, anchor="mm")

    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=4.0))
    bg_hi.alpha_composite(glow_layer)
    bg_hi.alpha_composite(ov)
    background = bg_hi.resize((width, height), Image.Resampling.LANCZOS).convert("RGB")

    # 2. 4-phase Solar World Globe (Night baked into Background, Day in 57, Dawn/Sunset twilight overlay in 58)
    day_plate, twilight_plate, night_plate = _render_chalk_solar_globe_plates(gw, gh)
    _paste_frame(background, night_plate if spec.enable_day_night else day_plate, gx, gy, black_is_transparent=True)

    blocks: list[_BlockInput] = [
        _BlockInput(type_id=BLOCK_BACKGROUND, x=0, y=0, frames=[background], black_is_transparent=False, use_alpha=False),
    ]
    if spec.enable_day_night:
        tens_frames, ones_frames = _build_4phase_24h_layers(day_plate, twilight_plate)
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_TENS_DIGITS,
                x=gx,
                y=gy,
                frames=tens_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )
        blocks.append(
            _BlockInput(
                type_id=BLOCK_HOURS_ONES_DIGITS,
                x=gx,
                y=gy,
                frames=ones_frames,
                black_is_transparent=True,
                use_alpha=True,
            )
        )

    # 3. Original 2_mark_18 hand-brushed chalk digits in crisp ARGB6666 with strictly even x coordinates!
    big_digits = _load_dev_terminal_digit_pool("t", 44, 64, tint=chalk_white)
    med_digits = _load_dev_terminal_digit_pool("p", 16, 22, tint=chalk_white)
    date_digits = _load_dev_terminal_digit_pool("p", 18, 24, tint=chalk_yellow)

    blocks.append(_BlockInput(type_id=BLOCK_HOURS_DIGITS, x=84, y=114, frames=big_digits, black_is_transparent=True, use_alpha=True))
    blocks.append(_BlockInput(type_id=BLOCK_MINUTES_DIGITS, x=208, y=114, frames=big_digits, black_is_transparent=True, use_alpha=True))

    if spec.show_date:
        # Compact 126x26 DaysOfWeek (< 38 KB compressed span) at even x=170 cleanly under top parabola
        blocks.append(_BlockInput(type_id=BLOCK_DAYS_OF_WEEK, x=170, y=78, frames=_render_sketch_weekdays(126, 26, chalk_yellow), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_DAY_DIGITS, x=108, y=228, frames=date_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_battery:
        # 3-digit capacity (326..374) cleanly left of '%' at x=380 inside right-of-time BAT oval
        blocks.append(_BlockInput(type_id=BLOCK_BATTERY_CHARGE_DIGITS, x=326, y=139, frames=med_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_weather:
        blocks.append(_BlockInput(type_id=BLOCK_WEATHER_IMAGES, x=86, y=262, frames=_render_weather_icons(32, 32, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_TEMPERATURE_DIGITS, x=122, y=267, frames=med_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_heart_rate:
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_IMAGES, x=94, y=300, frames=_render_pulse_icons(24, use_alpha=True), black_is_transparent=True, use_alpha=True))
        blocks.append(_BlockInput(type_id=BLOCK_PULSE_DIGITS, x=122, y=301, frames=med_digits, black_is_transparent=True, use_alpha=True))
    if spec.show_steps:
        blocks.append(_BlockInput(type_id=BLOCK_STEPS_DIGITS, x=122, y=332, frames=med_digits, black_is_transparent=True, use_alpha=True))
    blocks.append(_BlockInput(type_id=BLOCK_KILOMETRES_DIGITS, x=132, y=363, frames=med_digits, black_is_transparent=True, use_alpha=True))

    return blocks


def _build_template_blocks(spec: WatchfaceSpec, width: int, height: int) -> list[_BlockInput]:
    if spec.template == "minimal_classic":
        return _build_minimal_classic_blocks(spec, width, height)
    if spec.template == "day_night_horizon":
        return _build_day_night_horizon_blocks(spec, width, height)
    if spec.template == "swiss_chrono_day_night":
        return _build_swiss_chrono_blocks(spec, width, height)
    if spec.template == "vintage_moonphase":
        return _build_vintage_moonphase_blocks(spec, width, height)
    if spec.template == "dev_terminal":
        return _build_dev_terminal_blocks(spec, width, height)
    if spec.template == "solar_cycle":
        return _build_solar_cycle_blocks(spec, width, height)
    if spec.template == "tactical_chrono":
        return _build_tactical_chrono_blocks(spec, width, height)
    if spec.template == "cyber_telemetry":
        return _build_cyber_telemetry_blocks(spec, width, height)
    raise ValueError(f"Unknown watchface template {spec.template!r}; expected one of {TEMPLATE_IDS}")


def _paste_frame(canvas: Image.Image, frame: Image.Image, x: int, y: int, black_is_transparent: bool) -> None:
    if frame.mode == "RGBA":
        canvas.paste(frame, (x, y), frame)
        return
    if not black_is_transparent:
        canvas.paste(frame, (x, y))
        return
    rgba = frame.convert("RGBA")
    alpha = frame.convert("L").point(lambda p: 255 if p > 8 else 0)
    rgba.putalpha(alpha)
    canvas.paste(rgba, (x, y), rgba)


def _paste_digit_string(canvas: Image.Image, block: _BlockInput, text: str, char_map: str = DIGIT_GLYPH_CHARS) -> None:
    cursor_x = block.x
    for ch in text:
        idx = char_map.find(ch)
        if 0 <= idx < len(block.frames):
            frame = block.frames[idx]
            _paste_frame(canvas, frame, cursor_x, block.y, block.black_is_transparent)
            cursor_x += frame.width


def _paste_rotated_hand(canvas: Image.Image, block: _BlockInput, angle_deg: float) -> None:
    hand = block.frames[0].convert("RGBA")
    pivot_x, pivot_y = block.x, block.y
    hand_cx = hand.width / 2.0
    hand_cy = float(block.arrow_center or (hand.height // 2))

    # Place hand into a padded square centered on the rotation pivot, then rotate clockwise
    radius = int(math.ceil(max(hand_cx, hand.width - hand_cx, hand_cy, hand.height - hand_cy))) + 4
    side = radius * 2
    stage = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    stage.paste(hand, (int(round(radius - hand_cx)), int(round(radius - hand_cy))), hand)
    rotated = stage.rotate(-angle_deg, resample=Image.Resampling.BICUBIC, center=(radius, radius))
    canvas.paste(rotated, (pivot_x - radius, pivot_y - radius), rotated)


def _sky_phase_for_hour(hour: int) -> str:
    h = hour % 24
    if 7 <= h <= 9:
        return "dawn"
    if 10 <= h <= 16:
        return "day"
    if 17 <= h <= 19:
        return "sunset"
    return "night"


def _composite_blocks(
    spec: WatchfaceSpec,
    blocks: list[_BlockInput],
    hour: int = 10,
    minute: int = 9,
    second: int = 30,
    anim_frame: int = 0,
    battery: int = 85,
    steps: int = 6420,
    heart_rate: int = 72,
    calories: int = 310,
    distance_km: float = 4.8,
    temp_c: int = 22,
    day_of_month: int = 14,
    weekday_idx: int = 1,
    dynamic_sky: bool = False,
) -> Image.Image:
    """Composite watchface blocks in exact DM58 hardware Z-order."""
    bg_block = next(b for b in blocks if b.type_id == BLOCK_BACKGROUND)
    canvas = bg_block.frames[0].convert("RGBA")

    hour_clamped = hour % 24
    minute_clamped = minute % 60
    second_clamped = second % 60
    h_str = f"{hour_clamped:02d}"
    m_str = f"{minute_clamped:02d}"

    ordered_non_bg = [b for b in sorted(blocks, key=lambda blk: blk.type_id) if b.type_id != BLOCK_BACKGROUND and b.type_id not in HAND_BLOCK_IDS]
    hands = [b for b in sorted(blocks, key=lambda blk: blk.type_id) if b.type_id in HAND_BLOCK_IDS]

    for blk in ordered_non_bg:
        tid = blk.type_id
        if tid == BLOCK_PREVIEW:
            continue
        if tid == BLOCK_AM_PM_TEXT:
            if dynamic_sky and spec.template in ("day_night_horizon", "swiss_chrono_day_night"):
                is_daytime = 6 <= hour_clamped <= 18
                idx = 0 if is_daytime else min(1, len(blk.frames) - 1)
                _paste_frame(canvas, blk.frames[idx], blk.x, blk.y, blk.black_is_transparent)
            else:
                idx = 0 if hour_clamped < 12 else min(1, len(blk.frames) - 1)
                _paste_frame(canvas, blk.frames[idx], blk.x, blk.y, blk.black_is_transparent)
        elif tid in (BLOCK_ANIMATION, BLOCK_SECONDS_ONES_DIGITS):
            if dynamic_sky and spec.template == "day_night_horizon":
                phase = _sky_phase_for_hour(hour_clamped)
                dome = _render_sky_dome(
                    blk.frames[0].width,
                    blk.frames[0].height,
                    phase,
                    _parse_hex_color(spec.day_sky_color),
                    _parse_hex_color(spec.night_sky_color),
                    _parse_hex_color(spec.accent_color),
                )
                _paste_frame(canvas, dome, blk.x, blk.y, blk.black_is_transparent)
            elif tid == BLOCK_SECONDS_ONES_DIGITS:
                idx = (second_clamped % 10) + 3 if len(blk.frames) >= 13 else (second_clamped % len(blk.frames))
                _paste_frame(canvas, blk.frames[idx], blk.x, blk.y, blk.black_is_transparent)
            else:
                _paste_frame(canvas, blk.frames[anim_frame % len(blk.frames)], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_HOURS_DIGITS:
            _paste_digit_string(canvas, blk, h_str)
        elif tid == BLOCK_MINUTES_DIGITS:
            _paste_digit_string(canvas, blk, m_str)
        elif tid == BLOCK_SECONDS_DIGITS:
            _paste_digit_string(canvas, blk, f"{second_clamped:02d}")
        elif tid == BLOCK_TIME_DELIMITER:
            _paste_frame(canvas, blk.frames[0], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_HOURS_TENS_DIGITS:
            _paste_digit_string(canvas, blk, h_str[0])
        elif tid == BLOCK_HOURS_ONES_DIGITS:
            _paste_digit_string(canvas, blk, h_str[1])
        elif tid == BLOCK_MINUTES_TENS_DIGITS:
            _paste_digit_string(canvas, blk, m_str[0])
        elif tid == BLOCK_MINUTES_ONES_DIGITS:
            _paste_digit_string(canvas, blk, m_str[1])
        elif tid == BLOCK_BATTERY_IMAGES:
            idx = min(len(blk.frames) - 1, max(0, int((max(0, min(100, battery)) / 100.0) * (len(blk.frames) - 1) + 0.25)))
            _paste_frame(canvas, blk.frames[idx], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_CONNECTION_IMAGES:
            _paste_frame(canvas, blk.frames[-1], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_STEPS_IMAGES:
            idx = min(len(blk.frames) - 1, max(0, int((steps / 10000.0) * len(blk.frames))))
            _paste_frame(canvas, blk.frames[idx], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_PULSE_IMAGES:
            _paste_frame(canvas, blk.frames[anim_frame % len(blk.frames)], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_WEATHER_IMAGES:
            w_idx = 0 if 7 <= hour_clamped <= 17 else 1
            _paste_frame(canvas, blk.frames[w_idx % len(blk.frames)], blk.x, blk.y, blk.black_is_transparent)
        elif tid == BLOCK_DAYS_OF_WEEK:
            _paste_frame(canvas, blk.frames[weekday_idx % len(blk.frames)], blk.x, blk.y, blk.black_is_transparent)
        elif tid == 11:
            _paste_digit_string(canvas, blk, "12")
        elif tid == BLOCK_DAY_DIGITS:
            _paste_digit_string(canvas, blk, f"{max(1, min(31, day_of_month)):02d}")
        elif tid == BLOCK_BATTERY_CHARGE_DIGITS:
            _paste_digit_string(canvas, blk, str(max(0, min(100, battery))))
        elif tid == BLOCK_STEPS_DIGITS:
            _paste_digit_string(canvas, blk, str(max(0, min(99999, steps))))
        elif tid == BLOCK_PULSE_DIGITS:
            _paste_digit_string(canvas, blk, str(max(0, min(220, heart_rate))))
        elif tid == BLOCK_CALORIES_DIGITS:
            _paste_digit_string(canvas, blk, str(max(0, min(9999, calories))))
        elif tid == BLOCK_TEMPERATURE_DIGITS:
            _paste_digit_string(canvas, blk, str(temp_c))
        elif tid == BLOCK_KILOMETRES_DIGITS:
            _paste_digit_string(canvas, blk, f"{max(0.0, distance_km):.1f}")

    if spec.template == "minimal_classic" and spec.show_steps:
        draw = ImageDraw.Draw(canvas)
        steps_font = _load_font(max(14, int(canvas.height * 0.047)), bold=True)
        draw.text((canvas.width // 2, int(canvas.height * 0.785)), f"{steps:,}", fill=_parse_hex_color(spec.accent_color), font=steps_font, anchor="mm")

    # Hardware draws hands LAST (on top of all digits and animations)
    for blk in hands:
        if blk.type_id == BLOCK_HOURS_HAND:
            angle = ((hour_clamped % 12) + minute_clamped / 60.0) * 30.0
        elif blk.type_id == BLOCK_MINUTES_HAND:
            angle = (minute_clamped + second_clamped / 60.0) * 6.0
        else:
            angle = second_clamped * 6.0
        _paste_rotated_hand(canvas, blk, angle)

    return canvas.convert("RGB")


def _apply_circular_mask(img: Image.Image) -> Image.Image:
    scale = 2
    hi_size = (img.width * scale, img.height * scale)
    mask_hi = Image.new("L", hi_size, 0)
    ImageDraw.Draw(mask_hi).ellipse((0, 0, hi_size[0] - 1, hi_size[1] - 1), fill=255)
    mask = mask_hi.resize(img.size, Image.Resampling.LANCZOS)

    rgba = img.convert("RGBA")
    rgba.putalpha(mask)
    return rgba


def _make_circular_png(img: Image.Image) -> bytes:
    rgba = _apply_circular_mask(img)
    buf = BytesIO()
    rgba.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_simulation_frame(
    spec: WatchfaceSpec,
    hour: int = 10,
    minute: int = 9,
    second: int = 30,
    anim_frame: int = 0,
    battery: int = 85,
    steps: int = 6420,
    heart_rate: int = 72,
    calories: int = 310,
    distance_km: float = 4.8,
    temp_c: int = 22,
) -> bytes:
    """Render a circular 466x466 RGBA PNG simulating live watchface state and time of day."""
    width = spec.width + (spec.width % 2)
    height = spec.height + (spec.height % 2)
    blocks = _build_template_blocks(spec, width, height)
    composed = _composite_blocks(
        spec=spec,
        blocks=blocks,
        hour=hour,
        minute=minute,
        second=second,
        anim_frame=anim_frame,
        battery=battery,
        steps=steps,
        heart_rate=heart_rate,
        calories=calories,
        distance_km=distance_km,
        temp_c=temp_c,
        dynamic_sky=True,
    )
    return _make_circular_png(composed)


def compile_blocks(spec: WatchfaceSpec, blocks: list[_BlockInput]) -> tuple[bytes, bytes]:
    """Composite blocks, append the DM58 selector `Preview` block and compile the `.bin`.

    Returns ``(bin_bytes, preview_png_bytes)``. ``blocks`` is not mutated.
    """
    width = spec.width + (spec.width % 2)
    height = spec.height + (spec.height % 2)
    blocks = list(blocks)
    composed = _composite_blocks(
        spec=spec,
        blocks=blocks,
        hour=10,
        minute=9,
        second=30,
        anim_frame=0,
        battery=85,
        steps=8420 if spec.template == "minimal_classic" else 6420,
        heart_rate=72,
        calories=310,
        distance_km=4.8,
        temp_c=22,
        dynamic_sky=False,
    )
    # DM58 selector thumbnail: 382x298 RGB565 canvas with the round face (298x298) centred (copied from official dials).
    circle_preview = _apply_circular_mask(composed.resize((298, 298), Image.Resampling.LANCZOS))
    preview_canvas = Image.new("RGB", (382, 298), (0, 0, 0))
    preview_canvas.paste(circle_preview, ((382 - 298) // 2, 0), circle_preview)
    blocks.append(
        _BlockInput(type_id=BLOCK_PREVIEW, x=0, y=0, frames=[preview_canvas], black_is_transparent=True, use_alpha=False)
    )
    bin_bytes = _compile_bin(width, height, blocks, version=spec.version, dial_id=spec.dial_id)
    return bin_bytes, _make_circular_png(composed)


def build_watchface_bin(spec: WatchfaceSpec) -> tuple[bytes, bytes]:
    """Build a GloryFitPro v3/v4 `.bin` watchface and circular PNG preview from a spec.

    Returns ``(bin_bytes, preview_png_bytes)``.
    """
    width = spec.width + (spec.width % 2)
    height = spec.height + (spec.height % 2)
    return compile_blocks(spec, _build_template_blocks(spec, width, height))


def _inspect_frame_meta(data: bytes, offset: int, version: int) -> dict[str, Any] | None:
    if offset < 0 or offset + FRAME_META_SIZE > len(data):
        return None
    start_addr, f_w, f_h, flag, method, reserved, comp_size, m0, m1, m2, m3 = struct.unpack_from(
        FRAME_META_FORMAT, data, offset
    )
    expected_magic = FRAME_MAGIC_V4 if version == 4 else FRAME_MAGIC
    encoding = "ARGB6666" if (flag == 1 and method == 3) else "RGB565" if (flag == 0 and method == 2) else f"Unknown({flag}/{method})"
    return {
        "frame_start_address": start_addr,
        "width": f_w,
        "height": f_h,
        "flag": flag,
        "method": method,
        "encoding": encoding,
        "reserved": reserved,
        "compressed_size": comp_size,
        "magic_valid": (m0, m1, m2, m3) == expected_magic,
    }


def inspect_watchface_bin(data: bytes) -> dict[str, Any]:
    """Parse and validate a GloryFitPro v3/v4 `.bin` watchface into a JSON-serializable summary."""
    if len(data) < FILE_HEADER_SIZE:
        raise ValueError(f"Watchface binary too small: {len(data)} bytes (expected >= {FILE_HEADER_SIZE})")

    (
        opaque_raw,
        payload_size,
        crc32,
        width,
        height,
        _f0,
        _f1,
        _f2,
        version,
        block_count,
        _t0,
        _t1,
        _t2,
    ) = struct.unpack_from(FILE_HEADER_FORMAT, data, 0)
    dial_id_dec = struct.unpack_from("<I", data, 0)[0]

    payload = data[FILE_HEADER_SIZE:]
    actual_payload_size = len(payload)
    actual_crc32 = zlib.crc32(payload) & 0xFFFFFFFF

    blocks: list[dict[str, Any]] = []
    seen_addrs: set[int] = set()
    deduplicated_blocks = 0
    methods_seen: set[str] = set()

    for idx in range(block_count):
        offset = idx * BLOCK_DESC_SIZE
        if offset + BLOCK_DESC_SIZE > actual_payload_size:
            break
        (
            type_id,
            b_width,
            start_address,
            b_height,
            x,
            y,
            animation_speed,
            images_count,
            black_is_transparent_raw,
            _r0,
            _r1,
            _r2,
            arrow_full,
            arrow_center,
            arrow_width,
        ) = struct.unpack_from(BLOCK_DESC_FORMAT, payload, offset)

        if start_address in seen_addrs:
            deduplicated_blocks += 1
        else:
            seen_addrs.add(start_address)

        first_frame = _inspect_frame_meta(data, start_address, version)
        if first_frame is not None:
            methods_seen.add(str(first_frame["encoding"]))

        blocks.append(
            {
                "type_id": type_id,
                "name": BLOCK_NAME_BY_ID.get(type_id, f"Unknown({type_id})"),
                "width": b_width,
                "height": b_height,
                "x": x,
                "y": y,
                "start_address": start_address,
                "animation_speed": animation_speed,
                "images_count": images_count,
                "black_is_transparent": black_is_transparent_raw == 0,
                "arrow_full": arrow_full,
                "arrow_center": arrow_center,
                "arrow_width": arrow_width,
                "first_frame": first_frame,
            }
        )

    term_offset = block_count * BLOCK_DESC_SIZE
    terminator_present = (
        term_offset + len(TABLE_TERMINATOR) <= actual_payload_size
        and payload[term_offset : term_offset + len(TABLE_TERMINATOR)] == TABLE_TERMINATOR
    )

    type_ids = {b["type_id"] for b in blocks}
    return {
        "opaque_id": opaque_raw.decode("latin-1"),
        "dial_id_dec": dial_id_dec,
        "dial_id_hex": f"{dial_id_dec:08x}",
        "file_size": len(data),
        "dm58_max_bytes": DM58_MAX_SIZE_BYTES,
        "within_dm58_limit": len(data) <= DM58_MAX_SIZE_BYTES,
        "payload_size": payload_size,
        "actual_payload_size": actual_payload_size,
        "size_valid": actual_payload_size == payload_size,
        "crc32": crc32,
        "crc32_hex": f"0x{crc32:08x}",
        "actual_crc32": actual_crc32,
        "crc_valid": actual_crc32 == crc32,
        "width": width,
        "height": height,
        "version": version,
        "block_count": block_count,
        "deduplicated_blocks": deduplicated_blocks,
        "compression_methods": sorted(methods_seen),
        "has_animation": bool(type_ids & {BLOCK_ANIMATION, BLOCK_SECONDS_ONES_DIGITS}),
        "has_hands": bool(type_ids & HAND_BLOCK_IDS),
        "has_day_night": (
            BLOCK_AM_PM_TEXT in type_ids
            or any(b["type_id"] == BLOCK_HOURS_TENS_DIGITS and b["width"] >= 120 for b in blocks)
        ),
        "terminator_present": terminator_present,
        "blocks": blocks,
    }


def extract_preview_png(data: bytes) -> bytes | None:
    """Decode `BLOCK_PREVIEW (10)` (or `BLOCK_BACKGROUND (17)`) from a `.bin` into a circular PNG."""
    info = inspect_watchface_bin(data)
    target = next((b for b in info["blocks"] if b["type_id"] == BLOCK_PREVIEW), None)
    if target is None:
        target = next((b for b in info["blocks"] if b["type_id"] == BLOCK_BACKGROUND), None)
    if target is None or not target.get("first_frame"):
        return None
    meta = target["first_frame"]
    w, h = int(meta["width"]), int(meta["height"])
    start = int(target["start_address"]) + FRAME_META_SIZE
    end = start + int(meta["compressed_size"])
    if end > len(data):
        return None
    bpp = 3 if meta["flag"] == 1 else 2
    raw = lz4.block.decompress(data[start:end], uncompressed_size=w * h * bpp)
    if bpp == 2:
        rgb = bytearray(w * h * 3)
        j = 0
        for i in range(0, len(raw), 2):
            val = raw[i] | (raw[i + 1] << 8)
            rgb[j] = ((val >> 11) & 0x1F) * 255 // 31
            rgb[j + 1] = ((val >> 5) & 0x3F) * 255 // 63
            rgb[j + 2] = (val & 0x1F) * 255 // 31
            j += 3
        img = Image.frombytes("RGB", (w, h), bytes(rgb))
    else:
        rgba = bytearray(w * h * 4)
        j = 0
        for i in range(0, len(raw), 3):
            b0, b1, b2 = raw[i], raw[i + 1], raw[i + 2]
            b6 = b0 & 0x3F
            g6 = ((b0 >> 6) & 0x03) | ((b1 & 0x0F) << 2)
            r6 = ((b1 >> 4) & 0x0F) | ((b2 & 0x03) << 4)
            a6 = (b2 >> 2) & 0x3F
            rgba[j] = r6 * 255 // 63
            rgba[j + 1] = g6 * 255 // 63
            rgba[j + 2] = b6 * 255 // 63
            rgba[j + 3] = a6 * 255 // 63
            j += 4
        img = Image.frombytes("RGBA", (w, h), bytes(rgba))
    if w > h:
        dx = (w - h) // 2
        img = img.crop((dx, 0, dx + h, h))
    return _make_circular_png(img)
