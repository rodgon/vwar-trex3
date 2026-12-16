from __future__ import annotations

from io import BytesIO
from pathlib import Path
import zipfile

from PIL import Image
import pytest

from app.watchface import inspect_watchface_bin
from app.zepp_import import (
    ZeppImportError,
    clean_name,
    convert_source,
    delete_source,
    list_sources,
    parse_widgets,
)

INDEX_JS = """
// header comment
hmUI.createWidget(hmUI.widget.IMG, { x: 0, y: 0, w: 480, h: 480, src: 'bg.png', show_level: hmUI.show_level.ONLY_NORMAL, });
hmUI.createWidget(hmUI.widget.IMG_TIME, {
  hour_startX: 150, hour_startY: 300, hour_array: [%(digits)s], hour_zero: 1, hour_space: 2,
  minute_startX: 250, minute_startY: 300, minute_array: [%(digits)s],
  show_level: hmUI.show_level.ONLY_NORMAL, });
hmUI.createWidget(hmUI.widget.TEXT_IMG, { x: 200, y: 400, font_array: [%(digits)s], type: hmUI.data_type.BATTERY, });
hmUI.createWidget(hmUI.widget.TIME_POINTER, { minute_path: 'hand.png', minute_centerX: 240, minute_centerY: 240, minute_posX: 6, minute_posY: 150, });
hmUI.createWidget(hmUI.widget.IMG, { x: 0, y: 0, src: 'aod.png', show_level: hmUI.show_level.ONLY_AOD, });
hmUI.createWidget(hmUI.widget.BUTTON, { x: 1, y: 1, w: 10, h: 10 });
// hmUI.createWidget(hmUI.widget.IMG, { x: 5, y: 5, src: 'commented.png' });
"""


def make_zepp_zip(path: Path) -> Path:
    names = [f"d{i}.png" for i in range(10)]
    js = INDEX_JS % {"digits": ",".join(f'"{n}"' for n in names)}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("app.json", "{}")
        z.writestr("watchface/index.js", js)

        def put(name: str, size: tuple[int, int], color: tuple[int, int, int, int]) -> None:
            buf = BytesIO()
            Image.new("RGBA", size, color).save(buf, "PNG")
            z.writestr(f"assets/{name}", buf.getvalue())

        put("bg.png", (480, 480), (10, 30, 90, 255))
        put("aod.png", (480, 480), (0, 0, 0, 255))
        put("hand.png", (12, 160), (255, 120, 0, 255))
        for n in names:
            put(n, (20, 30), (255, 255, 255, 255))
    return path


def test_parse_widgets_skips_comments_and_reads_props() -> None:
    widgets = parse_widgets(INDEX_JS % {"digits": '"a.png","b.png"'})
    kinds = [w.kind for w in widgets]
    assert kinds == ["IMG", "IMG_TIME", "TEXT_IMG", "TIME_POINTER", "IMG", "BUTTON"]
    assert widgets[1].props["hour_array"] == ["a.png", "b.png"]
    assert widgets[1].props["hour_startX"] == 150
    assert widgets[0].props["show_level"].endswith("ONLY_NORMAL")


def test_clean_name_strips_hash_suffix() -> None:
    assert clean_name("snoopy_dash_trex3-889320-de464fddcc.zip") == "snoopy_dash_trex3"
    assert clean_name("My Face.zip") == "My Face"


def test_convert_source_builds_valid_bin(tmp_path: Path) -> None:
    src = make_zepp_zip(tmp_path / "demo_face-1-abcdef1234.zip")
    out = tmp_path / "out"
    res = convert_source(src, out)

    assert res["filename"] == "demo_face.bin"
    info = inspect_watchface_bin((out / "demo_face.bin").read_bytes())
    assert info["crc_valid"] and info["size_valid"] and info["within_dm58_limit"]
    names = {b["name"] for b in info["blocks"]}
    assert {
        "Background",
        "Preview",
        "HoursTensDigits",
        "HoursOnesDigits",
        "MinutesTensDigits",
        "MinutesOnesDigits",
        "BatteryChargeDigits",
        "MinutesHand",
    } <= names
    hand = next(b for b in info["blocks"] if b["name"] == "MinutesHand")
    assert hand["arrow_center"] > 0
    # AOD image and BUTTON are not mapped to blocks
    assert any(s["type"] != "TEXT" for s in res["skipped"]) is False or res["skipped"] == []
    assert res["source_screen"] == 480
    assert res["preview_png_b64"]

    # Every block must share uniform dimensions across all frames with zero mismatched buffers
    from app.watchface import _inspect_frame_meta, FRAME_META_SIZE
    raw_bin = (out / "demo_face.bin").read_bytes()
    for blk in info["blocks"]:
        off = blk["start_address"]
        dims = set()
        for _ in range(blk["images_count"]):
            meta = _inspect_frame_meta(raw_bin, off, info["version"])
            assert meta is not None and meta["magic_valid"]
            dims.add((meta["width"], meta["height"]))
            off += FRAME_META_SIZE + meta["compressed_size"]
        assert len(dims) == 1, f"{blk['name']} has mixed frame dims {dims}"


def test_compiled_only_package_is_rejected(tmp_path: Path) -> None:
    src = tmp_path / "compiled.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("watchface/index.bin", b"\x00")
    with pytest.raises(ZeppImportError):
        convert_source(src, tmp_path / "out")
    items = list_sources(tmp_path, tmp_path / "out")
    assert items[0]["supported"] is False


def test_list_and_delete_sources(tmp_path: Path) -> None:
    dl, out = tmp_path / "download", tmp_path / "out"
    dl.mkdir()
    make_zepp_zip(dl / "face_a-1-abcdef1234.zip")
    items = list_sources(dl, out)
    assert [i["name"] for i in items] == ["face_a-1-abcdef1234.zip"]
    assert items[0]["supported"] and not items[0]["converted"]

    convert_source(dl / items[0]["name"], out)
    assert list_sources(dl, out)[0]["converted"] is True

    res = delete_source(dl, out, "face_a-1-abcdef1234.zip")
    assert res["removed_bin"] is True
    assert not (dl / "face_a-1-abcdef1234.zip").exists() and not (out / "face_a.bin").exists()
    with pytest.raises(ZeppImportError):
        delete_source(dl, out, "../etc")
