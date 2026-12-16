"""Unit tests for GloryFitPro BLE protocol encoder and FrameReassembler."""

from __future__ import annotations

from datetime import datetime, timezone

from app.protocol import (
    CMD_ACTIVITY_DAY,
    CMD_ALARM,
    CMD_CONTACTS,
    CMD_DEVICE_INFO,
    CMD_MUSIC_CONTROL,
    CMD_NOTIFICATION,
    CMD_SCHEDULE,
    CMD_TIME,
    CMD_WATCHFACE,
    CMD_WEATHER,
    PKT_HEADER,
    PKT_TERMINATOR,
    AlarmEntry,
    ContactEntry,
    DailyForecastEntry,
    FrameReassembler,
    HourlyForecastEntry,
    WeatherPayload,
    build_alarms,
    build_contacts,
    build_get_all,
    build_music_info,
    build_notification,
    build_set_time,
    build_watchface_apply,
    build_watchface_chunk,
    build_watchface_finish,
    build_watchface_start,
    build_weather,
    build_weather_forecast,
    decode_packet,
    parse_tlv,
    should_wait_watchface_flow_ack,
)


def _verify_terminator_xor(frames: list[bytes]) -> None:
    data_frames, terminator = frames[:-1], frames[-1]
    assert terminator[4] == PKT_TERMINATOR
    expected = 0
    for frame in data_frames:
        for byte in frame:
            expected ^= byte
    assert terminator[5] == expected


def test_build_get_all() -> None:
    assert build_get_all(CMD_DEVICE_INFO) == bytes.fromhex("01a4aaaa")
    assert build_get_all(CMD_ACTIVITY_DAY) == bytes.fromhex("01c3aaaa")
    assert build_get_all(CMD_ALARM) == bytes.fromhex("01c7aaaa")


def test_build_set_time() -> None:
    dt = datetime(2026, 6, 15, 14, 30, 0, tzinfo=timezone.utc)
    local_dt = dt.astimezone()
    utc_offset = local_dt.utcoffset()
    offset_minutes = int(utc_offset.total_seconds() // 60) if utc_offset else 0
    expected_sign = 0x80 if offset_minutes >= 0 else 0x00
    expected_hours = abs(offset_minutes) // 60
    expected_mins = abs(offset_minutes) % 60

    pkt = build_set_time(dt)
    assert len(pkt) == 12
    assert pkt[:4] == bytes([PKT_HEADER, CMD_TIME, 0x01, 0x04])
    assert int.from_bytes(pkt[4:8], "big") == int(local_dt.timestamp())
    assert pkt[8:10] == bytes([0x10, 0x02])
    assert pkt[10] == (expected_sign | (expected_hours & 0x7F))
    assert pkt[11] == expected_mins


def test_build_notification() -> None:
    frames = build_notification("Alert", "Check watch", app_icon=0x07)
    assert len(frames) == 2
    _verify_terminator_xor(frames)
    assert frames[0][:5] == bytes([PKT_HEADER, CMD_NOTIFICATION, 0xAB, 0xAB, 0x00])
    fields = parse_tlv(frames[0], start=5)
    assert fields[0x03] == "Check watch".encode("utf-16-be")
    assert fields[0x07] == "Alert".encode("utf-16-be")
    assert fields[0x08] == bytes([0x07])
    assert fields[0x09] == bytes([0x01])


def test_build_alarms() -> None:
    alarms = [
        AlarmEntry(slot=1, hour=7, minute=30, enabled=True, weekday_mask=0b0111110),
        AlarmEntry(slot=2, hour=21, minute=5, enabled=False, weekday_mask=0x00),
    ]
    frames = build_alarms(alarms)
    assert len(frames) >= 2
    _verify_terminator_xor(frames)
    assert frames[0][1] == CMD_ALARM
    raw = frames[0][5:]
    assert bytes([0xAB, 0x04, 0x03, 0x01, 7, 30]) in raw
    assert bytes([0xAB, 0x04, 0x03, 0x02, 21, 5]) in raw
    assert bytes([0xAB, 0x03, 0x02, 0x02, 0x00]) in raw


def test_build_weather() -> None:
    weather = WeatherPayload(
        city="Madrid",
        temp_c=24,
        high_c=29,
        low_c=16,
        humidity=42,
        uv_index=7,
        condition="partly_cloudy",
        timestamp=1_780_000_000,
    )
    frames = build_weather(weather)
    assert len(frames) == 2
    _verify_terminator_xor(frames)
    assert frames[0][1] == CMD_WEATHER
    fields = parse_tlv(frames[0], start=5)
    assert fields[0x05] == "Madrid".encode("utf-16-be")
    assert fields[0x06] == bytes([0x00, 24])
    assert fields[0x07] == bytes([0x00, 29])
    assert fields[0x08] == bytes([0x00, 16])
    assert fields[0x0A] == bytes([7])
    assert int.from_bytes(fields[0x0B], "big") == 1_780_000_000
    assert fields[0x0F] == bytes([42, 1])


def test_build_contacts() -> None:
    contacts = [ContactEntry(name=f"User {i}", number=f"+346000000{i:02d}") for i in range(25)]
    frames = build_contacts(contacts)
    assert frames[0] == bytes([PKT_HEADER, CMD_CONTACTS, 0xAB, 0x06, 0x01, 0x00])
    assert frames[-1] == bytes([PKT_HEADER, CMD_CONTACTS, 0xAB, 0x09, 0x01, 0x01])

    data_frames = frames[1:-2]
    terminator = frames[-2]
    assert terminator[:5] == bytes([PKT_HEADER, CMD_CONTACTS, 0xAB, 0x07, PKT_TERMINATOR])
    expected_xor = 0
    for df in data_frames:
        for byte in df:
            expected_xor ^= byte
    assert terminator[5] == expected_xor

    assembled = b"".join(df[7:] for df in data_frames)
    assert "User 19".encode("utf-16-be") in assembled
    assert "User 20".encode("utf-16-be") not in assembled


def test_build_music_info() -> None:
    frames = build_music_info(artist="Daft Punk", track="Voyager", playing=False, vol_current=10, vol_max=15)
    assert len(frames) == 2
    _verify_terminator_xor(frames)
    assert frames[0][1] == CMD_MUSIC_CONTROL
    fields = parse_tlv(frames[0], start=5)
    assert fields[0x01] == "Daft Punk".encode("utf-16-be")
    assert fields[0x02] == "Voyager".encode("utf-16-be")
    assert fields[0x03] == bytes([0x02])
    assert fields[0x04] == bytes([15])
    assert fields[0x05] == bytes([10])


def test_reassembler_device_info_hardware_chunks() -> None:
    chunks_hex = [
        "01a4aaaa00aa01067802b7758c53aa02084e414c",
        "01a4aaaa012d57423030aa0304444d3538aa0806",
        "01a4aaaa0256312e302e30aa090656322e392e33",
        "01a4aaaa03aa0d064d4f594f554eaa150e415433",
        "01a4aaaa0432384e4e56303032393339aa160601",
        "01a4aaaa050162020100aa172b00000000000000",
        "01a4aaaa06000000000000000000000000000000",
        "01a4aaaa07000000000000000000000000000000",
        "01a4aaaa08000000000085",
    ]
    reassembler = FrameReassembler()
    for chunk in chunks_hex:
        assert reassembler.feed(bytes.fromhex(chunk)) is None

    ev = reassembler.feed(bytes.fromhex("01a4aaaafdb1"))
    assert ev is not None
    assert ev.kind == "device_info"
    assert ev.data["mac"] == "78:02:B7:75:8C:53"
    assert ev.data["model"] == "NAL-WB00"
    assert ev.data["firmware"] == "AT328NNV002939"
    assert ev.data["battery"] == 98
    assert ev.data["charging"] is False
    assert ev.data["xor_valid"] is True
    assert ev.data["chunks"] == 9


def test_reassembler_activity_day_hardware_chunks() -> None:
    chunks_hex = [
        "01c3aaaa00aa0c180104000000ee020400001090",
        "01c3aaaa01030400000000050400001476aa0d04",
        "01c3aaaa0200000078",
    ]
    reassembler = FrameReassembler()
    for chunk in chunks_hex:
        assert reassembler.feed(bytes.fromhex(chunk)) is None

    ev = reassembler.feed(bytes.fromhex("01c3aaaafdad"))
    assert ev is not None
    assert ev.kind == "activity_day"
    assert ev.data["steps"] == 5238
    assert ev.data["distance_m"] == 4240
    assert ev.data["calories"] == 238
    assert ev.data["xor_valid"] is True
    assert ev.data["chunks"] == 3


def test_reassembler_alarm_hardware_chunks() -> None:
    chunks_hex = [
        "01c7aaaa00aa010101aa020100aa030100aa0402",
        "01c7aaaa011015aa0501a1",
    ]
    reassembler = FrameReassembler()
    for chunk in chunks_hex:
        assert reassembler.feed(bytes.fromhex(chunk)) is None

    ev = reassembler.feed(bytes.fromhex("01c7aaaafd0d"))
    assert ev is not None
    assert ev.kind == "alarms"
    assert ev.data["xor_valid"] is True
    assert ev.data["chunks"] == 2
    assert ev.data["alarms"] == [
        {"slot": 1, "hour": 16, "minute": 21, "weekday_mask": 0, "enabled": False}
    ]


def test_reassembler_single_frame_events() -> None:
    reassembler = FrameReassembler()

    music_ev = reassembler.feed(bytes.fromhex("01e2ac01020400"))
    assert music_ev is not None
    assert music_ev.kind == "music_control"
    assert music_ev.data["action"] == "NEXT"

    find_ev = reassembler.feed(bytes.fromhex("01a5ac020101"))
    assert find_ev is not None
    assert find_ev.kind == "find_phone"
    assert find_ev.data["state"] == "START"


def test_reassembler_watchface_info_chunks() -> None:
    chunks_hex = [
        "01e3aaaa00aa0105312e302e30aa020201d2aa03",
        "01e3aaaa010201d2aa040100aa050101aa060556",
        "01e3aaaa02332e3030aa0804000a6000aa090104",
        "01e3aaaa03aa0bc801055271312e302e300100af",
        "01e3aaaa047dc9312e302e304101055272312e30",
        "01e3aaaa052e300001055273312e302e30000105",
        "01e3aaaa065274312e302e300001055275312e30",
        "01e3aaaa072e300001055276312e302e30000105",
        "01e3aaaa085277312e302e300001055278312e30",
        "01e3aaaa092e300001055279312e302e30000105",
        "01e3aaaa0a527a312e302e30000105527b312e30",
        "01e3aaaa0b2e30000105527c312e302e30000105",
        "01e3aaaa0c527d312e302e30000105527e312e30",
        "01e3aaaa0d2e30000105527f312e302e30000105",
        "01e3aaaa0e5280312e302e300001055281312e30",
        "01e3aaaa0f2e300001055282312e302e30000105",
        "01e3aaaa105283312e302e3000aa0c10060e0000",
        "01e3aaaa11303431383130313139353230",
    ]
    reassembler = FrameReassembler()
    for chunk in chunks_hex:
        assert reassembler.feed(bytes.fromhex(chunk)) is None

    ev = reassembler.feed(bytes.fromhex("01e3aaaafdbf"))
    assert ev is not None
    assert ev.kind == "watchface_info"
    assert ev.cmd == CMD_WATCHFACE
    assert ev.data["width"] == 466
    assert ev.data["height"] == 466
    assert ev.data["max_size_bytes"] == 679936
    assert ev.data["custom_slots"] == 4
    assert ev.data["installed_count"] == 20
    assert ev.data["dial_model_code"] == "041810119520"
    assert ev.data["xor_valid"] is True
    assert ev.data["chunks"] == 18

    by_id = {entry["id_hex"]: entry for entry in ev.data["installed"]}
    assert by_id["01055271"]["active"] is True
    assert by_id["01055271"]["is_aod"] is False
    assert by_id["00af7dc9"]["active"] is True
    assert by_id["00af7dc9"]["is_aod"] is True


def test_reassembler_schedule_and_time_ack() -> None:
    reassembler = FrameReassembler()

    assert reassembler.feed(bytes.fromhex("01c4aaaa00aa010801003c07000f007faa020101")) is None
    sch_ev = reassembler.feed(bytes.fromhex("01c4aaaafd84"))
    assert sch_ev is not None
    assert sch_ev.kind == "schedule"
    assert sch_ev.cmd == CMD_SCHEDULE
    assert sch_ev.data["interval_min"] == 60
    assert sch_ev.data["start_hour"] == 7
    assert sch_ev.data["end_hour"] == 15
    assert sch_ev.data["weekday_mask"] == 0x7F
    assert sch_ev.data["enabled"] is True
    assert sch_ev.data["xor_valid"] is True

    time_ev = reassembler.feed(bytes.fromhex("01a3010100"))
    assert time_ev is not None
    assert time_ev.kind == "time_ack"
    assert time_ev.cmd == CMD_TIME


def test_build_weather_forecast() -> None:
    base_ts = 1_780_000_000
    hourly = [
        HourlyForecastEntry(timestamp=base_ts + i * 3600, temp_c=18 + (i % 8), condition="partly_cloudy")
        for i in range(24)
    ]
    daily = [
        DailyForecastEntry(
            day_start_ts=base_ts + d * 86400,
            high_c=26 + d,
            low_c=14 + d,
            humidity=45 + d,
            condition="clear",
            sunrise_ts=base_ts + d * 86400 + 6 * 3600,
            sunset_ts=base_ts + d * 86400 + 20 * 3600,
            moonrise_ts=base_ts + d * 86400 + 10 * 3600,
            moonset_ts=base_ts + d * 86400 + 23 * 3600,
        )
        for d in range(7)
    ]

    frames = build_weather_forecast(base_ts, hourly=hourly, daily=daily)
    assert len(frames) > 2
    assert all(len(frame) <= 244 for frame in frames)
    assert all(frame[:4] == bytes([PKT_HEADER, CMD_WEATHER, 0xAB, 0xAB]) for frame in frames)
    assert frames[-1][:5] == bytes.fromhex("01e0ababfd")
    _verify_terminator_xor(frames)

    body = b"".join(frame[5:] for frame in frames[:-1])
    assert bytes([0xAB, 0x0B, 0x04]) + base_ts.to_bytes(4, "big") in body
    assert body.count(bytes([0xAB, 0x0D, 0x0D])) == 24
    assert body.count(bytes([0xAB, 0x0E, 0x32])) == 7
    assert (base_ts + 6 * 3600).to_bytes(4, "big") in body
    assert (base_ts + 20 * 3600).to_bytes(4, "big") in body
    assert (base_ts + 10 * 3600).to_bytes(4, "big") in body
    assert (base_ts + 23 * 3600).to_bytes(4, "big") in body


def test_watchface_upload_and_switch_frames_and_flow() -> None:
    assert build_watchface_apply(17945001) == bytes.fromhex("01e3ab050a0111d1a9312e302e3001")
    assert build_watchface_start() == bytes.fromhex("01e3ab030101")
    assert build_watchface_finish() == bytes.fromhex("01e3ab040101")
    assert build_watchface_chunk(0x0456, b"\x03\xff\xff\x03") == bytes.fromhex("01e4ab01045603ffff03")

    total_bytes = 264_184
    total_sections = (total_bytes + 238 - 1) // 238
    assert total_sections == 1111
    pauses = [s for s in range(total_sections) if should_wait_watchface_flow_ack(s, total_sections)]
    assert len(pauses) == 64
    assert pauses[:5] == [17, 34, 51, 68, 86]
    assert pauses[-2:] == [1084, 1101]


def test_decode_watchface_and_music_volume_packets() -> None:
    ready_ev = decode_packet(bytes.fromhex("01e3ac020102"))
    assert ready_ev.kind == "watchface_status"
    assert ready_ev.data == {"code": 0x02, "status": "READY"}

    cont_ev = decode_packet(bytes.fromhex("01e3ac020107"))
    assert cont_ev.kind == "watchface_status"
    assert cont_ev.data == {"code": 0x07, "status": "CONTINUE"}

    resend_ev = decode_packet(bytes.fromhex("01e3ac0201060025"))
    assert resend_ev.kind == "watchface_status"
    assert resend_ev.data == {"code": 0x06, "status": "RESEND", "section": 37}

    succ_ev = decode_packet(bytes.fromhex("01e3ac020101"))
    assert succ_ev.kind == "watchface_status"
    assert succ_ev.data == {"code": 0x01, "status": "SUCCESS"}

    act_ev = decode_packet(bytes.fromhex("01e3ac011001040111d1a90205312e302e30030101"))
    assert act_ev.kind == "watchface_activated"
    assert act_ev.data["id_hex"] == "0111d1a9"
    assert act_ev.data["id_dec"] == 17945001
    assert act_ev.data["version"] == "1.0.0"
    assert act_ev.data["report_type"] == 1

    ack_ev = decode_packet(bytes.fromhex("01e3ab050a0111d1a9312e302e3001"))
    assert ack_ev.kind == "watchface_apply_ack"
    assert ack_ev.data == {
        "id_hex": "0111d1a9",
        "id_dec": 17945001,
        "version": "1.0.0",
        "operate": 1,
    }

    vol_ev = decode_packet(bytes.fromhex("01e2ac01014b"))
    assert vol_ev.kind == "music_volume"
    assert vol_ev.data == {"volume_percent": 75}


def test_watch_mtu_34f1_and_bt4_chunk_flow() -> None:
    from app.protocol import compute_watchface_chunk_size, parse_watch_mtu_from_34f1

    assert parse_watch_mtu_from_34f1(bytes.fromhex("00f4000000000000000000000000000000000020")) == 244
    assert parse_watch_mtu_from_34f1(bytes.fromhex("0011000000000000000000000000000000000020")) == 17
    assert parse_watch_mtu_from_34f1(b"\x00") is None
    assert compute_watchface_chunk_size(244) == 238
    assert compute_watchface_chunk_size(17) == 11
    assert compute_watchface_chunk_size(None) == 238

    waits_11 = [s for s in range(4980) if should_wait_watchface_flow_ack(s, 4980, chunk_size=11)]
    assert len(waits_11) == 13
    assert waits_11[0] == 372
    assert waits_11[-1] == 4840

    crc_ev = decode_packet(bytes.fromhex("01e3ac020104"))
    assert crc_ev.kind == "watchface_status"
    assert crc_ev.data == {"code": 0x04, "status": "CRC_FAIL"}

    limit_ev = decode_packet(bytes.fromhex("01e3ac020108"))
    assert limit_ev.kind == "watchface_status"
    assert limit_ev.data == {"code": 0x08, "status": "FACE_LIMIT_REACHED"}
