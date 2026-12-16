"""Unit tests for the offline BLE HCI capture parser (`tools/parse_ble_capture.py`)."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import zipfile

from app.watchface import WatchfaceSpec, build_watchface_bin
from tools.parse_ble_capture import (
    BTSNOOP_EPOCH_OFFSET_US,
    BTSNOOP_MAGIC,
    inspect_bulk_watchface,
    main as cli_main,
    parse_ble_capture,
)


def _wrap_h4_acl(
    conn_handle: int,
    l2cap_cid: int,
    att_pdu: bytes,
    direction_rx: bool,
    ts_offset_us: int = 0,
    pb_flag: int = 0x02,
) -> bytes:
    """Build a single btsnoop H4 record wrapping an ATT PDU inside L2CAP + HCI ACL."""
    l2cap = struct.pack("<HH", len(att_pdu), l2cap_cid) + att_pdu
    return _wrap_h4_acl_raw(conn_handle, l2cap, direction_rx, ts_offset_us, pb_flag)


def _wrap_h4_acl_raw(
    conn_handle: int,
    acl_payload: bytes,
    direction_rx: bool,
    ts_offset_us: int = 0,
    pb_flag: int = 0x02,
) -> bytes:
    handle_flags = (conn_handle & 0x0FFF) | ((pb_flag & 0x03) << 12)
    hci_acl = struct.pack("<HH", handle_flags, len(acl_payload)) + acl_payload
    h4_pkt = b"\x02" + hci_acl
    flags = 0x01 if direction_rx else 0x00
    ts = BTSNOOP_EPOCH_OFFSET_US + 1_700_000_000_000_000 + ts_offset_us
    rec_hdr = struct.pack(">IIIIQ", len(h4_pkt), len(h4_pkt), flags, 0, ts)
    return rec_hdr + h4_pkt


def _build_btsnoop(records: list[bytes]) -> bytes:
    header = struct.pack(">8sII", BTSNOOP_MAGIC, 1, 1002)
    return header + b"".join(records)


def _build_pklg_record(pkt_type: int, acl_payload: bytes, ts_sec: int = 10, ts_usec: int = 500) -> bytes:
    rec_len = 9 + len(acl_payload)
    return struct.pack(">IIIB", rec_len, ts_sec, ts_usec, pkt_type) + acl_payload


def _synthetic_capture_bytes() -> bytes:
    # Read By Type Response (0x09): item_len=7, decl_handle=0x0024, props=0x04, value_handle=0x0025, uuid=0x34f1
    read_by_type_rsp = b"\x09\x07" + struct.pack("<HBHH", 0x0024, 0x04, 0x0025, 0x34F1)
    # Write Command (0x52) to 0x0025: 01e3aaaa
    write_cmd = b"\x52" + struct.pack("<H", 0x0025) + bytes.fromhex("01e3aaaa")
    # Handle Value Notification (0x1B) from 0x0025: 01e3aaaafd63
    notify = b"\x1b" + struct.pack("<H", 0x0025) + bytes.fromhex("01e3aaaafd63")

    records = [
        _wrap_h4_acl(0x0040, 0x0004, read_by_type_rsp, direction_rx=True, ts_offset_us=1000),
        _wrap_h4_acl(0x0040, 0x0004, write_cmd, direction_rx=False, ts_offset_us=2000),
        _wrap_h4_acl(0x0040, 0x0004, notify, direction_rx=True, ts_offset_us=3000),
    ]
    return _build_btsnoop(records)


def test_parse_btsnoop_resolves_34f1_and_extracts_watchface_packets(tmp_path: Path) -> None:
    log_path = tmp_path / "btsnoop_hci.log"
    log_path.write_bytes(_synthetic_capture_bytes())

    report = parse_ble_capture(log_path)

    assert report.capture_format == "btsnoop"
    assert report.total_hci_records == 3
    assert report.total_acl_records == 3
    assert report.total_l2cap_packets == 3
    assert report.total_att_packets == 3

    assert 0x0025 in report.handle_to_uuid
    info = report.handle_to_uuid[0x0025]
    assert info.short_uuid == "0x34f1"
    assert info.uuid == "000034f1-0000-1000-8000-00805f9b34fb"
    assert info.decl_handle == 0x0024
    assert info.properties == 0x04

    assert len(report.packets) == 2

    tx_pkt, rx_pkt = report.packets
    assert tx_pkt.opcode == 0x52
    assert tx_pkt.direction == "TX"
    assert tx_pkt.handle == 0x0025
    assert tx_pkt.short_uuid == "0x34f1"
    assert tx_pkt.uuid == "000034f1-0000-1000-8000-00805f9b34fb"
    assert tx_pkt.payload == bytes.fromhex("01e3aaaa")
    assert tx_pkt.is_watchface_ctrl is True

    assert rx_pkt.opcode == 0x1B
    assert rx_pkt.direction == "RX"
    assert rx_pkt.handle == 0x0025
    assert rx_pkt.short_uuid == "0x34f1"
    assert rx_pkt.payload == bytes.fromhex("01e3aaaafd63")
    assert rx_pkt.is_watchface_ctrl is True

    stats = report.handle_stats[0x0025]
    assert stats.tx_packets == 1
    assert stats.rx_packets == 1
    assert stats.tx_bytes == 4
    assert stats.rx_bytes == 6


def test_parse_bugreport_zip_locates_btsnoop(tmp_path: Path) -> None:
    zip_path = tmp_path / "bugreport.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("bugreport.txt", "dummy header")
        zf.writestr("FS/data/misc/bluetooth/logs/btsnoop_hci.log", _synthetic_capture_bytes())

    report = parse_ble_capture(zip_path)

    assert report.capture_format == "btsnoop"
    assert report.zip_member == "FS/data/misc/bluetooth/logs/btsnoop_hci.log"
    assert report.handle_to_uuid[0x0025].short_uuid == "0x34f1"
    assert [p.payload.hex() for p in report.packets] == ["01e3aaaa", "01e3aaaafd63"]


def test_l2cap_fragmentation_128bit_uuid_and_read_response(tmp_path: Path) -> None:
    # 128-bit UUID e49a25e0-f69a-11e8-8eb2-f2801f1b9fd1 in BLE pure little-endian
    uuid_128_le = bytes.fromhex("e49a25e0f69a11e88eb2f2801f1b9fd1")[::-1]
    svc_rsp = b"\x11\x14" + struct.pack("<HH", 0x0030, 0x0035) + uuid_128_le
    char_rsp = b"\x09\x15" + struct.pack("<HBH", 0x0031, 0x08, 0x0032) + uuid_128_le

    # Fragmented Write Request (0x12) split across two HCI ACL packets (PB=0x02 then PB=0x01)
    att_write = b"\x12" + struct.pack("<H", 0x0032) + b"ABCDEFGHIJKLMNOP"
    l2cap_write = struct.pack("<HH", len(att_write), 0x0004) + att_write
    part1, part2 = l2cap_write[:10], l2cap_write[10:]

    read_req = b"\x0a" + struct.pack("<H", 0x0032)
    read_rsp = b"\x0b" + b"OK"

    records = [
        _wrap_h4_acl(0x0041, 0x0004, svc_rsp, direction_rx=True, ts_offset_us=100),
        _wrap_h4_acl(0x0041, 0x0004, char_rsp, direction_rx=True, ts_offset_us=200),
        _wrap_h4_acl_raw(0x0041, part1, direction_rx=False, ts_offset_us=300, pb_flag=0x02),
        _wrap_h4_acl_raw(0x0041, part2, direction_rx=False, ts_offset_us=400, pb_flag=0x01),
        _wrap_h4_acl(0x0041, 0x0004, read_req, direction_rx=False, ts_offset_us=500),
        _wrap_h4_acl(0x0041, 0x0004, read_rsp, direction_rx=True, ts_offset_us=600),
    ]

    log_path = tmp_path / "frag.log"
    log_path.write_bytes(_build_btsnoop(records))
    report = parse_ble_capture(log_path)

    assert report.handle_to_uuid[0x0032].uuid == "e49a25e0-f69a-11e8-8eb2-f2801f1b9fd1"
    assert len(report.packets) == 2
    assert report.packets[0].opcode == 0x12
    assert report.packets[0].payload == b"ABCDEFGHIJKLMNOP"
    assert report.packets[1].opcode == 0x0B
    assert report.packets[1].handle == 0x0032
    assert report.packets[1].payload == b"OK"


def test_parse_pklg_and_cli_out_dir_watchface_inspection(
    tmp_path: Path,
    capsys: object,
) -> None:
    wf_bin, _ = build_watchface_bin(WatchfaceSpec())
    wrapped_stream = b"\xaa\xbb\xcc\xdd" + wf_bin

    # Emit a .pklg with char declaration on 0x0050 (0x34f1) and chunked writes of wrapped_stream
    char_att = b"\x09\x07" + struct.pack("<HBHH", 0x004F, 0x04, 0x0050, 0x34F1)
    char_acl = struct.pack("<HHHH", 0x2040, 4 + len(char_att), len(char_att), 0x0004) + char_att
    pklg_chunks = [_build_pklg_record(0x03, char_acl)]

    chunk_size = 240
    for off in range(0, len(wrapped_stream), chunk_size):
        att_pdu = b"\x52" + struct.pack("<H", 0x0050) + wrapped_stream[off : off + chunk_size]
        acl = struct.pack("<HHHH", 0x2040, 4 + len(att_pdu), len(att_pdu), 0x0004) + att_pdu
        pklg_chunks.append(_build_pklg_record(0x02, acl))

    pklg_path = tmp_path / "capture.pklg"
    pklg_path.write_bytes(b"".join(pklg_chunks))
    out_dir = tmp_path / "out"

    rc = cli_main([str(pklg_path), "--out-dir", str(out_dir), "--summary-only"])
    assert rc == 0

    captured = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "0x0050" in captured
    assert "0x34f1" in captured
    assert "crc_valid=True" in captured

    trace_path = out_dir / "trace.json"
    bulk_path = out_dir / "bulk_0x0050.bin"
    assert trace_path.is_file()
    assert bulk_path.is_file()
    assert bulk_path.read_bytes() == wrapped_stream

    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    assert trace["bulk_transfer"]["handle"] == "0x0050"
    wf_info = trace["bulk_transfer"]["watchface_inspection"]
    assert 16 in wf_info["signature_466x466_offsets"]
    assert wf_info["embedded_candidates"][0]["header_offset"] == 4
    assert wf_info["embedded_candidates"][0]["crc_valid"] is True

    direct_info = inspect_bulk_watchface(wf_bin)
    assert direct_info["embedded_candidates"][0]["header_offset"] == 0
    assert direct_info["embedded_candidates"][0]["width"] == 466
