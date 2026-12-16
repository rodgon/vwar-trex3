"""BLE connection lifecycle, packet transport, state cache, and event dispatcher."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import struct
from typing import Any, Sequence

from bleak import BleakClient, BleakScanner

from app.macros import MacroEngine
from app.protocol import (
    CMD_ACTIVITY_DAY,
    CMD_ALARM,
    CMD_DEVICE_INFO,
    CMD_SCHEDULE,
    CMD_WATCHFACE,
    CMD_WATCHFACE_DATA,
    PRIMARY_NOTIFY_UUIDS,
    UUID_CHAR_DATA_WRITE,
    WATCHFACE_CHUNK_SIZE,
    WATCHFACE_FLOW_SECTOR_BYTES,
    compute_watchface_chunk_size,
    parse_watch_mtu_from_34f1,
    AlarmEntry,
    ContactEntry,
    DailyForecastEntry,
    DecodedEvent,
    FrameReassembler,
    HourlyForecastEntry,
    WeatherPayload,
    build_alarms,
    build_contacts,
    build_enable_find_phone,
    build_find_watch,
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
    should_wait_watchface_flow_ack,
)
from app.watchface import inspect_watchface_bin

DEFAULT_WATCH_ADDRESS = "AA:BB:CC:DD:EE:FF"
WATCHFACE_CHUNK_PACING_SEC = 0.015
WATCHFACE_MAX_RESENDS = 25


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _idle_upload_state() -> dict[str, Any]:
    return {
        "active": False,
        "stage": "idle",
        "percent": 0.0,
        "section": 0,
        "total_sections": 0,
        "bytes_sent": 0,
        "total_bytes": 0,
        "dial_id": None,
        "error": None,
    }


def _validate_watchface_preflight(bin_bytes: bytes) -> dict[str, Any]:
    """Validate DM58 v4 watchface binary integrity before transmitting over BLE."""
    info = inspect_watchface_bin(bin_bytes)
    failures: list[str] = []
    if not info.get("size_valid"):
        failures.append("payload size mismatch")
    if not info.get("crc_valid"):
        failures.append("CRC32 mismatch")
    if not info.get("within_dm58_limit"):
        failures.append(f"size {info.get('file_size')} exceeds DM58 limit")
    if not info.get("terminator_present"):
        failures.append("missing 0x0000 descriptor table terminator")
    if info.get("width") != 466 or info.get("height") != 466:
        failures.append(f"dimensions must be 466x466 (got {info.get('width')}x{info.get('height')})")
    if info.get("version") != 4:
        failures.append(f"version must be 4 for DM58 (got {info.get('version')})")

    blocks = info.get("blocks") or []
    if not blocks:
        failures.append("watchface has no blocks")
    else:
        invalid_blocks = [
            b.get("name", b.get("type_id"))
            for b in blocks
            if not (b.get("first_frame") and b["first_frame"].get("magic_valid") is True)
        ]
        if invalid_blocks:
            failures.append(f"invalid LZ4 frame magic in blocks: {invalid_blocks}")

    if failures:
        raise ValueError("Watchface pre-flight failed: " + "; ".join(failures))
    return info


async def _wait_any_event(events: Sequence[asyncio.Event], timeout: float) -> bool:
    """Wait until any event in `events` is set, cancelling remaining waiters cleanly."""
    if any(ev.is_set() for ev in events):
        return True
    tasks = [asyncio.create_task(ev.wait()) for ev in events]
    try:
        done, pending = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        return bool(done)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


@dataclass
class WatchState:
    """Cached state of the connected DM58 smartwatch."""

    connected: bool = False
    address: str | None = None
    name: str | None = None
    mtu: int = 23
    watch_mtu: int | None = None
    watch_chunk_size: int = WATCHFACE_CHUNK_SIZE
    model: str | None = None
    firmware: str | None = None
    hw_version: str | None = None
    battery: int | None = None
    charging: bool = False
    steps: int | None = None
    distance_m: int | None = None
    calories: int | None = None
    alarms: list[dict[str, Any]] = field(default_factory=list)
    watchfaces_info: dict[str, Any] | None = None
    schedule_info: dict[str, Any] | None = None
    last_event_at: str | None = None


class BLEManager:
    """Manages BLE scanning, GATT connection, packet I/O, and event streaming."""

    def __init__(self, macro_engine: MacroEngine | None = None) -> None:
        self.state = WatchState()
        self.macro_engine = macro_engine or MacroEngine()
        self.client: BleakClient | None = None
        self._reassembler = FrameReassembler()
        self._write_lock = asyncio.Lock()
        self._upload_lock = asyncio.Lock()
        self.upload_state: dict[str, Any] = _idle_upload_state()
        self._wf_apply_ack_event = asyncio.Event()
        self._wf_ready_event = asyncio.Event()
        self._wf_continue_event = asyncio.Event()
        self._wf_resend_event = asyncio.Event()
        self._wf_success_event = asyncio.Event()
        self._wf_fail_event = asyncio.Event()
        self._wf_activated_event = asyncio.Event()
        self._wf_apply_ack_data: dict[str, Any] | None = None
        self._wf_activated_data: dict[str, Any] | None = None
        self._wf_resend_section: int | None = None
        self._wf_fail_code: int | None = None
        self._services_cache: list[dict[str, Any]] = []
        self._subscribed_uuids: set[str] = set()
        self._logs: deque[dict[str, Any]] = deque(maxlen=200)
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()

    def get_state(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of WatchState."""
        return asdict(self.state)

    def get_logs(self) -> list[dict[str, Any]]:
        """Return recent packet and decoded event log entries."""
        return list(self._logs)

    def subscribe_events(self) -> asyncio.Queue[dict[str, Any]]:
        """Register a listener queue for real-time WebSocket broadcasts."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._listeners.add(queue)
        return queue

    def unsubscribe_events(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a previously registered listener queue."""
        self._listeners.discard(queue)

    def broadcast(self, message: dict[str, Any]) -> None:
        """Push a message to all active listener queues without blocking."""
        for queue in list(self._listeners):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def _record_log(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        entry = {"ts": _utc_now_iso(), "kind": kind, **payload}
        self._logs.append(entry)
        self.broadcast({"type": "log", "entry": entry})
        return entry

    async def scan(self, timeout: float = 6.0) -> list[dict[str, Any]]:
        """Scan nearby BLE devices sorted by RSSI with DM58 detection."""
        discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
        devices: list[dict[str, Any]] = []
        for dev, adv in discovered.values():
            name = getattr(dev, "name", None) or getattr(adv, "local_name", None) or ""
            uuids = [str(u).lower() for u in (getattr(adv, "service_uuids", None) or [])]
            rssi = getattr(adv, "rssi", None)
            is_dm58 = "dm58" in name.lower() or any("00005555" in u for u in uuids)
            devices.append(
                {
                    "address": dev.address,
                    "name": name or None,
                    "rssi": rssi,
                    "uuids": uuids,
                    "is_dm58": is_dm58,
                }
            )
        devices.sort(key=lambda item: item["rssi"] if item["rssi"] is not None else -999, reverse=True)
        return devices

    def _extract_services(self, client: BleakClient) -> list[dict[str, Any]]:
        services: list[dict[str, Any]] = []
        for svc in client.services or []:
            chars = []
            for ch in getattr(svc, "characteristics", []) or []:
                chars.append(
                    {
                        "uuid": str(ch.uuid),
                        "description": getattr(ch, "description", ""),
                        "properties": list(getattr(ch, "properties", []) or []),
                    }
                )
            services.append(
                {
                    "uuid": str(svc.uuid),
                    "description": getattr(svc, "description", ""),
                    "characteristics": chars,
                }
            )
        return services

    def _on_disconnected(self, _client: BleakClient) -> None:
        self.client = None
        self._subscribed_uuids.clear()
        self.state.connected = False
        self._record_log("status", {"event": "disconnected", "address": self.state.address})
        self.broadcast({"type": "state", "state": self.get_state()})

    async def connect(self, address: str = DEFAULT_WATCH_ADDRESS) -> dict[str, Any]:
        """Connect to the DM58 watch, negotiate MTU, subscribe, and run handshake."""
        if self.client is not None:
            await self.disconnect()

        dev = await BleakScanner.find_device_by_address(address, timeout=10.0)
        if dev is None:
            raise ConnectionError(f"BLE device not found: {address}")

        self._reassembler = FrameReassembler()
        client = BleakClient(dev, timeout=20.0, disconnected_callback=self._on_disconnected)
        await client.connect()
        self.client = client

        backend = getattr(client, "_backend", None)
        acquire_mtu = getattr(backend, "_acquire_mtu", None)
        if callable(acquire_mtu):
            try:
                await acquire_mtu()
            except Exception as exc:
                self._record_log("warn", {"detail": f"MTU acquire skipped: {exc}"})

        self.state.connected = True
        self.state.address = address
        self.state.name = getattr(dev, "name", None) or address
        self.state.mtu = int(getattr(client, "mtu_size", 23) or 23)
        self.state.watch_mtu = None
        read_char = getattr(client, "read_gatt_char", None)
        if callable(read_char):
            try:
                raw_34f1 = await read_char(UUID_CHAR_DATA_WRITE)
                self.state.watch_mtu = parse_watch_mtu_from_34f1(bytes(raw_34f1))
            except Exception as exc:
                self._record_log("warn", {"detail": f"34F1 watch MTU read skipped: {exc}"})
        self.state.watch_chunk_size = compute_watchface_chunk_size(self.state.watch_mtu)
        self._services_cache = self._extract_services(client)

        for uuid in PRIMARY_NOTIFY_UUIDS:
            try:
                await self.subscribe_characteristic(uuid)
            except Exception as exc:
                self._record_log("warn", {"char_uuid": uuid, "detail": f"Subscribe failed: {exc}"})

        self._record_log("status", {"event": "connected", "address": address, "mtu": self.state.mtu})
        self.broadcast({"type": "state", "state": self.get_state()})

        handshake = [
            build_get_all(CMD_DEVICE_INFO),
            build_enable_find_phone(True),
            build_set_time(),
            build_get_all(CMD_ACTIVITY_DAY),
            build_get_all(CMD_ALARM),
            build_get_all(CMD_WATCHFACE),
        ]
        await self.write_packets(handshake)
        return self.get_state()

    async def disconnect(self) -> dict[str, Any]:
        """Disconnect cleanly from the watch and clear active transport state."""
        client = self.client
        self.client = None
        if client is not None:
            for uuid in list(self._subscribed_uuids):
                try:
                    await client.stop_notify(uuid)
                except Exception:
                    pass
            try:
                await client.disconnect()
            except Exception:
                pass
        self._subscribed_uuids.clear()
        self._services_cache = []
        self.state.connected = False
        self._record_log("status", {"event": "disconnected"})
        self.broadcast({"type": "state", "state": self.get_state()})
        return self.get_state()

    def get_services(self) -> list[dict[str, Any]]:
        """Return cached GATT services and characteristics."""
        if not self._services_cache and self.client is not None:
            self._services_cache = self._extract_services(self.client)
        return list(self._services_cache)

    def _require_client(self) -> BleakClient:
        if self.client is None or not self.state.connected:
            raise RuntimeError("Not connected to BLE watch")
        return self.client

    async def write_packets(
        self,
        packets: Sequence[bytes],
        char_uuid: str = UUID_CHAR_DATA_WRITE,
        response: bool = False,
    ) -> None:
        """Write one or more frames sequentially with inter-packet pacing."""
        client = self._require_client()
        async with self._write_lock:
            for idx, pkt in enumerate(packets):
                await client.write_gatt_char(char_uuid, pkt, response=response)
                self._record_log("tx", {"char_uuid": char_uuid, "hex": pkt.hex(), "len": len(pkt)})
                if idx < len(packets) - 1:
                    await asyncio.sleep(0.04)

    async def subscribe_characteristic(self, char_uuid: str) -> None:
        """Subscribe to notifications on a GATT characteristic."""
        client = self._require_client()
        if char_uuid in self._subscribed_uuids:
            return

        async def _handler(_sender: Any, data: bytearray) -> None:
            await self._handle_notification(char_uuid, bytes(data))

        await client.start_notify(char_uuid, _handler)
        self._subscribed_uuids.add(char_uuid)
        self._record_log("status", {"event": "subscribed", "char_uuid": char_uuid})

    async def _handle_notification(self, char_uuid: str, packet: bytes) -> None:
        self._record_log("rx", {"char_uuid": char_uuid, "hex": packet.hex(), "len": len(packet)})
        decoded = self._reassembler.feed(packet)
        if decoded is None:
            return
        await self._apply_decoded_event(decoded)

    async def _apply_decoded_event(self, ev: DecodedEvent) -> None:
        self.state.last_event_at = _utc_now_iso()
        data = ev.data

        if ev.kind == "device_info":
            for key in ("model", "firmware", "hw_version", "battery"):
                if key in data:
                    setattr(self.state, key, data[key])
            if "charging" in data:
                self.state.charging = bool(data["charging"])
        elif ev.kind == "battery":
            if "battery" in data:
                self.state.battery = data["battery"]
            if "charging" in data:
                self.state.charging = bool(data["charging"])
        elif ev.kind == "activity_day":
            for key in ("steps", "distance_m", "calories"):
                if key in data:
                    setattr(self.state, key, data[key])
        elif ev.kind == "alarms" and "alarms" in data:
            self.state.alarms = list(data["alarms"])
        elif ev.kind == "watchface_info":
            self.state.watchfaces_info = dict(data)
        elif ev.kind == "watchface_apply_ack":
            self._wf_apply_ack_data = dict(data)
            self._wf_apply_ack_event.set()
        elif ev.kind == "watchface_status":
            code = data.get("code")
            if code == 0x02:
                self._wf_ready_event.set()
            elif code == 0x06 and "section" in data:
                self._wf_resend_section = int(data["section"])
                self._wf_resend_event.set()
            elif code == 0x07:
                self._wf_continue_event.set()
            elif code == 0x01:
                self._wf_success_event.set()
            elif code in (0x03, 0x04, 0x05):
                self._wf_fail_code = int(code)
                self._wf_fail_event.set()
        elif ev.kind == "watchface_activated":
            self._wf_activated_data = dict(data)
            self._wf_activated_event.set()
        elif ev.kind == "schedule":
            self.state.schedule_info = dict(data)
        elif ev.kind == "music_control" and "action" in data:
            result = await self.macro_engine.execute(str(data["action"]), data)
            self._record_log("macro", result)
        elif ev.kind == "music_volume" and "volume_percent" in data:
            result = await self.macro_engine.set_absolute_volume(int(data["volume_percent"]))
            self._record_log("macro", result)
        elif ev.kind == "find_phone" and "state" in data:
            macro_event = "FIND_PHONE_START" if data["state"] == "START" else "FIND_PHONE_STOP"
            context = {"title": "Find Phone", "body": f"Watch requested {macro_event}"}
            result = await self.macro_engine.execute(macro_event, context)
            self._record_log("macro", result)

        self._record_log("decoded", {"event_kind": ev.kind, "cmd": ev.cmd, "data": data})
        self.broadcast(
            {
                "type": "event",
                "event": {"kind": ev.kind, "cmd": ev.cmd, "data": data, "raw_hex": ev.raw_hex},
                "state": self.get_state(),
            }
        )

    async def refresh_info(self) -> None:
        """Request updated device info, daily activity metrics, alarms, and watchface info."""
        await self.write_packets(
            [
                build_get_all(CMD_DEVICE_INFO),
                build_get_all(CMD_ACTIVITY_DAY),
                build_get_all(CMD_ALARM),
                build_get_all(CMD_WATCHFACE),
            ]
        )

    async def sync_time(self) -> None:
        """Synchronize watch clock and timezone with host local time."""
        await self.write_packets([build_set_time()])

    async def send_notification(self, title: str, body: str, app_icon: int = 4) -> None:
        """Push a text notification onto the watch screen."""
        await self.write_packets(build_notification(title, body, app_icon=app_icon))

    async def find_watch(self, start: bool = True) -> None:
        """Trigger or stop the watch vibration/ring alert."""
        await self.write_packets([build_find_watch(start=start)])

    async def set_alarms(self, alarms: Sequence[AlarmEntry | dict[str, Any]]) -> None:
        """Configure up to 5 watch alarms and update cached state."""
        entries = [
            item
            if isinstance(item, AlarmEntry)
            else AlarmEntry(
                slot=int(item["slot"]),
                hour=int(item["hour"]),
                minute=int(item["minute"]),
                enabled=bool(item.get("enabled", True)),
                weekday_mask=int(item.get("weekday_mask", 0)),
            )
            for item in alarms
        ]
        await self.write_packets(build_alarms(entries))
        self.state.alarms = [asdict(entry) for entry in entries[:5]]
        self.broadcast({"type": "state", "state": self.get_state()})

    async def set_weather(self, weather: WeatherPayload | dict[str, Any]) -> None:
        """Push weather data to the watch display."""
        payload = (
            weather
            if isinstance(weather, WeatherPayload)
            else WeatherPayload(
                city=str(weather["city"]),
                temp_c=int(round(float(weather["temp_c"]))),
                high_c=int(round(float(weather["high_c"]))),
                low_c=int(round(float(weather["low_c"]))),
                humidity=int(weather.get("humidity", 50)),
                uv_index=int(weather.get("uv_index", 2)),
                condition=str(weather.get("condition", "clear")),
                timestamp=weather.get("timestamp"),
            )
        )
        await self.write_packets(build_weather(payload))

    async def set_weather_forecast(
        self,
        timestamp: int,
        hourly: list[HourlyForecastEntry],
        daily: list[DailyForecastEntry],
    ) -> None:
        """Push 24h hourly and 7-day solar/lunar weather forecast to the watch."""
        await self.write_packets(build_weather_forecast(timestamp, hourly=hourly, daily=daily))

    async def set_contacts(self, contacts: Sequence[ContactEntry | dict[str, Any]]) -> None:
        """Sync up to 20 quick contacts to the watch."""
        entries = [
            item
            if isinstance(item, ContactEntry)
            else ContactEntry(name=str(item["name"]), number=str(item["number"]))
            for item in contacts
        ]
        await self.write_packets(build_contacts(entries))

    async def set_music_info(
        self,
        artist: str,
        track: str,
        playing: bool = True,
        vol_current: int = 8,
        vol_max: int = 15,
    ) -> None:
        """Push active track metadata and volume level to the watch music screen."""
        await self.write_packets(
            build_music_info(
                artist=artist,
                track=track,
                playing=playing,
                vol_current=vol_current,
                vol_max=vol_max,
            )
        )

    async def _write_data_frame(self, client: BleakClient, pkt: bytes, log_tx: bool = True) -> None:
        async with self._write_lock:
            await client.write_gatt_char(UUID_CHAR_DATA_WRITE, pkt, response=False)
            if log_tx:
                self._record_log("tx", {"char_uuid": UUID_CHAR_DATA_WRITE, "hex": pkt.hex(), "len": len(pkt)})

    def _set_upload_state(self, broadcast: bool = True, **updates: Any) -> None:
        self.upload_state.update(updates)
        if broadcast:
            self.broadcast({"type": "watchface_upload", **self.upload_state})

    def _clear_watchface_waiters(self) -> None:
        self._wf_apply_ack_event.clear()
        self._wf_ready_event.clear()
        self._wf_continue_event.clear()
        self._wf_resend_event.clear()
        self._wf_success_event.clear()
        self._wf_fail_event.clear()
        self._wf_activated_event.clear()
        self._wf_apply_ack_data = None
        self._wf_activated_data = None
        self._wf_resend_section = None
        self._wf_fail_code = None

    def _consume_resend_section(self, current_section: int, total_sections: int) -> int | None:
        """Consume a pending `0x06` RESEND request and return clamped section index."""
        if not self._wf_resend_event.is_set():
            return None
        requested = self._wf_resend_section
        self._wf_resend_event.clear()
        self._wf_continue_event.clear()
        self._wf_resend_section = None
        if requested is None:
            return current_section
        return max(0, min(total_sections - 1, requested))

    async def _apply_watchface_op(self, dial_id: int, version: str, operate: int) -> dict[str, Any]:
        """Send CMD_WATCHFACE apply/delete (`operate` 1=activate, 2=delete) and refresh list."""
        client = self._require_client()
        self._wf_apply_ack_event.clear()
        self._wf_activated_event.clear()
        self._wf_apply_ack_data = None
        self._wf_activated_data = None

        pkt = build_watchface_apply(dial_id, version=version, operate=operate)
        await self._write_data_frame(client, pkt, log_tx=True)
        acked = await _wait_any_event(
            (self._wf_apply_ack_event, self._wf_activated_event),
            timeout=5.0,
        )
        await self.write_packets([build_get_all(CMD_WATCHFACE)])
        return {
            "ok": True,
            "acked": acked,
            "operate": operate,
            "dial_id": dial_id,
            "dial_id_hex": f"{dial_id & 0xFFFFFFFF:08x}",
            "version": version,
            "ack": dict(self._wf_apply_ack_data) if self._wf_apply_ack_data else None,
            "activated": dict(self._wf_activated_data) if self._wf_activated_data else None,
        }

    async def switch_watchface(self, dial_id: int, version: str = "1.0.0") -> dict[str, Any]:
        """Activate an already-installed watchface by numeric 32-bit dial_id."""
        return await self._apply_watchface_op(dial_id, version=version, operate=1)

    async def delete_watchface(self, dial_id: int, version: str = "1.0.0") -> dict[str, Any]:
        """Delete an installed custom watchface from the watch by numeric 32-bit dial_id."""
        return await self._apply_watchface_op(dial_id, version=version, operate=2)

    async def upload_watchface(self, bin_bytes: bytes, version: str = "1.0.0") -> dict[str, Any]:
        """Validate and upload a DM58 v4 `.bin` watchface over BLE (`0xE3`/`0xE4`)."""
        _validate_watchface_preflight(bin_bytes)
        if self._upload_lock.locked():
            raise RuntimeError("Watchface upload already in progress")

        dial_id = struct.unpack_from("<I", bin_bytes, 0)[0]
        total_bytes = len(bin_bytes)

        async with self._upload_lock:
            client = self._require_client()
            if self.state.watch_mtu is None:
                read_char = getattr(client, "read_gatt_char", None)
                if callable(read_char):
                    try:
                        raw_34f1 = await read_char(UUID_CHAR_DATA_WRITE)
                        self.state.watch_mtu = parse_watch_mtu_from_34f1(bytes(raw_34f1))
                    except Exception:
                        pass
            chunk_size = compute_watchface_chunk_size(self.state.watch_mtu)
            self.state.watch_chunk_size = chunk_size
            pacing_sec = 0.005 if chunk_size <= 20 else WATCHFACE_CHUNK_PACING_SEC
            total_sections = (total_bytes + chunk_size - 1) // chunk_size
            emit_stride = max(5, total_sections // 60)

            self._clear_watchface_waiters()
            self.upload_state = _idle_upload_state()
            self._set_upload_state(
                active=True,
                stage="apply",
                percent=0.0,
                section=0,
                total_sections=total_sections,
                bytes_sent=0,
                total_bytes=total_bytes,
                dial_id=dial_id,
                error=None,
            )
            self._record_log(
                "status",
                {
                    "event": "watchface_upload_start",
                    "dial_id": dial_id,
                    "dial_id_hex": f"{dial_id:08x}",
                    "total_bytes": total_bytes,
                    "total_sections": total_sections,
                    "watch_mtu": self.state.watch_mtu,
                    "chunk_size": chunk_size,
                    "flow_sector_bytes": WATCHFACE_FLOW_SECTOR_BYTES,
                },
            )
            try:
                # Step 1: Prepare/apply dial metadata
                await self._write_data_frame(client, build_watchface_apply(dial_id, version=version, operate=1))
                try:
                    await asyncio.wait_for(self._wf_apply_ack_event.wait(), timeout=5.0)
                except asyncio.TimeoutError as exc:
                    raise TimeoutError("Timed out waiting for watchface_apply_ack (0xE3 AB 05)") from exc
                await asyncio.sleep(0.25)

                # Step 2: Start transfer and wait for READY (0x02)
                self._set_upload_state(stage="start")
                self._wf_ready_event.clear()
                await self._write_data_frame(client, build_watchface_start())
                try:
                    await asyncio.wait_for(self._wf_ready_event.wait(), timeout=10.0)
                except asyncio.TimeoutError as exc:
                    raise TimeoutError("Timed out waiting for watchface READY (0x02)") from exc
                await asyncio.sleep(0.25)
                self._wf_continue_event.clear()
                self._wf_resend_event.clear()

                # Step 3: Stream 238-byte 0xE4 chunks with 4 KB flow control & 0x06 resend recovery
                self._set_upload_state(stage="transfer")
                section = 0
                resends = 0
                while section < total_sections:
                    rewind_to = self._consume_resend_section(section, total_sections)
                    if rewind_to is None:
                        offset = section * chunk_size
                        chunk = bin_bytes[offset : offset + chunk_size]
                        wait_flow = should_wait_watchface_flow_ack(section, total_sections, chunk_size=chunk_size)
                        if wait_flow:
                            self._wf_continue_event.clear()

                        await self._write_data_frame(client, build_watchface_chunk(section, chunk), log_tx=False)

                        bytes_sent = offset + len(chunk)
                        should_emit = (section % emit_stride == 0) or wait_flow or (section == total_sections - 1)
                        self._set_upload_state(
                            broadcast=should_emit,
                            section=section + 1,
                            bytes_sent=bytes_sent,
                            percent=round((bytes_sent / total_bytes) * 100.0, 1),
                        )

                        if wait_flow:
                            got_ack = await _wait_any_event(
                                (self._wf_continue_event, self._wf_resend_event, self._wf_fail_event),
                                timeout=15.0,
                            )
                            if not got_ack:
                                raise TimeoutError(
                                    f"Timed out waiting for watchface CONTINUE (0x07) at section {section}/{total_sections}"
                                )
                            if self._wf_fail_event.is_set():
                                raise ValueError(
                                    f"El reloj abortó la transferencia con código 0x{self._wf_fail_code or 0:02X}"
                                )
                            rewind_to = self._consume_resend_section(section, total_sections)
                        else:
                            if section < total_sections - 1:
                                await asyncio.sleep(pacing_sec)
                            section += 1
                            continue

                    if rewind_to is not None:
                        resends += 1
                        if resends > WATCHFACE_MAX_RESENDS:
                            raise TimeoutError(
                                f"Exceeded {WATCHFACE_MAX_RESENDS} watchface resend requests (at section {rewind_to})"
                            )
                        self._record_log("status", {"event": "watchface_resend", "section": rewind_to, "attempt": resends})
                        section = rewind_to
                        await asyncio.sleep(0.05)
                        continue

                    section += 1

                # Step 4: GloryFitPro 500ms settle delay + finish/commit
                self._set_upload_state(stage="finish")
                await asyncio.sleep(0.5)
                self._wf_success_event.clear()
                self._wf_fail_event.clear()
                self._wf_activated_event.clear()
                await self._write_data_frame(client, build_watchface_finish())
                committed = await _wait_any_event(
                    (self._wf_success_event, self._wf_activated_event, self._wf_fail_event),
                    timeout=15.0,
                )
                if not committed:
                    raise TimeoutError("Timed out waiting for watchface commit SUCCESS (0x01) / activated")
                if self._wf_fail_event.is_set() and not self._wf_success_event.is_set():
                    raise ValueError(
                        f"El reloj rechazó la esfera al finalizar (código 0x{self._wf_fail_code or 0:02X})"
                    )

                # Step 5: Refresh installed watchface table so state reflects new active face
                self._set_upload_state(stage="refresh", percent=100.0)
                await self.write_packets([build_get_all(CMD_WATCHFACE)])
                self._set_upload_state(broadcast=False, stage="done", percent=100.0, error=None)
                self._record_log(
                    "status",
                    {
                        "event": "watchface_upload_complete",
                        "dial_id": dial_id,
                        "dial_id_hex": f"{dial_id:08x}",
                        "cmd_data": CMD_WATCHFACE_DATA,
                        "total_bytes": total_bytes,
                    },
                )
                return {
                    "ok": True,
                    "dial_id": dial_id,
                    "dial_id_hex": f"{dial_id:08x}",
                    "version": version,
                    "total_bytes": total_bytes,
                    "total_sections": total_sections,
                    "activated": dict(self._wf_activated_data) if self._wf_activated_data else None,
                }
            except Exception as exc:
                self._set_upload_state(broadcast=False, stage="error", error=str(exc))
                self._record_log("error", {"event": "watchface_upload_failed", "detail": str(exc)})
                raise
            finally:
                self._set_upload_state(broadcast=True, active=False)

    async def raw_write(self, char_uuid: str, hex_data: str, response: bool = False) -> None:
        """Write raw hex payload bytes to an arbitrary GATT characteristic."""
        cleaned = "".join(hex_data.replace(":", " ").replace("-", " ").split())
        if not cleaned:
            raise ValueError("hex_data must not be empty")
        raw = bytes.fromhex(cleaned)
        await self.write_packets([raw], char_uuid=char_uuid, response=response)

    async def probe_get_cmd(self, cmd_byte: int) -> None:
        """Send a GloryFitPro read-all probe (`01 CMD aa aa`) for BLE Lab discovery."""
        await self.write_packets([build_get_all(cmd_byte)])
