"""API and WebSocket integration tests for FastAPI control plane."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app import macros as macros_module
from app import server as server_module
from app.ble_manager import BLEManager, DEFAULT_WATCH_ADDRESS, _idle_upload_state, _validate_watchface_preflight
from app.macros import MacroEngine, MediaSyncBridge, PomodoroTimer
from app.protocol import (
    AlarmEntry,
    ContactEntry,
    DailyForecastEntry,
    HourlyForecastEntry,
    UUID_CHAR_DATA_WRITE,
    WeatherPayload,
)


class FakeBLEManager(BLEManager):
    """In-memory fake BLEManager replacing hardware Bleak transport."""

    def __init__(self, macro_engine: MacroEngine | None = None) -> None:
        super().__init__(macro_engine=macro_engine)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.upload_state = _idle_upload_state()

    def get_state(self) -> dict[str, Any]:
        """Return serialized fake watch state."""
        return super().get_state()

    def get_logs(self) -> list[dict[str, Any]]:
        """Return recorded fake event logs."""
        return super().get_logs()

    def subscribe_events(self) -> asyncio.Queue[dict[str, Any]]:
        """Register an event listener queue."""
        return super().subscribe_events()

    def unsubscribe_events(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Unregister an event listener queue."""
        super().unsubscribe_events(queue)

    def broadcast(self, message: dict[str, Any]) -> None:
        """Broadcast a message to subscribed queues."""
        super().broadcast(message)

    async def scan(self, timeout: float = 6.0) -> list[dict[str, Any]]:
        """Return simulated nearby BLE devices."""
        self.calls.append(("scan", {"timeout": timeout}))
        return [
            {
                "address": DEFAULT_WATCH_ADDRESS,
                "name": "DM58",
                "rssi": -52,
                "uuids": ["00005555-0000-1000-8000-00805f9b34fb"],
                "is_dm58": True,
            }
        ]

    async def connect(self, address: str = DEFAULT_WATCH_ADDRESS) -> dict[str, Any]:
        """Simulate connecting to the target smartwatch."""
        self.calls.append(("connect", {"address": address}))
        self.state.connected = True
        self.state.address = address
        self.state.name = "DM58"
        self.state.mtu = 247
        self._services_cache = [
            {
                "uuid": "00005555-0000-1000-8000-00805f9b34fb",
                "description": "GloryFitPro Service",
                "characteristics": [
                    {
                        "uuid": UUID_CHAR_DATA_WRITE,
                        "description": "Data Write",
                        "properties": ["write-without-response", "write"],
                    }
                ],
            }
        ]
        self._record_log("status", {"event": "connected", "address": address})
        return self.get_state()

    async def disconnect(self) -> dict[str, Any]:
        """Simulate disconnecting from the smartwatch."""
        self.calls.append(("disconnect", {}))
        self.state.connected = False
        self._services_cache = []
        self._subscribed_uuids.clear()
        self._record_log("status", {"event": "disconnected"})
        return self.get_state()

    def get_services(self) -> list[dict[str, Any]]:
        """Return cached fake GATT services."""
        self.calls.append(("get_services", {}))
        return list(self._services_cache)

    async def raw_write(self, char_uuid: str, hex_data: str, response: bool = False) -> None:
        """Validate and record a raw hex GATT write."""
        cleaned = "".join(hex_data.replace(":", " ").replace("-", " ").split())
        if not cleaned:
            raise ValueError("hex_data must not be empty")
        raw = bytes.fromhex(cleaned)
        self.calls.append(
            ("raw_write", {"char_uuid": char_uuid, "hex_data": raw.hex(), "response": response})
        )
        self._record_log("tx", {"char_uuid": char_uuid, "hex": raw.hex(), "len": len(raw)})

    async def probe_get_cmd(self, cmd_byte: int) -> None:
        """Record a BLE Lab probe command."""
        self.calls.append(("probe_get_cmd", {"cmd_byte": cmd_byte}))

    async def subscribe_characteristic(self, char_uuid: str) -> None:
        """Record a characteristic notification subscription."""
        self.calls.append(("subscribe_characteristic", {"char_uuid": char_uuid}))
        self._subscribed_uuids.add(char_uuid)

    async def refresh_info(self) -> None:
        """Record an info refresh request."""
        self.calls.append(("refresh_info", {}))

    async def sync_time(self) -> None:
        """Record a clock sync request."""
        self.calls.append(("sync_time", {}))

    async def send_notification(self, title: str, body: str, app_icon: int = 4) -> None:
        """Record an outgoing watch notification."""
        self.calls.append(("send_notification", {"title": title, "body": body, "app_icon": app_icon}))

    async def find_watch(self, start: bool = True) -> None:
        """Record a find-watch request."""
        self.calls.append(("find_watch", {"start": start}))

    async def set_alarms(self, alarms: Sequence[AlarmEntry | dict[str, Any]]) -> None:
        """Update cached watch alarms and record the call."""
        normalized = [asdict(item) if isinstance(item, AlarmEntry) else dict(item) for item in alarms]
        self.calls.append(("set_alarms", {"alarms": normalized}))
        self.state.alarms = normalized[:5]

    async def set_weather(self, weather: WeatherPayload | dict[str, Any]) -> None:
        """Record a weather update payload."""
        payload = asdict(weather) if isinstance(weather, WeatherPayload) else dict(weather)
        self.calls.append(("set_weather", {"weather": payload}))

    async def set_weather_forecast(
        self,
        timestamp: int,
        hourly: Sequence[HourlyForecastEntry | dict[str, Any]],
        daily: Sequence[DailyForecastEntry | dict[str, Any]],
    ) -> None:
        """Record a 24h hourly and 7-day solar/lunar weather forecast update."""
        self.calls.append(
            (
                "set_weather_forecast",
                {
                    "timestamp": timestamp,
                    "hourly": [asdict(item) if isinstance(item, HourlyForecastEntry) else dict(item) for item in hourly],
                    "daily": [asdict(item) if isinstance(item, DailyForecastEntry) else dict(item) for item in daily],
                },
            )
        )

    async def set_contacts(self, contacts: Sequence[ContactEntry | dict[str, Any]]) -> None:
        """Record synced contacts."""
        normalized = [asdict(item) if isinstance(item, ContactEntry) else dict(item) for item in contacts]
        self.calls.append(("set_contacts", {"contacts": normalized}))

    async def set_music_info(
        self,
        artist: str,
        track: str,
        playing: bool = True,
        vol_current: int = 8,
        vol_max: int = 15,
    ) -> None:
        """Record track metadata pushed to the watch."""
        self.calls.append(
            (
                "set_music_info",
                {
                    "artist": artist,
                    "track": track,
                    "playing": playing,
                    "vol_current": vol_current,
                    "vol_max": vol_max,
                },
            )
        )

    async def switch_watchface(self, dial_id: int, version: str = "1.0.0") -> dict[str, Any]:
        """Simulate activating an installed watchface by dial_id."""
        if not self.state.connected:
            raise RuntimeError("Not connected to watch")
        self.calls.append(("switch_watchface", {"dial_id": dial_id, "version": version}))
        return {
            "ok": True,
            "acked": True,
            "dial_id": dial_id,
            "dial_id_hex": f"{dial_id & 0xFFFFFFFF:08x}",
            "version": version,
        }

    async def delete_watchface(self, dial_id: int, version: str = "1.0.0") -> dict[str, Any]:
        """Simulate deleting an installed watchface by dial_id."""
        if not self.state.connected:
            raise RuntimeError("Not connected to watch")
        self.calls.append(("delete_watchface", {"dial_id": dial_id, "version": version}))
        return {
            "ok": True,
            "acked": True,
            "operate": 2,
            "dial_id": dial_id,
            "dial_id_hex": f"{dial_id & 0xFFFFFFFF:08x}",
            "version": version,
        }

    async def upload_watchface(self, bin_bytes: bytes, version: str = "1.0.0") -> dict[str, Any]:
        """Validate and simulate uploading a DM58 v4 watchface binary."""
        _validate_watchface_preflight(bin_bytes)
        if not self.state.connected:
            raise RuntimeError("Not connected to watch")
        dial_id = int.from_bytes(bin_bytes[:4], "little")
        self.calls.append(("upload_watchface", {"size": len(bin_bytes), "version": version, "dial_id": dial_id}))
        self._set_upload_state(
            broadcast=False,
            active=False,
            stage="done",
            percent=100.0,
            section=1,
            total_sections=1,
            bytes_sent=len(bin_bytes),
            total_bytes=len(bin_bytes),
            dial_id=dial_id,
            error=None,
        )
        return {
            "ok": True,
            "dial_id": dial_id,
            "dial_id_hex": f"{dial_id:08x}",
            "version": version,
            "total_bytes": len(bin_bytes),
            "total_sections": 1,
        }


@pytest.fixture()
def api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, FakeBLEManager]]:
    """Provide isolated TestClient and FakeBLEManager, restoring app.state afterwards."""
    app = server_module.app
    saved_state = (
        getattr(app.state, "ble_manager", None),
        getattr(app.state, "macro_engine", None),
        getattr(app.state, "pomodoro", None),
        getattr(app.state, "media_bridge", None),
    )

    macros_path = tmp_path / "data" / "macros.json"
    watchfaces_dir = tmp_path / "data" / "watchfaces"
    monkeypatch.setattr(macros_module, "DEFAULT_MACROS_PATH", macros_path)
    monkeypatch.setattr(server_module, "WATCHFACES_DIR", watchfaces_dir)
    monkeypatch.setattr(server_module, "DOWNLOAD_DIR", tmp_path / "download")

    macro_engine = MacroEngine(config_path=macros_path)
    fake_ble = FakeBLEManager(macro_engine=macro_engine)

    async def _on_pomodoro_notify(title: str, body: str) -> None:
        fake_ble.broadcast({"type": "pomodoro_notify", "title": title, "body": body})

    def _on_pomodoro_status(status: dict[str, Any]) -> None:
        fake_ble.broadcast({"type": "pomodoro", "pomodoro": status})

    pomodoro = PomodoroTimer(on_notify=_on_pomodoro_notify, on_status=_on_pomodoro_status)
    media_bridge = MediaSyncBridge(
        on_music_update=fake_ble.set_music_info,
        is_connected=lambda: fake_ble.state.connected,
    )

    app.state.macro_engine = macro_engine
    app.state.ble_manager = fake_ble
    app.state.pomodoro = pomodoro
    app.state.media_bridge = media_bridge

    try:
        with TestClient(app) as client:
            yield client, fake_ble
    finally:
        (
            app.state.ble_manager,
            app.state.macro_engine,
            app.state.pomodoro,
            app.state.media_bridge,
        ) = saved_state


def test_health_and_state(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, _ = api_env

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "connected": False}

    state = client.get("/api/state")
    assert state.status_code == 200
    body = state.json()
    assert body["state"]["connected"] is False
    assert isinstance(body["logs"], list)
    assert body["pomodoro"]["state"] == "idle"
    assert "PLAY" in body["macros"]


def test_ble_lifecycle_and_lab_endpoints(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, fake_ble = api_env

    scan_resp = client.post("/api/ble/scan", json={"timeout": 2.0})
    assert scan_resp.status_code == 200
    assert scan_resp.json()["devices"][0]["address"] == DEFAULT_WATCH_ADDRESS

    connect_resp = client.post("/api/ble/connect", json={"address": DEFAULT_WATCH_ADDRESS})
    assert connect_resp.status_code == 200
    assert connect_resp.json()["ok"] is True
    assert connect_resp.json()["state"]["connected"] is True

    services_resp = client.get("/api/ble/services")
    assert services_resp.status_code == 200
    assert len(services_resp.json()["services"]) == 1

    probe_resp = client.post("/api/ble/probe", json={"cmd": 11})
    assert probe_resp.status_code == 200
    assert probe_resp.json() == {"ok": True, "cmd": 11}

    raw_resp = client.post(
        "/api/ble/raw",
        json={"char_uuid": UUID_CHAR_DATA_WRITE, "hex_data": "01 0b aa aa", "response": False},
    )
    assert raw_resp.status_code == 200
    assert raw_resp.json() == {"ok": True}

    disconnect_resp = client.post("/api/ble/disconnect")
    assert disconnect_resp.status_code == 200
    assert disconnect_resp.json()["ok"] is True
    assert disconnect_resp.json()["state"]["connected"] is False

    call_names = [name for name, _ in fake_ble.calls]
    assert call_names == ["scan", "connect", "get_services", "probe_get_cmd", "raw_write", "disconnect"]


def test_watch_control_endpoints(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, fake_ble = api_env

    assert client.post("/api/watch/notify", json={"title": "Alert", "body": "Hello", "icon": 4}).json() == {
        "ok": True
    }
    assert client.post("/api/watch/sync-time").json() == {"ok": True}
    assert client.post("/api/watch/find", json={"start": True}).json() == {"ok": True, "start": True}

    alarms_payload = {"alarms": [{"slot": 1, "hour": 7, "minute": 30, "enabled": True, "weekday_mask": 31}]}
    alarms_resp = client.post("/api/watch/alarms", json=alarms_payload)
    assert alarms_resp.status_code == 200
    assert alarms_resp.json()["ok"] is True
    assert alarms_resp.json()["alarms"] == alarms_payload["alarms"]

    weather_resp = client.post(
        "/api/watch/weather",
        json={"use_open_meteo": False, "city": "Madrid", "temp_c": 22.4, "condition": "clear"},
    )
    assert weather_resp.status_code == 200
    assert weather_resp.json()["ok"] is True
    assert weather_resp.json()["weather"]["temp_c"] == 22

    bad_weather = client.post("/api/watch/weather", json={"use_open_meteo": False, "city": "Madrid"})
    assert bad_weather.status_code == 400

    contacts_resp = client.post(
        "/api/watch/contacts",
        json={"contacts": [{"name": "Ada", "number": "+34123456789"}]},
    )
    assert contacts_resp.status_code == 200
    assert contacts_resp.json() == {"ok": True, "count": 1}

    music_resp = client.post(
        "/api/watch/music",
        json={"artist": "Daft Punk", "track": "Voyager", "playing": True, "vol_current": 10, "vol_max": 15},
    )
    assert music_resp.status_code == 200
    assert music_resp.json() == {"ok": True}

    recorded = {name for name, _ in fake_ble.calls}
    assert {
        "send_notification",
        "sync_time",
        "find_watch",
        "set_alarms",
        "set_weather",
        "set_contacts",
        "set_music_info",
    }.issubset(recorded)


def test_macros_get_and_put_validation(api_env: tuple[TestClient, FakeBLEManager], tmp_path: Path) -> None:
    client, _ = api_env

    get_resp = client.get("/api/macros")
    assert get_resp.status_code == 200
    data = get_resp.json()
    assert "PLAY" in data["mapping"]
    assert "media_play_pause" in data["allowed_actions"]

    put_resp = client.put("/api/macros", json={"mapping": {"PLAY": "notify_desktop"}})
    assert put_resp.status_code == 200
    assert put_resp.json()["ok"] is True
    assert put_resp.json()["mapping"]["PLAY"] == "notify_desktop"
    assert (tmp_path / "data" / "macros.json").is_file()

    bad_resp = client.put("/api/macros", json={"mapping": {"PLAY": "rm_rf_root"}})
    assert bad_resp.status_code == 400


def test_pomodoro_lifecycle(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, _ = api_env

    start_resp = client.post("/api/pomodoro/start", json={"work_minutes": 1.0, "break_minutes": 0.5, "cycles": 2})
    assert start_resp.status_code == 200
    assert start_resp.json()["ok"] is True
    assert start_resp.json()["pomodoro"]["state"] == "work"

    status_resp = client.get("/api/pomodoro")
    assert status_resp.status_code == 200
    assert status_resp.json()["state"] == "work"
    assert status_resp.json()["cycles"] == 2

    stop_resp = client.post("/api/pomodoro/stop")
    assert stop_resp.status_code == 200
    assert stop_resp.json()["ok"] is True
    assert stop_resp.json()["pomodoro"]["state"] == "idle"


def test_watchface_build_list_inspect_download_and_traversal(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, _ = api_env

    build_resp = client.post(
        "/api/watchfaces/build",
        json={"filename": "api_test.bin", "name": "API Test", "label": "API"},
    )
    assert build_resp.status_code == 200
    build_body = build_resp.json()
    assert build_body["ok"] is True
    assert build_body["filename"] == "api_test.bin"
    assert build_body["size"] > 0
    assert build_body["info"]["crc_valid"] is True

    list_resp = client.get("/api/watchfaces")
    assert list_resp.status_code == 200
    assert any(item["filename"] == "api_test.bin" for item in list_resp.json()["watchfaces"])

    download_resp = client.get("/api/watchfaces/download/api_test.bin")
    assert download_resp.status_code == 200
    bin_bytes = download_resp.content
    assert len(bin_bytes) == build_body["size"]

    inspect_json_file = client.post("/api/watchfaces/inspect", json={"filename": "api_test.bin"})
    assert inspect_json_file.status_code == 200
    assert inspect_json_file.json()["info"]["crc_valid"] is True

    inspect_json_b64 = client.post(
        "/api/watchfaces/inspect",
        json={"data_b64": base64.b64encode(bin_bytes).decode("ascii")},
    )
    assert inspect_json_b64.status_code == 200
    assert inspect_json_b64.json()["info"]["crc_valid"] is True

    inspect_multipart = client.post(
        "/api/watchfaces/inspect",
        files={"file": ("api_test.bin", bin_bytes, "application/octet-stream")},
    )
    assert inspect_multipart.status_code == 200
    assert inspect_multipart.json()["info"]["crc_valid"] is True

    for traversal_path in ("/api/watchfaces/download/..%2Fevil.bin", "/api/watchfaces/download/../evil.bin"):
        bad_download = client.get(traversal_path)
        assert bad_download.status_code in (400, 404, 405)

    bad_inspect = client.post("/api/watchfaces/inspect", json={"filename": "../evil.bin"})
    assert bad_inspect.status_code == 400


def test_websocket_init_message(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, _ = api_env

    with client.websocket_connect("/ws") as websocket:
        init_msg = websocket.receive_json()
        assert init_msg["type"] == "init"
        assert init_msg["state"]["connected"] is False
        assert isinstance(init_msg["logs"], list)
        assert init_msg["pomodoro"]["state"] == "idle"


def test_watchface_templates_installed_preview_and_pro_build(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, fake_ble = api_env

    templates_resp = client.get("/api/watchfaces/templates")
    assert templates_resp.status_code == 200
    template_ids = [item["id"] for item in templates_resp.json()["templates"]]
    assert template_ids == ["day_night_horizon", "swiss_chrono_day_night", "vintage_moonphase", "dev_terminal", "solar_cycle", "tactical_chrono", "cyber_telemetry", "minimal_classic"]

    installed_empty = client.get("/api/watchfaces/installed")
    assert installed_empty.status_code == 200
    assert installed_empty.json() == {"watchfaces_info": None}

    fake_ble.state.watchfaces_info = {
        "width": 466,
        "height": 466,
        "max_size_bytes": 679936,
        "custom_slots": 4,
        "installed_count": 20,
        "dial_model_code": "041810119520",
    }
    installed_resp = client.get("/api/watchfaces/installed")
    assert installed_resp.status_code == 200
    assert installed_resp.json()["watchfaces_info"]["dial_model_code"] == "041810119520"
    assert installed_resp.json()["watchfaces_info"]["installed_count"] == 20

    preview_resp = client.post(
        "/api/watchfaces/preview",
        json={"template": "day_night_horizon", "hour": 12, "minute": 30, "steps": 8420},
    )
    assert preview_resp.status_code == 200
    preview_body = preview_resp.json()
    assert preview_body["ok"] is True
    preview_bytes = base64.b64decode(preview_body["preview_png_b64"])
    with Image.open(BytesIO(preview_bytes)) as img:
        assert img.size == (466, 466)
        assert img.mode == "RGBA"

    bad_preview = client.post("/api/watchfaces/preview", json={"template": "nonexistent_template"})
    assert bad_preview.status_code == 400

    build_resp = client.post(
        "/api/watchfaces/build",
        json={"filename": "horizon_pro.bin", "name": "Horizon Pro", "template": "day_night_horizon"},
    )
    assert build_resp.status_code == 200
    build_body = build_resp.json()
    assert build_body["ok"] is True
    assert build_body["filename"] == "horizon_pro.bin"
    assert build_body["size"] <= 679936
    assert build_body["info"]["crc_valid"] is True
    assert build_body["info"]["size_valid"] is True
    assert build_body["info"]["within_dm58_limit"] is True
    assert build_body["info"]["has_hands"] is True
    assert build_body["info"]["has_day_night"] is True
    assert set(build_body["info"]["compression_methods"]) == {"ARGB6666", "RGB565"}
    built_preview = base64.b64decode(build_body["preview_png_b64"])
    assert built_preview.startswith(b"\x89PNG\r\n\x1a\n")


def test_macros_profile_and_media_bridge_endpoints(
    api_env: tuple[TestClient, FakeBLEManager], tmp_path: Path
) -> None:
    client, _ = api_env

    profile_resp = client.post("/api/macros/profile", json={"profile": "presentation"})
    assert profile_resp.status_code == 200
    profile_body = profile_resp.json()
    assert profile_body["ok"] is True
    assert profile_body["profile"] == "presentation"
    assert profile_body["mapping"]["PLAY"] == "mic_mute_toggle"
    assert profile_body["mapping"]["NEXT"] == "slide_next"
    assert (tmp_path / "data" / "macros.json").is_file()

    bad_profile = client.post("/api/macros/profile", json={"profile": "invalid_profile"})
    assert bad_profile.status_code == 400

    bridge_get = client.get("/api/media-bridge")
    assert bridge_get.status_code == 200
    bridge_status = bridge_get.json()
    assert bridge_status["enabled"] is False
    assert bridge_status["running"] is False
    assert isinstance(bridge_status["playerctl_available"], bool)

    bridge_enable = client.post("/api/media-bridge", json={"enabled": True})
    assert bridge_enable.status_code == 200
    assert bridge_enable.json()["ok"] is True
    assert bridge_enable.json()["media_bridge"]["enabled"] is True
    assert bridge_enable.json()["media_bridge"]["running"] is True

    bridge_disable = client.post("/api/media-bridge", json={"enabled": False})
    assert bridge_disable.status_code == 200
    assert bridge_disable.json()["ok"] is True
    assert bridge_disable.json()["media_bridge"]["enabled"] is False
    assert bridge_disable.json()["media_bridge"]["running"] is False


def test_weather_open_meteo_calls_forecast(
    api_env: tuple[TestClient, FakeBLEManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake_ble = api_env
    base_ts = 1_780_000_000

    async def _fake_fetch(_lat: float, _lon: float, city: str) -> tuple[dict[str, Any], list[HourlyForecastEntry], list[DailyForecastEntry]]:
        current = {
            "city": city,
            "temp_c": 23,
            "high_c": 28,
            "low_c": 15,
            "humidity": 40,
            "uv_index": 6,
            "condition": "clear",
            "timestamp": base_ts,
        }
        hourly = [HourlyForecastEntry(timestamp=base_ts + i * 3600, temp_c=20 + i, condition="clear") for i in range(4)]
        daily = [DailyForecastEntry(day_start_ts=base_ts, high_c=28, low_c=15, humidity=40, condition="clear")]
        return current, hourly, daily

    monkeypatch.setattr(server_module, "_fetch_open_meteo", _fake_fetch)

    resp = client.post("/api/watch/weather", json={"use_open_meteo": True, "lat": 40.4, "lon": -3.7, "city": "Madrid"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["hourly_count"] == 4
    assert body["daily_count"] == 1
    assert any(name == "set_weather_forecast" for name, _ in fake_ble.calls)


def test_watchface_switch_upload_and_status(api_env: tuple[TestClient, FakeBLEManager]) -> None:
    client, fake_ble = api_env

    # Initial upload status & /api/state upload_state
    status_init = client.get("/api/watchfaces/upload-status")
    assert status_init.status_code == 200
    assert status_init.json()["upload"]["stage"] == "idle"
    assert client.get("/api/state").json()["upload_state"]["stage"] == "idle"

    # Build a valid DM58 v4 watchface .bin in data/watchfaces
    build_resp = client.post(
        "/api/watchfaces/build",
        json={"filename": "upload_test.bin", "name": "Upload Test", "version": 4},
    )
    assert build_resp.status_code == 200

    # Disconnected -> 409 Conflict
    disconnected_switch = client.post("/api/watchfaces/switch", json={"dial_id": 17945001, "version": "1.0.0"})
    assert disconnected_switch.status_code == 409

    disconnected_upload = client.post(
        "/api/watchfaces/upload",
        json={"filename": "upload_test.bin", "version": "1.0.0"},
    )
    assert disconnected_upload.status_code == 409

    # Connect BLE and perform switch + upload
    assert client.post("/api/ble/connect", json={"address": DEFAULT_WATCH_ADDRESS}).status_code == 200

    switch_resp = client.post("/api/watchfaces/switch", json={"dial_id": 17945001, "version": "1.0.0"})
    assert switch_resp.status_code == 200
    switch_body = switch_resp.json()
    assert switch_body["ok"] is True
    assert switch_body["dial_id"] == 17945001
    assert switch_body["dial_id_hex"] == "0111d1a9"

    upload_resp = client.post(
        "/api/watchfaces/upload",
        json={"filename": "upload_test.bin", "version": "1.0.0"},
    )
    assert upload_resp.status_code == 200
    upload_body = upload_resp.json()
    assert upload_body["ok"] is True
    assert upload_body["result"]["total_bytes"] == build_resp.json()["size"]

    status_done = client.get("/api/watchfaces/upload-status")
    assert status_done.status_code == 200
    assert status_done.json()["upload"]["stage"] == "done"
    assert status_done.json()["upload"]["percent"] == 100.0

    # Path traversal must be rejected with 400
    bad_upload = client.post("/api/watchfaces/upload", json={"filename": "../evil.bin"})
    assert bad_upload.status_code == 400

    # Invalid watchface payload fails pre-flight with 400
    bad_b64_upload = client.post(
        "/api/watchfaces/upload",
        json={"data_b64": base64.b64encode(b"not_a_watchface").decode("ascii")},
    )
    assert bad_b64_upload.status_code == 400

    call_names = [name for name, _ in fake_ble.calls]
    assert "switch_watchface" in call_names
    assert "upload_watchface" in call_names

    del_resp = client.post("/api/watchfaces/delete", json={"dial_id": 17945001, "version": "1.0.0"})
    assert del_resp.status_code == 200
    assert del_resp.json()["operate"] == 2
    assert any(name == "delete_watchface" for name, _ in fake_ble.calls)


def test_imports_convert_list_and_delete(api_env: tuple[TestClient, FakeBLEManager], tmp_path: Path) -> None:
    from tests.test_zepp_import import make_zepp_zip

    client, _ = api_env
    assert client.get("/api/imports").json()["items"] == []

    (tmp_path / "download").mkdir(exist_ok=True)
    make_zepp_zip(tmp_path / "download" / "demo-1-abcdef1234.zip")
    items = client.get("/api/imports").json()["items"]
    assert items[0]["supported"] is True and items[0]["converted"] is False

    res = client.post("/api/imports/convert", json={"name": "demo-1-abcdef1234.zip"})
    assert res.status_code == 200
    assert res.json()["filename"] == "demo.bin"
    assert client.get("/api/imports").json()["items"][0]["converted"] is True
    assert "demo.bin" in [w["filename"] for w in client.get("/api/watchfaces").json()["watchfaces"]]

    assert client.post("/api/imports/convert", json={"name": "../x.zip"}).status_code == 404
    assert client.post("/api/imports/convert-all").json()["results"] == []

    assert client.delete("/api/watchfaces/demo.bin").status_code == 200
    assert client.delete("/api/watchfaces/demo.bin").status_code == 404
    assert client.delete("/api/watchfaces/..%2Fevil.bin").status_code in (400, 404, 405)

    assert client.delete("/api/imports/demo-1-abcdef1234.zip").status_code == 200
    assert client.get("/api/imports").json()["items"] == []
