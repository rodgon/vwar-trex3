"""Unit tests for GloryFitPro v3 watchface builder and inspector."""

from __future__ import annotations

from io import BytesIO
import struct

import lz4.block
from PIL import Image
import pytest

from app.watchface import (
    DM58_MAX_DIGIT_FRAME_BYTES,
    DM58_MAX_SIZE_BYTES,
    FILE_HEADER_SIZE,
    FRAME_META_SIZE,
    TEMPLATE_IDS,
    WatchfaceSpec,
    build_watchface_bin,
    inspect_watchface_bin,
    render_simulation_frame,
)


def test_build_and_inspect_default_watchface() -> None:
    spec = WatchfaceSpec()
    bin_bytes, preview_png = build_watchface_bin(spec)

    assert len(bin_bytes) < 1_048_576
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")

    with Image.open(BytesIO(preview_png)) as preview_img:
        assert preview_img.size == (466, 466)
        assert preview_img.mode == "RGBA"

    summary = inspect_watchface_bin(bin_bytes)
    assert 0x01F00001 <= summary["dial_id_dec"] <= 0x01F0FFFF
    assert summary["dial_id_hex"] == f"{summary['dial_id_dec']:08x}"
    assert summary["crc_valid"] is True
    assert summary["size_valid"] is True
    assert summary["width"] == 466
    assert summary["height"] == 466
    assert summary["version"] == 4
    assert summary["block_count"] == 5
    assert summary["terminator_present"] is True

    blocks_by_name = {b["name"]: b for b in summary["blocks"]}
    assert set(blocks_by_name.keys()) == {
        "Background",
        "Preview",
        "HoursDigits",
        "MinutesDigits",
        "TimeDelimiter",
    }

    assert blocks_by_name["Background"]["width"] == 466
    assert blocks_by_name["Background"]["height"] == 466
    assert blocks_by_name["Background"]["images_count"] == 1
    assert blocks_by_name["Background"]["black_is_transparent"] is False

    assert blocks_by_name["Preview"]["width"] == 382
    assert blocks_by_name["Preview"]["height"] == 298
    assert blocks_by_name["Preview"]["images_count"] == 1
    assert blocks_by_name["Preview"]["black_is_transparent"] is True

    assert blocks_by_name["HoursDigits"]["images_count"] == 14
    assert blocks_by_name["HoursDigits"]["black_is_transparent"] is True
    assert blocks_by_name["MinutesDigits"]["images_count"] == 14
    assert blocks_by_name["MinutesDigits"]["black_is_transparent"] is True
    assert blocks_by_name["TimeDelimiter"]["images_count"] == 1
    assert blocks_by_name["TimeDelimiter"]["black_is_transparent"] is True

    for block in summary["blocks"]:
        assert block["width"] % 2 == 0
        meta = block["first_frame"]
        assert meta is not None
        assert meta["magic_valid"] is True
        assert meta["flag"] == 0
        assert meta["method"] == 2
        assert meta["frame_start_address"] == block["start_address"]

        comp_start = block["start_address"] + FRAME_META_SIZE
        comp_end = comp_start + meta["compressed_size"]
        raw = lz4.block.decompress(
            bin_bytes[comp_start:comp_end],
            uncompressed_size=meta["width"] * meta["height"] * 2,
        )
        assert len(raw) == meta["width"] * meta["height"] * 2


def test_build_watchface_with_custom_bg_image_and_corrupt_crc() -> None:
    photo = Image.new("RGB", (640, 480), (24, 90, 140))
    buf = BytesIO()
    photo.save(buf, format="PNG")

    spec = WatchfaceSpec(
        name="Ocean Custom",
        bg_color="#051322",
        accent_color="#38bdf8",
        text_color="#ffffff",
        label="OCEAN",
        show_steps=False,
        bg_image_bytes=buf.getvalue(),
    )
    bin_bytes, preview_png = build_watchface_bin(spec)
    assert len(bin_bytes) < 1_048_576
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")

    summary = inspect_watchface_bin(bin_bytes)
    assert summary["crc_valid"] is True
    assert summary["size_valid"] is True

    tampered = bytearray(bin_bytes)
    tampered[-1] ^= 0xFF
    tampered_summary = inspect_watchface_bin(bytes(tampered))
    assert tampered_summary["crc_valid"] is False
    assert tampered_summary["size_valid"] is True
    assert struct.unpack_from("<I", bin_bytes, 4)[0] == summary["payload_size"]


@pytest.mark.parametrize("template_id", TEMPLATE_IDS)
def test_all_templates_compile_and_inspect_within_dm58_limit(template_id: str) -> None:
    spec = WatchfaceSpec(template=template_id, name=f"Spec {template_id}")
    bin_bytes, preview_png = build_watchface_bin(spec)

    assert len(bin_bytes) <= DM58_MAX_SIZE_BYTES
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")

    summary = inspect_watchface_bin(bin_bytes)
    assert summary["crc_valid"] is True
    assert summary["size_valid"] is True
    assert summary["within_dm58_limit"] is True
    assert summary["width"] == 466
    assert summary["height"] == 466
    assert summary["terminator_present"] is True

    if template_id == "minimal_classic":
        assert "RGB565" in summary["compression_methods"]
    else:
        assert "ARGB6666" in summary["compression_methods"]
        assert "RGB565" in summary["compression_methods"]
        assert summary["deduplicated_blocks"] > 0


def test_render_simulation_frame_day_vs_night() -> None:
    spec = WatchfaceSpec(template="day_night_horizon")
    day_png = render_simulation_frame(spec, hour=12, minute=0, second=0)
    night_png = render_simulation_frame(spec, hour=23, minute=0, second=0)

    assert day_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert night_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert day_png != night_png

    with Image.open(BytesIO(day_png)) as day_img, Image.open(BytesIO(night_png)) as night_img:
        assert day_img.size == (466, 466)
        assert day_img.mode == "RGBA"
        assert night_img.size == (466, 466)
        assert night_img.mode == "RGBA"
        assert day_img.tobytes() != night_img.tobytes()


@pytest.mark.parametrize(
    ("template_id", "sky_box"),
    [
        ("day_night_horizon", (89, 83, 377, 198)),
        ("swiss_chrono_day_night", (130, 113, 348, 200)),
        ("vintage_moonphase", (166, 260, 302, 328)),
        ("dev_terminal", (236, 222, 368, 384)),
    ],
)
def test_4phase_sky_distinct_and_digit_frames_under_64kb(
    template_id: str,
    sky_box: tuple[int, int, int, int],
) -> None:
    spec = WatchfaceSpec(template=template_id, name=f"Test {template_id}")
    bin_bytes, _ = build_watchface_bin(spec)
    info = inspect_watchface_bin(bin_bytes)

    sky_blocks = [b for b in info["blocks"] if b["type_id"] in (57, 58)]
    assert len(sky_blocks) == 2
    for blk in sky_blocks:
        ff = blk["first_frame"]
        assert ff is not None
        bpp = 3 if ff["flag"] == 1 else 2
        assert ff["width"] * ff["height"] * bpp < DM58_MAX_DIGIT_FRAME_BYTES

    crops: dict[int, bytes] = {}
    for hour in (2, 8, 13, 18):
        png = render_simulation_frame(spec, hour=hour, minute=15, second=0)
        with Image.open(BytesIO(png)) as img:
            crops[hour] = img.crop(sky_box).tobytes()

    # All 4 phases (Night, Dawn, Day, Sunset) must be visually distinct, especially Dawn != Sunset
    assert len(set(crops.values())) == 4
    assert crops[8] != crops[18]


def test_vintage_moonphase_7_distinct_lunar_phases_and_limits() -> None:
    spec = WatchfaceSpec(template="vintage_moonphase", name="VWAR Vintage Lunar")
    bin_bytes, preview_png = build_watchface_bin(spec)
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")

    info = inspect_watchface_bin(bin_bytes)
    assert info["crc_valid"] is True
    assert info["within_dm58_limit"] is True

    by_name = {b["name"]: b for b in info["blocks"]}
    assert {"DaysOfWeek", "HoursTensDigits", "HoursOnesDigits", "BatteryChargeDigits", "StepsImages", "DayDigits", "HoursHand", "MinutesHand", "SecondsHand"} <= set(by_name)
    assert by_name["DaysOfWeek"]["images_count"] == 14
    assert by_name["StepsImages"]["images_count"] == 5

    # DM58 hardware invariant: every non-hand block must have even x & even width
    for blk in info["blocks"]:
        if blk["type_id"] not in (1, 2, 3):
            assert blk["x"] % 2 == 0, f"{blk['name']} has odd x={blk['x']}"
        assert blk["width"] % 2 == 0, f"{blk['name']} has odd width={blk['width']}"
        if blk["name"] in ("Background", "Preview"):
            continue
        ff = blk["first_frame"]
        assert ff is not None
        bpp = 3 if ff["flag"] == 1 else 2
        assert ff["width"] * ff["height"] * bpp < DM58_MAX_DIGIT_FRAME_BYTES

    # Verify all 7 daily moonphase frames in DaysOfWeek are distinct
    from app.watchface import _render_vintage_moonphase_frames

    moon_frames = _render_vintage_moonphase_frames(106, 50)
    assert len(moon_frames) == 14
    assert len({f.tobytes() for f in moon_frames[:7]}) == 7


def test_all_templates_enforce_dm58_even_x_alignment() -> None:
    for tpl_id in TEMPLATE_IDS:
        spec = WatchfaceSpec(template=tpl_id, name=f"Even {tpl_id}")
        bin_bytes, _ = build_watchface_bin(spec)
        info = inspect_watchface_bin(bin_bytes)
        for blk in info["blocks"]:
            if blk["type_id"] not in (1, 2, 3):
                assert blk["x"] % 2 == 0, f"{tpl_id} {blk['name']} has odd x={blk['x']}"
            assert blk["width"] % 2 == 0, f"{tpl_id} {blk['name']} has odd w={blk['width']}"


def test_horizon_alpha_widgets_and_no_unit_overlap() -> None:
    spec = WatchfaceSpec(template="day_night_horizon", name="Horizon Clean")
    bin_bytes, _ = build_watchface_bin(spec)
    info = inspect_watchface_bin(bin_bytes)
    assert info["within_dm58_limit"] is True
    assert info["crc_valid"] is True

    by_id = {b["type_id"]: b for b in info["blocks"]}
    for tid in (8, 9, 13, 15, 18, 19, 20, 21, 25, 30, 32, 33):
        assert by_id[tid]["first_frame"]["flag"] == 1, f"block {tid} must be ARGB6666"

    # Right-aligned 3-slot digits (3 * 14 = 42 px) must stay strictly left of °C (338) and % (232)
    assert by_id[21]["x"] + 3 * by_id[21]["width"] <= 328
    assert by_id[33]["x"] + 3 * by_id[33]["width"] <= 226
