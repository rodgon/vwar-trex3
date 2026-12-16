"""Offline BLE capture parser for Android btsnoop/bugreport and Apple PacketLogger logs.

Extracts ATT handles, UUID mappings, control frames (including GloryFitPro `01 e3`
watchface commands), and bulk transfer streams for offline reverse engineering.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import sys
from typing import Any, Iterable, Iterator
import uuid
import zipfile

BTSNOOP_MAGIC = b"btsnoop\x00"
BTSNOOP_HEADER_FORMAT = ">8sII"
BTSNOOP_HEADER_SIZE = 16
BTSNOOP_RECORD_FORMAT = ">IIIIQ"
BTSNOOP_RECORD_SIZE = 24
BTSNOOP_EPOCH_OFFSET_US = 0x00DCDDB30F2F8000

PKLG_RECORD_FORMAT = ">IIIB"
PKLG_RECORD_SIZE = 13

HCI_H4_ACL = 0x02
PKLG_TYPE_ACL_TX = 0x02
PKLG_TYPE_ACL_RX = 0x03

L2CAP_CID_ATT = 0x0004

ATT_FIND_INFO_RSP = 0x05
ATT_READ_BY_TYPE_REQ = 0x08
ATT_READ_BY_TYPE_RSP = 0x09
ATT_READ_REQ = 0x0A
ATT_READ_RSP = 0x0B
ATT_READ_BY_GROUP_TYPE_RSP = 0x11
ATT_WRITE_REQ = 0x12
ATT_NOTIFICATION = 0x1B
ATT_INDICATION = 0x1D
ATT_WRITE_CMD = 0x52

CAPTURED_ATT_OPCODES = frozenset({
    ATT_READ_RSP,
    ATT_WRITE_REQ,
    ATT_NOTIFICATION,
    ATT_INDICATION,
    ATT_WRITE_CMD,
})
WRITE_OPCODES = frozenset({ATT_WRITE_REQ, ATT_WRITE_CMD})

ATT_OPCODE_NAMES: dict[int, str] = {
    ATT_FIND_INFO_RSP: "Find Info Rsp",
    ATT_READ_BY_TYPE_REQ: "Read By Type Req",
    ATT_READ_BY_TYPE_RSP: "Read By Type Rsp",
    ATT_READ_REQ: "Read Req",
    ATT_READ_RSP: "Read Rsp",
    ATT_READ_BY_GROUP_TYPE_RSP: "Read By Group Type Rsp",
    ATT_WRITE_REQ: "Write Req",
    ATT_NOTIFICATION: "Notification",
    ATT_INDICATION: "Indication",
    ATT_WRITE_CMD: "Write Cmd",
}

BT_BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"

KNOWN_UUID_NAMES: dict[str, str] = {
    "00001800-0000-1000-8000-00805f9b34fb": "Generic Access",
    "00001801-0000-1000-8000-00805f9b34fb": "Generic Attribute",
    "0000180a-0000-1000-8000-00805f9b34fb": "Device Information",
    "0000180f-0000-1000-8000-00805f9b34fb": "Battery Service",
    "00002902-0000-1000-8000-00805f9b34fb": "CCCD",
    "000055ff-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Service (0x55ff)",
    "000035f1-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Write (0x35f1)",
    "000035f2-0000-1000-8000-00805f9b34fb": "GloryFitPro CMD Notify (0x35f2)",
    "000056ff-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Service (0x56ff)",
    "000034f1-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Write (0x34f1)",
    "000034f2-0000-1000-8000-00805f9b34fb": "GloryFitPro DATA Notify (0x34f2)",
    "0000ffd0-0000-1000-8000-00805f9b34fb": "Vendor Service (0xffd0)",
    "0000ffd1-0000-1000-8000-00805f9b34fb": "Vendor Char (0xffd1)",
    "0000ffd2-0000-1000-8000-00805f9b34fb": "Vendor Char (0xffd2)",
    "0000ffd3-0000-1000-8000-00805f9b34fb": "Vendor Char (0xffd3)",
    "e49a25f8-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Service (e49a25f8)",
    "e49a25e0-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Char (e49a25e0)",
    "e49a28e1-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Char (e49a28e1)",
    "e49a3001-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Service (e49a3001)",
    "e49a3002-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Char (e49a3002)",
    "e49a3003-f69a-11e8-8eb2-f2801f1b9fd1": "Actions Char (e49a3003)",
}

CONTROL_UUID_PREFIXES: tuple[str, ...] = (
    "000034f1",
    "000034f2",
    "000035f1",
    "000035f2",
    "e49a",
    "0000ffd",
)

ZIP_BTSNOOP_CANDIDATES: tuple[str, ...] = (
    "FS/data/misc/bluetooth/logs/btsnoop_hci.log",
    "btsnoop_hci.log",
    "FS/data/misc/bluetooth/logs/btsnoop_hci.log.last",
    "btsnoop_hci.log.last",
)

WATCHFACE_DIM_SIGNATURE = b"\xd2\x01\xd2\x01"  # 466x466 uint16 LE
WATCHFACE_HEADER_FORMAT = "<4sIIHHBBBBBBBB"
WATCHFACE_HEADER_SIZE = 24
BULK_THRESHOLD_BYTES = 4096
BULK_THRESHOLD_PACKETS = 10


@dataclass(slots=True)
class RawHciRecord:
    """Single HCI record extracted from a btsnoop or PacketLogger stream."""

    index: int
    timestamp_us: int | None
    direction: str
    is_acl: bool
    acl_payload: bytes


@dataclass(slots=True)
class L2capPdu:
    """Reassembled L2CAP PDU."""

    index: int
    timestamp_us: int | None
    direction: str
    conn_handle: int
    cid: int
    payload: bytes


@dataclass(slots=True)
class ServiceRecord:
    """Discovered GATT primary/secondary service handle range."""

    start_handle: int
    end_handle: int
    uuid: str
    short_uuid: str
    name: str


@dataclass(slots=True)
class HandleInfo:
    """ATT handle metadata resolved from GATT discovery PDUs."""

    handle: int
    uuid: str
    short_uuid: str
    name: str
    properties: int | None = None
    decl_handle: int | None = None
    kind: str = "characteristic"


@dataclass(slots=True)
class AttPacket:
    """Captured ATT data packet."""

    index: int
    timestamp_us: int | None
    direction: str
    conn_handle: int
    opcode: int
    opcode_name: str
    handle: int | None
    uuid: str | None
    short_uuid: str | None
    payload: bytes
    is_watchface_ctrl: bool


@dataclass(slots=True)
class HandleStats:
    """Aggregated traffic statistics for one ATT handle."""

    handle: int | None
    uuid: str | None
    short_uuid: str | None
    name: str | None
    tx_packets: int = 0
    rx_packets: int = 0
    tx_bytes: int = 0
    rx_bytes: int = 0
    opcodes: dict[str, int] = field(default_factory=dict)

    @property
    def total_packets(self) -> int:
        """Total TX + RX packets on this handle."""
        return self.tx_packets + self.rx_packets

    @property
    def total_bytes(self) -> int:
        """Total TX + RX payload bytes on this handle."""
        return self.tx_bytes + self.rx_bytes


@dataclass(slots=True)
class CaptureReport:
    """Complete parsed capture summary and extracted ATT trace."""

    source: str
    capture_format: str
    zip_member: str | None
    total_hci_records: int
    total_acl_records: int
    total_l2cap_packets: int
    total_att_packets: int
    services: list[ServiceRecord]
    handle_to_uuid: dict[int, HandleInfo]
    packets: list[AttPacket]
    handle_stats: dict[int | None, HandleStats]
    bulk_handle: int | None
    bulk_stream: bytes


@dataclass(slots=True)
class _L2capBuffer:
    expected_len: int
    cid: int
    direction: str
    conn_handle: int
    index: int
    timestamp_us: int | None
    data: bytearray


def _try_import_inspect_watchface_bin() -> Any | None:
    """Optionally import `app.watchface.inspect_watchface_bin` when available."""
    try:
        from app.watchface import inspect_watchface_bin

        return inspect_watchface_bin
    except ImportError:
        repo_root = Path(__file__).resolve().parent.parent
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        try:
            from app.watchface import inspect_watchface_bin

            return inspect_watchface_bin
        except ImportError:
            return None


def _decode_att_uuid(raw: bytes) -> tuple[str, str]:
    """Decode a 2-byte or 16-byte little-endian ATT UUID into `(full_uuid, short_uuid)`."""
    if len(raw) == 2:
        val = int.from_bytes(raw, "little")
        short = f"0x{val:04x}"
        return f"0000{val:04x}{BT_BASE_UUID_SUFFIX}", short
    if len(raw) == 16:
        # BLE transmits 128-bit UUIDs in pure little-endian byte order (all 16 bytes reversed).
        full = str(uuid.UUID(bytes=raw[::-1])).lower()
        if full.startswith("0000") and full.endswith(BT_BASE_UUID_SUFFIX):
            return full, f"0x{full[4:8]}"
        return full, full[:8]
    raise ValueError(f"Unsupported ATT UUID length: {len(raw)} bytes")


def _describe_uuid(full_uuid: str, short_uuid: str) -> str:
    return KNOWN_UUID_NAMES.get(full_uuid, short_uuid)


def _format_ts(ts_us: int | None) -> str:
    if ts_us is None:
        return "-"
    if ts_us > 946_684_800_000_000:  # >= year 2000 in Unix epoch microseconds
        dt = datetime.fromtimestamp(ts_us / 1_000_000, tz=timezone.utc)
        return dt.strftime("%H:%M:%S.%f")[:-3]
    secs, rem = divmod(ts_us, 1_000_000)
    return f"{secs}.{rem:06d}s"


def _find_zip_log_member(zf: zipfile.ZipFile) -> str:
    names = zf.namelist()
    name_set = set(names)
    for candidate in ZIP_BTSNOOP_CANDIDATES:
        if candidate in name_set:
            return candidate
    for suffix in ("/btsnoop_hci.log", "/btsnoop_hci.log.last", ".pklg"):
        for name in names:
            if name.endswith(suffix):
                return name
    raise FileNotFoundError(
        "No btsnoop_hci.log, btsnoop_hci.log.last, or .pklg found inside zip archive"
    )


def _detect_format(data: bytes, hint_name: str) -> str:
    if data.startswith(BTSNOOP_MAGIC):
        return "btsnoop"
    if hint_name.lower().endswith(".pklg"):
        return "pklg"
    if len(data) >= PKLG_RECORD_SIZE:
        rec_len = struct.unpack_from(">I", data, 0)[0]
        if rec_len >= 9 and 4 + rec_len <= len(data):
            return "pklg"
    raise ValueError(f"Unrecognized BLE capture format for {hint_name}")


def _load_capture_bytes(path: Path) -> tuple[bytes, str, str | None]:
    if not path.is_file():
        raise FileNotFoundError(f"Capture file not found: {path}")
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            member = _find_zip_log_member(zf)
            data = zf.read(member)
        return data, _detect_format(data, member), member
    data = path.read_bytes()
    return data, _detect_format(data, path.name), None


def iter_btsnoop_records(data: bytes) -> Iterator[RawHciRecord]:
    """Yield HCI records from a raw `btsnoop_hci.log` buffer."""
    if len(data) < BTSNOOP_HEADER_SIZE:
        raise ValueError("btsnoop file truncated before 16-byte header")
    magic, version, datalink = struct.unpack_from(BTSNOOP_HEADER_FORMAT, data, 0)
    if magic != BTSNOOP_MAGIC:
        raise ValueError(f"Invalid btsnoop magic: {magic!r}")
    if version != 1:
        raise ValueError(f"Unsupported btsnoop version: {version}")
    if datalink not in (1001, 1002):
        raise ValueError(f"Unsupported btsnoop datalink type: {datalink} (expected 1002 HCI UART H4)")

    offset = BTSNOOP_HEADER_SIZE
    index = 0
    total = len(data)
    while offset + BTSNOOP_RECORD_SIZE <= total:
        _orig_len, incl_len, flags, _drops, raw_ts = struct.unpack_from(
            BTSNOOP_RECORD_FORMAT, data, offset
        )
        offset += BTSNOOP_RECORD_SIZE
        if offset + incl_len > total:
            break
        payload = data[offset : offset + incl_len]
        offset += incl_len

        direction = "TX" if (flags & 0x01) == 0 else "RX"
        ts_us = raw_ts - BTSNOOP_EPOCH_OFFSET_US if raw_ts >= BTSNOOP_EPOCH_OFFSET_US else raw_ts

        if datalink == 1002:
            is_acl = bool(payload) and payload[0] == HCI_H4_ACL
            acl_payload = payload[1:] if is_acl else b""
        else:
            is_acl = (flags & 0x02) == 0
            acl_payload = payload if is_acl else b""

        yield RawHciRecord(
            index=index,
            timestamp_us=ts_us,
            direction=direction,
            is_acl=is_acl,
            acl_payload=acl_payload,
        )
        index += 1


def iter_pklg_records(data: bytes) -> Iterator[RawHciRecord]:
    """Yield HCI records from an Apple PacketLogger `.pklg` buffer."""
    offset = 0
    index = 0
    total = len(data)
    while offset + PKLG_RECORD_SIZE <= total:
        rec_len, ts_sec, ts_usec, pkt_type = struct.unpack_from(PKLG_RECORD_FORMAT, data, offset)
        if rec_len < 9 or offset + 4 + rec_len > total:
            break
        payload_len = rec_len - 9
        payload_start = offset + PKLG_RECORD_SIZE
        payload = data[payload_start : payload_start + payload_len]
        offset = payload_start + payload_len

        ts_us = ts_sec * 1_000_000 + ts_usec
        if pkt_type == PKLG_TYPE_ACL_TX:
            direction, is_acl = "TX", True
        elif pkt_type == PKLG_TYPE_ACL_RX:
            direction, is_acl = "RX", True
        else:
            direction, is_acl = "RX", False

        yield RawHciRecord(
            index=index,
            timestamp_us=ts_us,
            direction=direction,
            is_acl=is_acl,
            acl_payload=payload if is_acl else b"",
        )
        index += 1


def reassemble_l2cap_pdus(records: Iterable[RawHciRecord]) -> tuple[list[L2capPdu], int, int]:
    """Reassemble HCI ACL fragments into complete L2CAP PDUs.

    Returns `(pdus, total_hci_records, total_acl_records)`.
    """
    pdus: list[L2capPdu] = []
    buffers: dict[tuple[int, str], _L2capBuffer] = {}
    total_hci = 0
    total_acl = 0

    for rec in records:
        total_hci += 1
        if not rec.is_acl or len(rec.acl_payload) < 4:
            continue
        total_acl += 1

        handle_flags, acl_len = struct.unpack_from("<HH", rec.acl_payload, 0)
        conn_handle = handle_flags & 0x0FFF
        pb_flag = (handle_flags >> 12) & 0x03
        acl_data = rec.acl_payload[4 : 4 + acl_len]
        key = (conn_handle, rec.direction)

        if pb_flag in (0x00, 0x02, 0x03):
            if len(acl_data) < 4:
                continue
            l2cap_len, cid = struct.unpack_from("<HH", acl_data, 0)
            buf = _L2capBuffer(
                expected_len=l2cap_len,
                cid=cid,
                direction=rec.direction,
                conn_handle=conn_handle,
                index=rec.index,
                timestamp_us=rec.timestamp_us,
                data=bytearray(acl_data[4:]),
            )
            if len(buf.data) >= buf.expected_len:
                pdus.append(
                    L2capPdu(
                        index=buf.index,
                        timestamp_us=buf.timestamp_us,
                        direction=buf.direction,
                        conn_handle=buf.conn_handle,
                        cid=buf.cid,
                        payload=bytes(buf.data[: buf.expected_len]),
                    )
                )
                buffers.pop(key, None)
            else:
                buffers[key] = buf
        elif pb_flag == 0x01 and key in buffers:
            buf = buffers[key]
            buf.data.extend(acl_data)
            if len(buf.data) >= buf.expected_len:
                pdus.append(
                    L2capPdu(
                        index=buf.index,
                        timestamp_us=buf.timestamp_us,
                        direction=buf.direction,
                        conn_handle=buf.conn_handle,
                        cid=buf.cid,
                        payload=bytes(buf.data[: buf.expected_len]),
                    )
                )
                buffers.pop(key, None)

    return pdus, total_hci, total_acl


def _parse_group_type_rsp(
    payload: bytes,
    services: list[ServiceRecord],
    handle_to_uuid: dict[int, HandleInfo],
) -> None:
    if len(payload) < 2:
        return
    item_len = payload[1]
    if item_len not in (6, 20):
        return
    body = payload[2:]
    for pos in range(0, len(body) - item_len + 1, item_len):
        start_h, end_h = struct.unpack_from("<HH", body, pos)
        full_uuid, short_uuid = _decode_att_uuid(body[pos + 4 : pos + item_len])
        name = _describe_uuid(full_uuid, short_uuid)
        services.append(
            ServiceRecord(
                start_handle=start_h,
                end_handle=end_h,
                uuid=full_uuid,
                short_uuid=short_uuid,
                name=name,
            )
        )
        if start_h not in handle_to_uuid:
            handle_to_uuid[start_h] = HandleInfo(
                handle=start_h,
                uuid=full_uuid,
                short_uuid=short_uuid,
                name=name,
                kind="service",
            )


def _parse_read_by_type_rsp(
    payload: bytes,
    pending_type_uuid: str | None,
    handle_to_uuid: dict[int, HandleInfo],
) -> None:
    if len(payload) < 2:
        return
    if pending_type_uuid is not None and pending_type_uuid != "0x2803":
        return
    item_len = payload[1]
    if item_len not in (7, 21):
        return
    body = payload[2:]
    for pos in range(0, len(body) - item_len + 1, item_len):
        decl_h, props, value_h = struct.unpack_from("<HBH", body, pos)
        if value_h == 0 or value_h <= decl_h:
            continue
        full_uuid, short_uuid = _decode_att_uuid(body[pos + 5 : pos + item_len])
        handle_to_uuid[value_h] = HandleInfo(
            handle=value_h,
            uuid=full_uuid,
            short_uuid=short_uuid,
            name=_describe_uuid(full_uuid, short_uuid),
            properties=props,
            decl_handle=decl_h,
            kind="characteristic",
        )


def _parse_find_info_rsp(payload: bytes, handle_to_uuid: dict[int, HandleInfo]) -> None:
    if len(payload) < 2:
        return
    fmt = payload[1]
    item_len = 4 if fmt == 1 else 18 if fmt == 2 else 0
    if item_len == 0:
        return
    body = payload[2:]
    for pos in range(0, len(body) - item_len + 1, item_len):
        attr_h = struct.unpack_from("<H", body, pos)[0]
        if attr_h in handle_to_uuid:
            continue
        full_uuid, short_uuid = _decode_att_uuid(body[pos + 2 : pos + item_len])
        handle_to_uuid[attr_h] = HandleInfo(
            handle=attr_h,
            uuid=full_uuid,
            short_uuid=short_uuid,
            name=_describe_uuid(full_uuid, short_uuid),
            kind="descriptor",
        )


def _decode_att_pdus(
    pdus: Iterable[L2capPdu],
) -> tuple[int, list[ServiceRecord], dict[int, HandleInfo], list[AttPacket]]:
    total_att = 0
    services: list[ServiceRecord] = []
    handle_to_uuid: dict[int, HandleInfo] = {}
    packets: list[AttPacket] = []
    pending_read_by_type: dict[int, str] = {}
    pending_read_handle: dict[int, int] = {}

    for pdu in pdus:
        if pdu.cid != L2CAP_CID_ATT or not pdu.payload:
            continue
        total_att += 1
        opcode = pdu.payload[0]

        if opcode == ATT_READ_BY_TYPE_REQ and len(pdu.payload) >= 7:
            _, short_uuid = _decode_att_uuid(pdu.payload[5:])
            pending_read_by_type[pdu.conn_handle] = short_uuid
            continue
        if opcode == ATT_READ_BY_TYPE_RSP:
            _parse_read_by_type_rsp(
                pdu.payload,
                pending_read_by_type.pop(pdu.conn_handle, None),
                handle_to_uuid,
            )
            continue
        if opcode == ATT_READ_BY_GROUP_TYPE_RSP:
            _parse_group_type_rsp(pdu.payload, services, handle_to_uuid)
            continue
        if opcode == ATT_FIND_INFO_RSP:
            _parse_find_info_rsp(pdu.payload, handle_to_uuid)
            continue
        if opcode == ATT_READ_REQ and len(pdu.payload) >= 3:
            pending_read_handle[pdu.conn_handle] = struct.unpack_from("<H", pdu.payload, 1)[0]
            continue

        if opcode not in CAPTURED_ATT_OPCODES:
            continue

        if opcode == ATT_READ_RSP:
            handle = pending_read_handle.pop(pdu.conn_handle, None)
            value = pdu.payload[1:]
        elif len(pdu.payload) >= 3:
            handle = struct.unpack_from("<H", pdu.payload, 1)[0]
            value = pdu.payload[3:]
        else:
            continue

        info = handle_to_uuid.get(handle) if handle is not None else None
        packets.append(
            AttPacket(
                index=pdu.index,
                timestamp_us=pdu.timestamp_us,
                direction=pdu.direction,
                conn_handle=pdu.conn_handle,
                opcode=opcode,
                opcode_name=ATT_OPCODE_NAMES.get(opcode, f"0x{opcode:02x}"),
                handle=handle,
                uuid=info.uuid if info else None,
                short_uuid=info.short_uuid if info else None,
                payload=value,
                is_watchface_ctrl=value.startswith(b"\x01\xe3"),
            )
        )

    for pkt in packets:
        if pkt.handle is not None and pkt.uuid is None and pkt.handle in handle_to_uuid:
            info = handle_to_uuid[pkt.handle]
            pkt.uuid = info.uuid
            pkt.short_uuid = info.short_uuid

    return total_att, services, handle_to_uuid, packets


def _build_handle_stats(
    packets: Iterable[AttPacket],
    handle_to_uuid: dict[int, HandleInfo],
) -> dict[int | None, HandleStats]:
    stats: dict[int | None, HandleStats] = {}
    for pkt in packets:
        entry = stats.get(pkt.handle)
        if entry is None:
            info = handle_to_uuid.get(pkt.handle) if pkt.handle is not None else None
            entry = HandleStats(
                handle=pkt.handle,
                uuid=info.uuid if info else pkt.uuid,
                short_uuid=info.short_uuid if info else pkt.short_uuid,
                name=info.name if info else None,
            )
            stats[pkt.handle] = entry
        if pkt.direction == "TX":
            entry.tx_packets += 1
            entry.tx_bytes += len(pkt.payload)
        else:
            entry.rx_packets += 1
            entry.rx_bytes += len(pkt.payload)
        entry.opcodes[pkt.opcode_name] = entry.opcodes.get(pkt.opcode_name, 0) + 1
    return stats


def _extract_bulk_stream(packets: Iterable[AttPacket]) -> tuple[int | None, bytes, int, int]:
    write_chunks: dict[int, list[bytes]] = {}
    write_bytes: dict[int, int] = {}
    for pkt in packets:
        if pkt.opcode in WRITE_OPCODES and pkt.handle is not None:
            write_chunks.setdefault(pkt.handle, []).append(pkt.payload)
            write_bytes[pkt.handle] = write_bytes.get(pkt.handle, 0) + len(pkt.payload)

    if not write_bytes:
        return None, b"", 0, 0

    bulk_handle = max(
        write_bytes,
        key=lambda h: (write_bytes[h], len(write_chunks[h])),
    )
    chunks = write_chunks[bulk_handle]
    return bulk_handle, b"".join(chunks), write_bytes[bulk_handle], len(chunks)


def _is_bulk_write_packet(
    pkt: AttPacket,
    bulk_handle: int | None,
    bulk_bytes: int,
    bulk_count: int,
) -> bool:
    if bulk_handle is None:
        return False
    if bulk_bytes < BULK_THRESHOLD_BYTES or bulk_count < BULK_THRESHOLD_PACKETS:
        return False
    return (
        pkt.handle == bulk_handle
        and pkt.opcode in WRITE_OPCODES
        and not pkt.is_watchface_ctrl
    )


def _is_control_packet(pkt: AttPacket, is_bulk: bool) -> bool:
    if is_bulk:
        return False
    if pkt.is_watchface_ctrl or pkt.uuid is None:
        return True
    uuid_lower = pkt.uuid.lower()
    return any(uuid_lower.startswith(prefix) for prefix in CONTROL_UUID_PREFIXES)


def parse_ble_capture(path: str | Path) -> CaptureReport:
    """Parse a `.log`, `.zip`, or `.pklg` BLE capture into a structured `CaptureReport`."""
    capture_path = Path(path)
    raw_bytes, capture_format, zip_member = _load_capture_bytes(capture_path)
    records = (
        iter_btsnoop_records(raw_bytes)
        if capture_format == "btsnoop"
        else iter_pklg_records(raw_bytes)
    )
    pdus, total_hci, total_acl = reassemble_l2cap_pdus(records)
    total_att, services, handle_to_uuid, packets = _decode_att_pdus(pdus)
    handle_stats = _build_handle_stats(packets, handle_to_uuid)
    bulk_handle, bulk_stream, _, _ = _extract_bulk_stream(packets)

    return CaptureReport(
        source=str(capture_path),
        capture_format=capture_format,
        zip_member=zip_member,
        total_hci_records=total_hci,
        total_acl_records=total_acl,
        total_l2cap_packets=len(pdus),
        total_att_packets=total_att,
        services=services,
        handle_to_uuid=handle_to_uuid,
        packets=packets,
        handle_stats=handle_stats,
        bulk_handle=bulk_handle,
        bulk_stream=bulk_stream,
    )


def _inspect_slice(data: bytes, inspect_fn: Any | None) -> dict[str, Any] | None:
    if len(data) < WATCHFACE_HEADER_SIZE:
        return None
    opaque_raw, payload_size, crc32, width, height, _f0, _f1, _f2, version, block_count, *_ = (
        struct.unpack_from(WATCHFACE_HEADER_FORMAT, data, 0)
    )
    if inspect_fn is not None:
        candidate = data
        if 0 < payload_size <= len(data) - WATCHFACE_HEADER_SIZE:
            candidate = data[: WATCHFACE_HEADER_SIZE + payload_size]
        try:
            summary = inspect_fn(candidate)
            return {
                "inspector": "app.watchface.inspect_watchface_bin",
                "opaque_id": summary.get("opaque_id"),
                "file_size": summary.get("file_size"),
                "payload_size": summary.get("payload_size"),
                "size_valid": summary.get("size_valid"),
                "crc32_hex": summary.get("crc32_hex"),
                "crc_valid": summary.get("crc_valid"),
                "width": summary.get("width"),
                "height": summary.get("height"),
                "version": summary.get("version"),
                "block_count": summary.get("block_count"),
                "compression_methods": summary.get("compression_methods"),
                "terminator_present": summary.get("terminator_present"),
            }
        except ValueError:
            pass
    return {
        "inspector": "stdlib_header",
        "opaque_id": opaque_raw.decode("latin-1"),
        "file_size": len(data),
        "payload_size": payload_size,
        "size_valid": (len(data) - WATCHFACE_HEADER_SIZE) == payload_size,
        "crc32_hex": f"0x{crc32:08x}",
        "width": width,
        "height": height,
        "version": version,
        "block_count": block_count,
    }


def inspect_bulk_watchface(bulk_stream: bytes) -> dict[str, Any]:
    """Inspect a bulk write stream directly or locate embedded `466x466` (`d2 01 d2 01`) headers."""
    inspect_fn = _try_import_inspect_watchface_bin()
    signature_offsets: list[int] = []
    pos = 0
    while True:
        found = bulk_stream.find(WATCHFACE_DIM_SIGNATURE, pos)
        if found == -1:
            break
        signature_offsets.append(found)
        pos = found + 1

    candidates: list[dict[str, Any]] = []
    checked_header_offsets: set[int] = set()
    for sig_offset in signature_offsets:
        if sig_offset < 12:
            continue
        hdr_offset = sig_offset - 12
        checked_header_offsets.add(hdr_offset)
        parsed = _inspect_slice(bulk_stream[hdr_offset:], inspect_fn)
        if parsed is not None:
            parsed["header_offset"] = hdr_offset
            parsed["signature_offset"] = sig_offset
            candidates.append(parsed)

    candidates.sort(
        key=lambda c: (bool(c.get("crc_valid")), bool(c.get("size_valid"))),
        reverse=True,
    )
    direct = _inspect_slice(bulk_stream, inspect_fn) if 0 not in checked_header_offsets else None
    return {
        "stream_bytes": len(bulk_stream),
        "signature_466x466_offsets": signature_offsets,
        "direct_offset_0": direct,
        "embedded_candidates": candidates,
    }


def _select_display_packets(
    packets: list[AttPacket],
    limit: int | None,
) -> tuple[list[tuple[int, AttPacket]], int]:
    """Select first 40 and last 20 packets (or up to `--limit N`), returning `(indexed, omitted)`."""
    total = len(packets)
    if total == 0:
        return [], 0
    if limit is None:
        head_n, tail_n = 40, 20
    elif limit <= 0:
        return [], total
    elif limit <= 40:
        head_n, tail_n = limit, 0
    else:
        tail_n = 20
        head_n = limit - tail_n

    if total <= head_n + tail_n:
        return list(enumerate(packets)), 0

    head = [(i, packets[i]) for i in range(head_n)]
    tail_start = total - tail_n
    tail = [(i, packets[i]) for i in range(tail_start, total)] if tail_n > 0 else []
    omitted = tail_start - head_n
    return head + tail, omitted


def _format_packet_line(seq: int, pkt: AttPacket) -> str:
    h_str = f"0x{pkt.handle:04x}" if pkt.handle is not None else "0x????"
    u_str = pkt.short_uuid or "-"
    wf_tag = " [WF_CTRL 01 e3]" if pkt.is_watchface_ctrl else ""
    hex_preview = pkt.payload[:48].hex(" ")
    suffix = " ..." if len(pkt.payload) > 48 else ""
    return (
        f"  #{seq:<4} idx={pkt.index:<6} {_format_ts(pkt.timestamp_us):<13} "
        f"{pkt.direction:<2} {pkt.opcode_name:<12} h={h_str} ({u_str:<8}) "
        f"len={len(pkt.payload):<3}{wf_tag} | {hex_preview}{suffix}"
    )


def _export_outputs(
    report: CaptureReport,
    out_dir: Path,
    bulk_write_bytes: int,
    bulk_write_count: int,
) -> tuple[Path, Path | None, dict[str, Any] | None]:
    out_dir.mkdir(parents=True, exist_ok=True)

    bulk_path: Path | None = None
    watchface_info: dict[str, Any] | None = None
    if report.bulk_handle is not None and report.bulk_stream:
        bulk_path = out_dir / f"bulk_0x{report.bulk_handle:04x}.bin"
        bulk_path.write_bytes(report.bulk_stream)
        watchface_info = inspect_bulk_watchface(report.bulk_stream)

    trace_payload: dict[str, Any] = {
        "source": report.source,
        "capture_format": report.capture_format,
        "zip_member": report.zip_member,
        "totals": {
            "hci_records": report.total_hci_records,
            "acl_records": report.total_acl_records,
            "l2cap_pdus": report.total_l2cap_packets,
            "att_pdus": report.total_att_packets,
            "captured_att_packets": len(report.packets),
        },
        "services": [asdict(svc) for svc in report.services],
        "handle_to_uuid": {
            f"0x{h:04x}": asdict(info) for h, info in sorted(report.handle_to_uuid.items())
        },
        "per_handle_stats": [
            {
                "handle": f"0x{st.handle:04x}" if st.handle is not None else None,
                "uuid": st.uuid,
                "short_uuid": st.short_uuid,
                "name": st.name,
                "tx_packets": st.tx_packets,
                "rx_packets": st.rx_packets,
                "tx_bytes": st.tx_bytes,
                "rx_bytes": st.rx_bytes,
                "total_packets": st.total_packets,
                "total_bytes": st.total_bytes,
                "opcodes": st.opcodes,
            }
            for st in sorted(
                report.handle_stats.values(),
                key=lambda item: (item.total_bytes, item.total_packets),
                reverse=True,
            )
        ],
        "bulk_transfer": {
            "handle": f"0x{report.bulk_handle:04x}" if report.bulk_handle is not None else None,
            "bytes": len(report.bulk_stream),
            "file": str(bulk_path) if bulk_path else None,
            "watchface_inspection": watchface_info,
        },
        "packets": [
            {
                "index": pkt.index,
                "timestamp_us": pkt.timestamp_us,
                "direction": pkt.direction,
                "conn_handle": f"0x{pkt.conn_handle:04x}",
                "opcode": f"0x{pkt.opcode:02x}",
                "opcode_name": pkt.opcode_name,
                "handle": f"0x{pkt.handle:04x}" if pkt.handle is not None else None,
                "uuid": pkt.uuid,
                "short_uuid": pkt.short_uuid,
                "length": len(pkt.payload),
                "hex": pkt.payload.hex(),
                "is_watchface_ctrl": pkt.is_watchface_ctrl,
                "is_bulk": _is_bulk_write_packet(
                    pkt, report.bulk_handle, bulk_write_bytes, bulk_write_count
                ),
            }
            for pkt in report.packets
        ],
    }

    trace_path = out_dir / "trace.json"
    trace_path.write_text(json.dumps(trace_payload, indent=2), encoding="utf-8")
    return trace_path, bulk_path, watchface_info


def _print_report(
    report: CaptureReport,
    summary_only: bool,
    limit: int | None,
    bulk_write_bytes: int,
    bulk_write_count: int,
) -> None:
    src_extra = f" (member: {report.zip_member})" if report.zip_member else ""
    print(f"Capture: {report.source} [{report.capture_format}]{src_extra}")
    print(
        f"Totals: HCI={report.total_hci_records}, ACL={report.total_acl_records}, "
        f"L2CAP={report.total_l2cap_packets}, ATT={report.total_att_packets}, "
        f"Captured={len(report.packets)}"
    )

    print("\nDiscovered Handle -> UUID Table:")
    if not report.handle_to_uuid:
        print("  (none discovered in capture)")
    else:
        for h, info in sorted(report.handle_to_uuid.items()):
            props_str = f" props=0x{info.properties:02x}" if info.properties is not None else ""
            print(f"  0x{h:04x} -> {info.uuid} ({info.name}) [{info.kind}{props_str}]")

    print("\nPer-Handle Traffic:")
    if not report.handle_stats:
        print("  (no ATT data packets captured)")
    else:
        for st in sorted(
            report.handle_stats.values(),
            key=lambda item: (item.total_bytes, item.total_packets),
            reverse=True,
        ):
            h_str = f"0x{st.handle:04x}" if st.handle is not None else "0x????"
            u_str = st.short_uuid or "-"
            bulk_tag = " [BULK]" if st.handle == report.bulk_handle and bulk_write_bytes >= BULK_THRESHOLD_BYTES else ""
            print(
                f"  {h_str} ({u_str:<8}) | pkts={st.total_packets:<5} "
                f"(TX={st.tx_packets}, RX={st.rx_packets}) | "
                f"bytes={st.total_bytes:<7} (TX={st.tx_bytes}, RX={st.rx_bytes}){bulk_tag}"
            )

    if summary_only:
        return

    control_packets = [
        pkt
        for pkt in report.packets
        if _is_control_packet(
            pkt,
            _is_bulk_write_packet(pkt, report.bulk_handle, bulk_write_bytes, bulk_write_count),
        )
    ]
    selected, omitted = _select_display_packets(control_packets, limit)
    print(f"\nNon-Bulk Control Packets (total={len(control_packets)}, showing={len(selected)}):")
    if not selected:
        print("  (none)")
        return

    prev_seq = -1
    for seq, pkt in selected:
        if omitted > 0 and prev_seq >= 0 and seq > prev_seq + 1:
            print(f"  ... ({omitted} control packets omitted) ...")
        print(_format_packet_line(seq, pkt))
        prev_seq = seq


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for parsing BLE HCI captures."""
    parser = argparse.ArgumentParser(
        description="Parse Android btsnoop/bugreport or Apple PacketLogger BLE captures."
    )
    parser.add_argument("path", type=Path, help="Path to btsnoop_hci.log, bugreport .zip, or .pklg")
    parser.add_argument("--out-dir", type=Path, default=None, help="Save trace.json and bulk_<handle>.bin")
    parser.add_argument("--summary-only", action="store_true", help="Print totals and handle tables only")
    parser.add_argument("--limit", type=int, default=None, help="Max non-bulk control packets to print")
    args = parser.parse_args(argv)

    report = parse_ble_capture(args.path)
    _, _, bulk_write_bytes, bulk_write_count = _extract_bulk_stream(report.packets)
    _print_report(report, args.summary_only, args.limit, bulk_write_bytes, bulk_write_count)

    if args.out_dir is not None:
        trace_path, bulk_path, watchface_info = _export_outputs(
            report, args.out_dir, bulk_write_bytes, bulk_write_count
        )
        print(f"\nSaved trace: {trace_path}")
        if bulk_path is not None:
            print(f"Saved bulk stream: {bulk_path} ({len(report.bulk_stream)} bytes)")
        if watchface_info is not None:
            sigs = [f"0x{off:x}" for off in watchface_info["signature_466x466_offsets"]]
            print(f"466x466 (d2 01 d2 01) signatures: {sigs or 'none'}")
            display_cands = [
                c
                for c in watchface_info["embedded_candidates"]
                if c.get("crc_valid") or c.get("size_valid")
            ] or watchface_info["embedded_candidates"][:3]
            for cand in display_cands:
                print(
                    f"  Embedded watchface @0x{cand['header_offset']:x}: "
                    f"id={cand.get('opaque_id')!r} {cand.get('width')}x{cand.get('height')} "
                    f"blocks={cand.get('block_count')} crc_valid={cand.get('crc_valid')} "
                    f"size_valid={cand.get('size_valid')}"
                )
            direct = watchface_info.get("direct_offset_0")
            if direct is not None and (direct.get("crc_valid") or direct.get("size_valid")):
                print(
                    f"  Direct watchface @0x0: id={direct.get('opaque_id')!r} "
                    f"{direct.get('width')}x{direct.get('height')} "
                    f"blocks={direct.get('block_count')} crc_valid={direct.get('crc_valid')} "
                    f"size_valid={direct.get('size_valid')}"
                )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
