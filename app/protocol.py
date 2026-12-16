"""GloryFitPro BLE protocol encoder, chunk reassembler, and decoder for DM58 (ATS3085L)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import time
from typing import Any

# GATT Services & Characteristics verified on DM58 hardware (78:02:B7:75:8C:53)
UUID_SERVICE_CMD = "000055ff-0000-1000-8000-00805f9b34fb"
UUID_CHAR_CMD_WRITE = "000035f1-0000-1000-8000-00805f9b34fb"
UUID_CHAR_CMD_NOTIFY = "000035f2-0000-1000-8000-00805f9b34fb"

UUID_SERVICE_DATA = "000056ff-0000-1000-8000-00805f9b34fb"
UUID_CHAR_DATA_WRITE = "000034f1-0000-1000-8000-00805f9b34fb"
UUID_CHAR_DATA_NOTIFY = "000034f2-0000-1000-8000-00805f9b34fb"

UUID_SERVICE_VENDOR_FFD0 = "0000ffd0-0000-1000-8000-00805f9b34fb"
UUID_CHAR_FFD1 = "0000ffd1-0000-1000-8000-00805f9b34fb"
UUID_CHAR_FFD2 = "0000ffd2-0000-1000-8000-00805f9b34fb"
UUID_CHAR_FFD3 = "0000ffd3-0000-1000-8000-00805f9b34fb"

UUID_SERVICE_ACTIONS_25F8 = "e49a25f8-f69a-11e8-8eb2-f2801f1b9fd1"
UUID_CHAR_ACTIONS_25E0 = "e49a25e0-f69a-11e8-8eb2-f2801f1b9fd1"
UUID_CHAR_ACTIONS_28E1 = "e49a28e1-f69a-11e8-8eb2-f2801f1b9fd1"

UUID_SERVICE_ACTIONS_3001 = "e49a3001-f69a-11e8-8eb2-f2801f1b9fd1"
UUID_CHAR_ACTIONS_3002 = "e49a3002-f69a-11e8-8eb2-f2801f1b9fd1"
UUID_CHAR_ACTIONS_3003 = "e49a3003-f69a-11e8-8eb2-f2801f1b9fd1"

# Primary notify channels that do not require classic pairing
PRIMARY_NOTIFY_UUIDS: tuple[str, ...] = (
    UUID_CHAR_DATA_NOTIFY,
    UUID_CHAR_CMD_NOTIFY,
)

PKT_HEADER = 0x01
PKT_TERMINATOR = 0xFD

MODE_GET = 0xAA
MODE_SET = 0xAB
MODE_REPORT = 0xAC

CMD_BATTERY = 0xA2
CMD_TIME = 0xA3
CMD_DEVICE_INFO = 0xA4
CMD_DEVICE_CONTROL = 0xA5
CMD_NOTIFICATION = 0xB0
CMD_STATUS_B2 = 0xB2
CMD_CONTACTS = 0xC0
CMD_ACTIVITY_DAY = 0xC3
CMD_SCHEDULE = 0xC4
CMD_ALARM = 0xC7
CMD_WEATHER = 0xE0
CMD_MUSIC_CONTROL = 0xE2
CMD_WATCHFACE = 0xE3
CMD_WATCHFACE_DATA = 0xE4

WATCHFACE_CHUNK_SIZE = 238
WATCHFACE_FLOW_SECTOR_BYTES = 4096

WATCHFACE_STATUS_CODES: dict[int, str] = {
    0x01: "SUCCESS",
    0x02: "READY",
    0x03: "CANCELLED",
    0x04: "CRC_FAIL",
    0x05: "TOO_BIG",
    0x06: "RESEND",
    0x07: "CONTINUE",
    0x08: "FACE_LIMIT_REACHED",
}


def parse_watch_mtu_from_34f1(data: bytes) -> int | None:
    """Parse watch-side internal phone MTU from the 20-byte 0x34F1 GATT read."""
    if len(data) < 2:
        return None
    val = int.from_bytes(data[:2], "big")
    if 17 <= val <= 517:
        return val
    return None


def compute_watchface_chunk_size(watch_mtu: int | None) -> int:
    """Compute safe 0xE4 watchface chunk payload size (`watch_mtu - 6`, clamped to 11..238)."""
    if watch_mtu is None:
        return WATCHFACE_CHUNK_SIZE
    return max(11, min(WATCHFACE_CHUNK_SIZE, watch_mtu - 6))

FIELD_MAC = 0x01
FIELD_MODEL = 0x02
FIELD_DEVICE_CODE = 0x03
FIELD_HW_VERSION = 0x08
FIELD_SW_SHORT = 0x09
FIELD_VENDOR_ID = 0x0D
FIELD_FIRMWARE = 0x15
FIELD_BATTERY = 0x16
FIELD_DAY_METRICS = 0x0C

SUBFIELD_CALORIES = 0x01
SUBFIELD_DISTANCE_M = 0x02
SUBFIELD_STEPS = 0x05

MUSIC_EVENTS: dict[int, str] = {
    0x01: "PLAY",
    0x02: "PAUSE",
    0x03: "PREVIOUS",
    0x04: "NEXT",
    0x05: "VOLUME_UP",
    0x06: "VOLUME_DOWN",
}

WEATHER_CONDITIONS: dict[str, int] = {
    "clear": 0,
    "partly_cloudy": 1,
    "cloudy": 2,
    "light_rain": 3,
    "thunderstorm": 4,
    "hail": 6,
    "rain": 7,
    "heavy_rain": 8,
    "showers": 10,
    "light_snow": 14,
    "snow": 15,
    "heavy_snow": 16,
    "fog": 18,
    "sleet": 19,
}


@dataclass
class AlarmEntry:
    """Single watch alarm slot (1..5)."""

    slot: int
    hour: int
    minute: int
    enabled: bool = True
    weekday_mask: int = 0  # bit0=Sun .. bit6=Sat


@dataclass
class ContactEntry:
    """Quick contact synced to the watch (up to 20 slots)."""

    name: str
    number: str


@dataclass
class WeatherPayload:
    """Weather snapshot to display on the watch."""

    city: str
    temp_c: int
    high_c: int
    low_c: int
    humidity: int = 50
    uv_index: int = 2
    condition: str = "clear"
    timestamp: int | None = None


@dataclass
class HourlyForecastEntry:
    """Single hourly forecast slot for `CMD_WEATHER`."""

    timestamp: int
    temp_c: int
    condition: str = "clear"


@dataclass
class DailyForecastEntry:
    """Single daily forecast slot with solar/lunar timestamps for `CMD_WEATHER`."""

    day_start_ts: int
    high_c: int
    low_c: int
    humidity: int = 50
    condition: str = "clear"
    sunrise_ts: int | None = None
    sunset_ts: int | None = None
    moonrise_ts: int | None = None
    moonset_ts: int | None = None


@dataclass
class DecodedEvent:
    """Structured event parsed from an incoming BLE notification or reassembled stream."""

    kind: str
    cmd: int | None = None
    data: dict[str, Any] = field(default_factory=dict)
    raw_hex: str = ""


def _xor_checksum(packets: list[bytes]) -> int:
    xor = 0
    for pkt in packets:
        for b in pkt:
            xor ^= b
    return xor & 0xFF


def _hi(val: int) -> int:
    return (val >> 8) & 0xFF


def _lo(val: int) -> int:
    return val & 0xFF


def _utf16be(text: str, max_chars: int) -> bytes:
    return (text or "")[:max_chars].encode("utf-16-be")


def _encode_tlv_stream(cmd: int, body: bytes, max_slice: int = 239) -> list[bytes]:
    """Split a TLV body into GloryFitPro chunked frames + XOR terminator."""
    frames: list[bytes] = []
    if not body:
        frames.append(bytes([PKT_HEADER, cmd, MODE_SET, MODE_SET, 0x00]))
    else:
        offset = 0
        idx = 0
        while offset < len(body):
            end = min(offset + max_slice, len(body))
            frames.append(bytes([PKT_HEADER, cmd, MODE_SET, MODE_SET, idx & 0xFF]) + body[offset:end])
            offset = end
            idx += 1
    terminator = bytes([PKT_HEADER, cmd, MODE_SET, MODE_SET, PKT_TERMINATOR, _xor_checksum(frames)])
    frames.append(terminator)
    return frames


def build_get_all(cmd: int) -> bytes:
    """Build a read-all request (`01 CMD aa aa`)."""
    return bytes([PKT_HEADER, cmd & 0xFF, MODE_GET, MODE_GET])


def build_enable_find_phone(enabled: bool = True) -> bytes:
    """Enable/disable the 'Find Phone' button on the watch."""
    return bytes([PKT_HEADER, CMD_DEVICE_CONTROL, MODE_SET, 0x0A, 0x01, 0x01 if enabled else 0x00])


def build_find_watch(start: bool = True) -> bytes:
    """Trigger or stop watch vibration/ring ('Find Device')."""
    return bytes([PKT_HEADER, CMD_DEVICE_CONTROL, MODE_SET, 0x04, 0x01, 0x01 if start else 0x00])


def build_set_time(dt: datetime | None = None) -> bytes:
    """Build time + timezone sync packet (`CMD_TIME`)."""
    local_dt = dt.astimezone() if dt else datetime.now().astimezone()
    epoch = int(local_dt.timestamp())
    utc_offset = local_dt.utcoffset()
    offset_minutes = int(utc_offset.total_seconds() // 60) if utc_offset else 0
    tz_sign = 0x80 if offset_minutes >= 0 else 0x00
    tz_hours = abs(offset_minutes) // 60
    tz_mins = abs(offset_minutes) % 60
    return bytes([
        PKT_HEADER,
        CMD_TIME,
        0x01,
        0x04,
        *epoch.to_bytes(4, "big", signed=False),
        0x10,
        0x02,
        tz_sign | (tz_hours & 0x7F),
        tz_mins,
    ])


def build_notification(title: str, body: str, app_icon: int = 0x04) -> list[bytes]:
    """Build notification frames (`CMD_NOTIFICATION`), returning [data_pkt, terminator]."""
    title_bytes = _utf16be(title, 32)
    body_bytes = _utf16be(body, 60)
    payload = bytearray()
    payload.extend([MODE_SET, 0x03, len(body_bytes)])
    payload.extend(body_bytes)
    payload.extend([MODE_SET, 0x07, len(title_bytes)])
    payload.extend(title_bytes)
    payload.extend([MODE_SET, 0x08, 0x01, app_icon & 0xFF])
    payload.extend([MODE_SET, 0x09, 0x01, 0x01])
    return _encode_tlv_stream(CMD_NOTIFICATION, bytes(payload))


def build_music_info(
    artist: str,
    track: str,
    playing: bool = True,
    vol_current: int = 8,
    vol_max: int = 15,
) -> list[bytes]:
    """Push currently playing media metadata + playback icon + volume bar."""
    artist_bytes = _utf16be(artist, 32)
    track_bytes = _utf16be(track, 48)
    vol_max_clamped = max(1, min(63, vol_max))
    vol_cur_clamped = max(0, min(vol_max_clamped, vol_current))
    payload = bytearray()
    payload.extend([MODE_SET, 0x01, len(artist_bytes)])
    payload.extend(artist_bytes)
    payload.extend([MODE_SET, 0x02, len(track_bytes)])
    payload.extend(track_bytes)
    payload.extend([MODE_SET, 0x03, 0x01, 0x03 if playing else 0x02])
    payload.extend([MODE_SET, 0x04, 0x01, vol_max_clamped])
    payload.extend([MODE_SET, 0x05, 0x01, vol_cur_clamped])
    return _encode_tlv_stream(CMD_MUSIC_CONTROL, bytes(payload))


def build_alarms(alarms: list[AlarmEntry]) -> list[bytes]:
    """Build alarm configuration frames (`CMD_ALARM`)."""
    payload = bytearray()
    for i, alarm in enumerate(alarms[:5]):
        idx = alarm.slot if 1 <= alarm.slot <= 5 else (i + 1)
        payload.extend([MODE_SET, 0x01, 0x02, idx, idx])
        payload.extend([MODE_SET, 0x02, 0x02, idx, alarm.weekday_mask & 0x7F])
        payload.extend([MODE_SET, 0x03, 0x02, idx, 0x01 if alarm.enabled else 0x00])
        payload.extend([MODE_SET, 0x04, 0x03, idx, alarm.hour % 24, alarm.minute % 60])
        payload.extend([MODE_SET, 0x05, 0x01, idx])
    return _encode_tlv_stream(CMD_ALARM, bytes(payload))


def build_weather(weather: WeatherPayload) -> list[bytes]:
    """Build current weather packet frames (`CMD_WEATHER`)."""
    city_bytes = _utf16be(weather.city, 24)
    ts = weather.timestamp if weather.timestamp is not None else int(datetime.now().timestamp())
    cond_code = WEATHER_CONDITIONS.get(weather.condition, 0)
    humidity = max(0, min(100, weather.humidity))
    uv = max(0, min(15, weather.uv_index))

    payload = bytearray()
    payload.extend([MODE_SET, 0x05, len(city_bytes)])
    payload.extend(city_bytes)
    payload.extend([MODE_SET, 0x06, 0x02, _hi(weather.temp_c), _lo(weather.temp_c)])
    payload.extend([MODE_SET, 0x07, 0x02, _hi(weather.high_c), _lo(weather.high_c)])
    payload.extend([MODE_SET, 0x08, 0x02, _hi(weather.low_c), _lo(weather.low_c)])
    payload.extend([MODE_SET, 0x0A, 0x01, uv])
    payload.extend([MODE_SET, 0x0B, 0x04, *ts.to_bytes(4, "big", signed=False)])
    payload.extend([MODE_SET, 0x0F, 0x02, humidity, cond_code])
    return _encode_tlv_stream(CMD_WEATHER, bytes(payload))


def build_weather_forecast(
    timestamp: int,
    hourly: list[HourlyForecastEntry] | None = None,
    daily: list[DailyForecastEntry] | None = None,
) -> list[bytes]:
    """Build chunked 24h hourly + 7-day daily solar/lunar forecast (`CMD_WEATHER`)."""
    body = bytearray()
    body.extend([MODE_SET, 0x0B, 0x04, *timestamp.to_bytes(4, "big", signed=False)])

    for h in (hourly or [])[:24]:
        cond = WEATHER_CONDITIONS.get(h.condition, 0)
        entry = bytearray()
        entry.extend([0x01, 0x04, *h.timestamp.to_bytes(4, "big", signed=False)])
        entry.extend([0x02, 0x01, cond & 0xFF])
        entry.extend([0x03, 0x02, _hi(h.temp_c), _lo(h.temp_c)])
        body.extend([MODE_SET, 0x0D, len(entry)])
        body.extend(entry)

    for d in (daily or [])[:7]:
        cond = WEATHER_CONDITIONS.get(d.condition, 0)
        hum = max(0, min(100, d.humidity))
        sunrise = d.sunrise_ts if d.sunrise_ts else d.day_start_ts + 6 * 3600
        sunset = d.sunset_ts if d.sunset_ts else d.day_start_ts + 20 * 3600
        moonrise = d.moonrise_ts if d.moonrise_ts else d.day_start_ts + 9 * 3600
        moonset = d.moonset_ts if d.moonset_ts else d.day_start_ts + 22 * 3600
        entry = bytearray()
        entry.extend([0x01, 0x02, _hi(d.high_c), _lo(d.high_c)])
        entry.extend([0x02, 0x02, _hi(d.low_c), _lo(d.low_c)])
        entry.extend([0x03, 0x01, 0x00])
        entry.extend([0x04, 0x04, *moonrise.to_bytes(4, "big", signed=False)])
        entry.extend([0x05, 0x04, *moonset.to_bytes(4, "big", signed=False)])
        entry.extend([0x06, 0x01, cond & 0xFF])
        entry.extend([0x07, 0x04, *sunrise.to_bytes(4, "big", signed=False)])
        entry.extend([0x08, 0x04, *sunset.to_bytes(4, "big", signed=False)])
        entry.extend([0x09, 0x04, *d.day_start_ts.to_bytes(4, "big", signed=False)])
        entry.extend([0x0A, 0x01, hum])
        entry.extend([0x0B, 0x01, cond & 0xFF])
        body.extend([MODE_SET, 0x0E, len(entry)])
        body.extend(entry)

    return _encode_tlv_stream(CMD_WEATHER, bytes(body), max_slice=239)


def build_contacts(contacts: list[ContactEntry]) -> list[bytes]:
    """Build contact list sync sequence (`CMD_CONTACTS`), up to 20 contacts."""
    frames: list[bytes] = [
        bytes([PKT_HEADER, CMD_CONTACTS, MODE_SET, 0x06, 0x01, 0x00]),
    ]
    payload = bytearray()
    for contact in contacts[:20]:
        num_b = _utf16be(contact.number, 64)
        name_b = _utf16be(contact.name, 64)
        if not num_b:
            continue
        payload.append(len(num_b))
        payload.extend(num_b)
        payload.append(len(name_b))
        payload.extend(name_b)

    data_frames: list[bytes] = []
    offset = 0
    max_slice = 230
    while True:
        end = min(offset + max_slice, len(payload))
        frame = (
            bytes([
                PKT_HEADER,
                CMD_CONTACTS,
                MODE_SET,
                0x07,
                (offset >> 8) & 0xFF,
                offset & 0xFF,
                end - offset,
            ])
            + bytes(payload[offset:end])
        )
        data_frames.append(frame)
        offset = end
        if offset >= len(payload):
            break

    frames.extend(data_frames)
    frames.append(bytes([PKT_HEADER, CMD_CONTACTS, MODE_SET, 0x07, PKT_TERMINATOR, _xor_checksum(data_frames)]))
    frames.append(bytes([PKT_HEADER, CMD_CONTACTS, MODE_SET, 0x09, 0x01, 0x01]))
    return frames


def build_watchface_apply(dial_id: int, version: str = "1.0.0", operate: int = 1) -> bytes:
    """Build CMD 0xE3 apply/switch/prepare frame (`01 E3 AB 05 0A <id:4BE> <ver:5> <op:1>`)."""
    ver_bytes = version.encode("ascii", errors="ignore")[:5].ljust(5, b"\x00")
    return bytes([
        PKT_HEADER,
        CMD_WATCHFACE,
        MODE_SET,
        0x05,
        0x0A,
        *(dial_id & 0xFFFFFFFF).to_bytes(4, "big", signed=False),
        *ver_bytes,
        operate & 0xFF,
    ])


def build_watchface_start() -> bytes:
    """Build CMD 0xE3 file-transfer start command (`01 E3 AB 03 01 01`)."""
    return bytes([PKT_HEADER, CMD_WATCHFACE, MODE_SET, 0x03, 0x01, 0x01])


def build_watchface_chunk(section: int, data_slice: bytes) -> bytes:
    """Build CMD 0xE4 watchface data chunk (`01 E4 AB 01 <section:2BE> <slice<=238B>`)."""
    if len(data_slice) > WATCHFACE_CHUNK_SIZE:
        raise ValueError(f"Watchface chunk exceeds {WATCHFACE_CHUNK_SIZE} bytes: {len(data_slice)}")
    return bytes([
        PKT_HEADER,
        CMD_WATCHFACE_DATA,
        MODE_SET,
        0x01,
        (section >> 8) & 0xFF,
        section & 0xFF,
    ]) + data_slice


def build_watchface_finish() -> bytes:
    """Build CMD 0xE3 file-transfer finish/commit command (`01 E3 AB 04 01 01`)."""
    return bytes([PKT_HEADER, CMD_WATCHFACE, MODE_SET, 0x04, 0x01, 0x01])


def should_wait_watchface_flow_ack(section: int, total_sections: int, chunk_size: int = WATCHFACE_CHUNK_SIZE) -> bool:
    """Return True if sending `section` crosses a 4 KB flash-sector boundary (needs `01E3AC020107`)."""
    if section >= total_sections - 1:
        return False
    prev_sector = (section * chunk_size) // WATCHFACE_FLOW_SECTOR_BYTES
    next_sector = ((section + 1) * chunk_size) // WATCHFACE_FLOW_SECTOR_BYTES
    return next_sector > prev_sector


def parse_tlv(data: bytes, start: int = 5) -> dict[int, bytes]:
    """Parse repeating `<MODE> <field> <len> <value...>` TLV entries."""
    out: dict[int, bytes] = {}
    i = start
    while i + 3 <= len(data):
        field_id = data[i + 1]
        length = data[i + 2]
        end = i + 3 + length
        if end > len(data):
            break
        out[field_id] = data[i + 3 : end]
        i = end
    return out


def parse_sub_tlv(blob: bytes) -> dict[int, bytes]:
    """Parse inner `<field> <len> <value...>` sub-TLV entries."""
    out: dict[int, bytes] = {}
    i = 0
    while i + 2 <= len(blob):
        field_id = blob[i]
        length = blob[i + 1]
        end = i + 2 + length
        if end > len(blob):
            break
        out[field_id] = blob[i + 2 : end]
        i = end
    return out


def _parse_battery_blob(blob: bytes) -> dict[str, Any] | None:
    sub = parse_sub_tlv(blob)
    level = sub[0x01][0] if 0x01 in sub and sub[0x01] else None
    charging = bool(sub[0x02][0]) if 0x02 in sub and sub[0x02] else False
    if level is not None and 0 <= level <= 100:
        return {"battery": level, "charging": charging}
    return None


@dataclass
class _ChunkBuffer:
    chunks: dict[int, bytes] = field(default_factory=dict)
    raw_frames: list[bytes] = field(default_factory=list)


class FrameReassembler:
    """Reassembles multi-chunk GloryFitPro BLE replies (`01 CMD MODE MODE idx ...`).

    Observed on DM58 hardware: replies arrive split into ~20-byte chunks with
    repeated `(cmd, mode, mode)` headers and a `0xfd <xor>` terminator.
    """

    def __init__(self) -> None:
        self._buffers: dict[tuple[int, int], _ChunkBuffer] = {}
        self._last_single_hex: str | None = None
        self._last_single_ts: float = 0.0

    def feed(self, packet: bytes) -> DecodedEvent | None:
        """Feed one raw BLE notification packet. Returns a DecodedEvent when complete."""
        if len(packet) >= 5 and packet[0] == PKT_HEADER and packet[2] == packet[3] and packet[2] in (MODE_GET, MODE_SET, MODE_REPORT):
            cmd = packet[1]
            mode = packet[2]
            idx_or_term = packet[4]
            key = (cmd, mode)

            if idx_or_term == PKT_TERMINATOR:
                buf = self._buffers.pop(key, None)
                if not buf:
                    return None
                assembled_body = b"".join(buf.chunks[i] for i in sorted(buf.chunks))
                full_packet = bytes([PKT_HEADER, cmd, mode, mode, 0x00]) + assembled_body
                expected_xor = _xor_checksum(buf.raw_frames)
                actual_xor = packet[5] if len(packet) >= 6 else None
                ev = decode_packet(full_packet)
                ev.data["xor_valid"] = actual_xor == expected_xor if actual_xor is not None else None
                ev.data["chunks"] = len(buf.chunks)
                return ev

            buf = self._buffers.setdefault(key, _ChunkBuffer())
            if idx_or_term not in buf.chunks:
                buf.chunks[idx_or_term] = packet[5:]
                buf.raw_frames.append(packet)
            return None

        raw_hex = packet.hex()
        now = time.monotonic()
        dedup_window = 0.24 if packet[:4] in (b"\x01\xe3\xac\x02", b"\x01\xe3\xab\x05") else 0.025
        if raw_hex == self._last_single_hex and (now - self._last_single_ts) < dedup_window:
            return None
        self._last_single_hex = raw_hex
        self._last_single_ts = now
        return decode_packet(packet)


def decode_packet(data: bytes) -> DecodedEvent:
    """Decode a complete GloryFitPro packet into a structured event."""
    raw_hex = data.hex()
    if len(data) < 3 or data[0] != PKT_HEADER:
        return DecodedEvent(kind="raw", raw_hex=raw_hex)

    cmd = data[1]
    if len(data) >= 5 and data[4] == PKT_TERMINATOR:
        return DecodedEvent(kind="terminator", cmd=cmd, raw_hex=raw_hex)

    if cmd == CMD_TIME:
        return DecodedEvent(kind="time_ack", cmd=CMD_TIME, data={"payload": data[2:].hex()}, raw_hex=raw_hex)
    if cmd == CMD_DEVICE_INFO:
        return _decode_device_info(data, raw_hex)
    if cmd == CMD_ACTIVITY_DAY:
        return _decode_day_summary(data, raw_hex)
    if cmd == CMD_SCHEDULE:
        return _decode_schedule(data, raw_hex)
    if cmd == CMD_MUSIC_CONTROL:
        return _decode_music_control(data, raw_hex)
    if cmd == CMD_DEVICE_CONTROL:
        return _decode_device_control(data, raw_hex)
    if cmd == CMD_ALARM:
        return _decode_alarms(data, raw_hex)
    if cmd == CMD_WATCHFACE:
        return _decode_watchface_info(data, raw_hex)
    if cmd == CMD_STATUS_B2:
        return DecodedEvent(kind="watch_status", cmd=CMD_STATUS_B2, data={"payload": data[2:].hex()}, raw_hex=raw_hex)
    return DecodedEvent(kind="unknown_cmd", cmd=cmd, data={"payload": data[2:].hex()}, raw_hex=raw_hex)


def _decode_device_info(data: bytes, raw_hex: str) -> DecodedEvent:
    info: dict[str, Any] = {}
    if len(data) >= 5 and data[2] == MODE_REPORT:
        length = data[4]
        if len(data) >= 5 + length:
            bat = _parse_battery_blob(data[5 : 5 + length])
            if bat:
                info.update(bat)
        return DecodedEvent(kind="battery", cmd=CMD_DEVICE_INFO, data=info, raw_hex=raw_hex)

    fields = parse_tlv(data, 5)
    if FIELD_MAC in fields and len(fields[FIELD_MAC]) == 6:
        info["mac"] = ":".join(f"{b:02X}" for b in fields[FIELD_MAC])
    for fid, key in (
        (FIELD_MODEL, "model"),
        (FIELD_DEVICE_CODE, "device_code"),
        (FIELD_HW_VERSION, "hw_version"),
        (FIELD_SW_SHORT, "sw_short"),
        (FIELD_VENDOR_ID, "vendor_id"),
        (FIELD_FIRMWARE, "firmware"),
    ):
        if fid in fields:
            info[key] = fields[fid].decode("utf-8", errors="ignore").strip("\x00")
    if FIELD_BATTERY in fields:
        bat = _parse_battery_blob(fields[FIELD_BATTERY])
        if bat:
            info.update(bat)
    info["tlv_fields"] = {f"0x{k:02x}": v.hex() for k, v in fields.items()}
    return DecodedEvent(kind="device_info", cmd=CMD_DEVICE_INFO, data=info, raw_hex=raw_hex)


def _decode_day_summary(data: bytes, raw_hex: str) -> DecodedEvent:
    if len(data) < 5 or data[2] != MODE_GET:
        return DecodedEvent(kind="activity_day", cmd=CMD_ACTIVITY_DAY, raw_hex=raw_hex)
    fields = parse_tlv(data, 5)
    out: dict[str, Any] = {"tlv_fields": {f"0x{k:02x}": v.hex() for k, v in fields.items()}}
    if FIELD_DAY_METRICS in fields:
        sub = parse_sub_tlv(fields[FIELD_DAY_METRICS])
        out["subfields"] = {f"0x{k:02x}": int.from_bytes(v, "big") for k, v in sub.items()}
        if SUBFIELD_CALORIES in sub and sub[SUBFIELD_CALORIES]:
            out["calories"] = int.from_bytes(sub[SUBFIELD_CALORIES], "big")
        if SUBFIELD_DISTANCE_M in sub and sub[SUBFIELD_DISTANCE_M]:
            out["distance_m"] = int.from_bytes(sub[SUBFIELD_DISTANCE_M], "big")
        if SUBFIELD_STEPS in sub and sub[SUBFIELD_STEPS]:
            out["steps"] = int.from_bytes(sub[SUBFIELD_STEPS], "big")
    return DecodedEvent(kind="activity_day", cmd=CMD_ACTIVITY_DAY, data=out, raw_hex=raw_hex)


def _decode_music_control(data: bytes, raw_hex: str) -> DecodedEvent:
    if len(data) >= 6 and data[3] == 0x01 and data[4] == 0x02:
        action = MUSIC_EVENTS.get(data[5])
        if action:
            return DecodedEvent(
                kind="music_control",
                cmd=CMD_MUSIC_CONTROL,
                data={"action": action, "code": data[5]},
                raw_hex=raw_hex,
            )
    if len(data) >= 6 and data[2] == MODE_REPORT and data[3] == 0x01 and data[4] == 0x01:
        vol_pct = max(0, min(100, data[5]))
        return DecodedEvent(
            kind="music_volume",
            cmd=CMD_MUSIC_CONTROL,
            data={"volume_percent": vol_pct},
            raw_hex=raw_hex,
        )
    return DecodedEvent(kind="music_control_raw", cmd=CMD_MUSIC_CONTROL, raw_hex=raw_hex)


def _decode_device_control(data: bytes, raw_hex: str) -> DecodedEvent:
    if len(data) >= 6 and data[2] == MODE_REPORT and data[3] == 0x02:
        state = "START" if data[5] != 0 else "STOP"
        return DecodedEvent(
            kind="find_phone",
            cmd=CMD_DEVICE_CONTROL,
            data={"state": state},
            raw_hex=raw_hex,
        )
    return DecodedEvent(kind="device_control", cmd=CMD_DEVICE_CONTROL, raw_hex=raw_hex)


def _decode_alarms(data: bytes, raw_hex: str) -> DecodedEvent:
    if len(data) < 7 or data[2] != MODE_GET:
        return DecodedEvent(kind="alarms", cmd=CMD_ALARM, data={"alarms": []}, raw_hex=raw_hex)
    alarms_map: dict[int, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    i = 4
    while i < len(data):
        if data[i] != MODE_GET:
            i += 1
            continue
        if i + 3 > len(data):
            break
        field_id = data[i + 1]
        length = data[i + 2]
        if i + 3 + length > len(data):
            break
        val = data[i + 3 : i + 3 + length]
        if field_id == 0x01 and length >= 1:
            slot = val[0]
            current = {"slot": slot, "hour": 0, "minute": 0, "weekday_mask": 0, "enabled": False}
            alarms_map[slot] = current
        elif field_id == 0x02 and current is not None and length >= 1:
            current["weekday_mask"] = val[0]
        elif field_id == 0x03 and current is not None and length >= 1:
            current["enabled"] = bool(val[0])
        elif field_id == 0x04 and current is not None and length >= 2:
            current["hour"] = val[0]
            current["minute"] = val[1]
        i += 3 + length
    ordered = [alarms_map[k] for k in sorted(alarms_map)]
    return DecodedEvent(kind="alarms", cmd=CMD_ALARM, data={"alarms": ordered}, raw_hex=raw_hex)


def _decode_schedule(data: bytes, raw_hex: str) -> DecodedEvent:
    """Decode CMD 0xc4 reminder/monitor schedule response."""
    fields = parse_tlv(data, 5)
    out: dict[str, Any] = {"tlv_fields": {f"0x{k:02x}": v.hex() for k, v in fields.items()}}
    if 0x01 in fields and len(fields[0x01]) >= 8:
        raw = fields[0x01]
        out["interval_min"] = int.from_bytes(raw[1:3], "big")
        out["start_hour"] = raw[3]
        out["start_minute"] = raw[4]
        out["end_hour"] = raw[5]
        out["end_minute"] = raw[6]
        out["weekday_mask"] = raw[7]
    if 0x02 in fields and fields[0x02]:
        out["enabled"] = bool(fields[0x02][0])
    return DecodedEvent(kind="schedule", cmd=CMD_SCHEDULE, data=out, raw_hex=raw_hex)


def _decode_watchface_info(data: bytes, raw_hex: str) -> DecodedEvent:
    """Decode CMD 0xe3 watchface status reports, apply ACKs, and installed watchface tables."""
    if len(data) >= 6 and data[2] == MODE_REPORT and data[3] == 0x02 and data[4] == 0x01:
        code = data[5]
        status_data: dict[str, Any] = {
            "code": code,
            "status": WATCHFACE_STATUS_CODES.get(code, f"CODE_0x{code:02X}"),
        }
        if code == 0x06 and len(data) >= 8:
            status_data["section"] = int.from_bytes(data[6:8], "big")
        return DecodedEvent(
            kind="watchface_status",
            cmd=CMD_WATCHFACE,
            data=status_data,
            raw_hex=raw_hex,
        )
    if len(data) >= 6 and data[2] == MODE_REPORT and data[3] == 0x01:
        sub = parse_sub_tlv(data[5 : 5 + data[4]])
        out_act: dict[str, Any] = {}
        if 0x01 in sub and len(sub[0x01]) >= 4:
            out_act["id_hex"] = sub[0x01][:4].hex()
            out_act["id_dec"] = int.from_bytes(sub[0x01][:4], "big")
        if 0x02 in sub:
            out_act["version"] = sub[0x02].decode("utf-8", errors="ignore").strip("\x00")
        if 0x03 in sub and sub[0x03]:
            out_act["report_type"] = sub[0x03][0]
        return DecodedEvent(kind="watchface_activated", cmd=CMD_WATCHFACE, data=out_act, raw_hex=raw_hex)
    if len(data) >= 15 and data[2] == MODE_SET and data[3] == 0x05 and data[4] == 0x0A:
        dial_id = int.from_bytes(data[5:9], "big")
        ver = data[9:14].decode("utf-8", errors="ignore").strip("\x00")
        op = data[14]
        return DecodedEvent(
            kind="watchface_apply_ack",
            cmd=CMD_WATCHFACE,
            data={"id_hex": data[5:9].hex(), "id_dec": dial_id, "version": ver, "operate": op},
            raw_hex=raw_hex,
        )

    fields = parse_tlv(data, 5)
    out: dict[str, Any] = {}
    if 0x01 in fields:
        out["protocol_version"] = fields[0x01].decode("utf-8", errors="ignore").strip("\x00")
    if 0x02 in fields and len(fields[0x02]) >= 2:
        out["width"] = int.from_bytes(fields[0x02][:2], "big")
    if 0x03 in fields and len(fields[0x03]) >= 2:
        out["height"] = int.from_bytes(fields[0x03][:2], "big")
    if 0x04 in fields and fields[0x04]:
        out["shape"] = "round" if fields[0x04][0] == 0 else f"type_{fields[0x04][0]}"
    if 0x05 in fields and fields[0x05]:
        out["custom_supported"] = bool(fields[0x05][0])
    if 0x06 in fields:
        out["engine_version"] = fields[0x06].decode("utf-8", errors="ignore").strip("\x00")
    if 0x08 in fields and len(fields[0x08]) >= 4:
        out["max_size_bytes"] = int.from_bytes(fields[0x08][:4], "big")
    if 0x09 in fields and fields[0x09]:
        out["custom_slots"] = fields[0x09][0]

    installed: list[dict[str, Any]] = []
    if 0x0B in fields:
        blob = fields[0x0B]
        for off in range(0, len(blob) - 9, 10):
            rec = blob[off : off + 10]
            dial_id = int.from_bytes(rec[0:4], "big")
            ver = rec[4:9].decode("utf-8", errors="ignore").strip("\x00")
            flags = rec[9]
            installed.append(
                {
                    "id_hex": rec[0:4].hex(),
                    "id_dec": dial_id,
                    "version": ver,
                    "flags": flags,
                    "flags_hex": f"0x{flags:02x}",
                    "active": bool(flags & 0x01),
                    "is_aod": bool(flags & 0x40),
                }
            )
    elif 0x0A in fields:
        blob = fields[0x0A]
        for off in range(0, len(blob) - 3, 4):
            chunk = blob[off : off + 4]
            installed.append(
                {
                    "id_hex": chunk.hex(),
                    "id_dec": int.from_bytes(chunk, "big"),
                    "version": "",
                    "flags": 0,
                    "flags_hex": "0x00",
                    "active": False,
                    "is_aod": False,
                }
            )
    out["installed"] = installed
    out["installed_count"] = len(installed)
    if 0x0C in fields:
        sub = parse_sub_tlv(fields[0x0C])
        if 0x06 in sub and len(sub[0x06]) >= 2:
            out["dial_model_code"] = sub[0x06][2:].decode("utf-8", errors="ignore").strip("\x00")
    return DecodedEvent(kind="watchface_info", cmd=CMD_WATCHFACE, data=out, raw_hex=raw_hex)
