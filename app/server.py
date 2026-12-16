"""FastAPI control plane, REST endpoints, WebSocket stream, and static UI mount."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import fields as dataclass_fields, is_dataclass
import inspect
from io import BytesIO
import json
from pathlib import Path
import time
from typing import Any, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ble_manager import BLEManager, DEFAULT_WATCH_ADDRESS
from app.macros import ALLOWED_ACTIONS, MACRO_PROFILES, MacroEngine, MediaSyncBridge, PomodoroTimer
from app.protocol import DailyForecastEntry, HourlyForecastEntry

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = _PROJECT_ROOT / "static"
WATCHFACES_DIR = _PROJECT_ROOT / "data" / "watchfaces"
DOWNLOAD_DIR = _PROJECT_ROOT / "download"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

_WMO_CODE_MAP: dict[int, str] = {
    0: "clear",
    1: "partly_cloudy",
    2: "partly_cloudy",
    3: "cloudy",
    45: "fog",
    48: "fog",
    51: "light_rain",
    53: "light_rain",
    55: "light_rain",
    56: "light_rain",
    57: "light_rain",
    61: "light_rain",
    63: "rain",
    65: "heavy_rain",
    66: "sleet",
    67: "sleet",
    71: "light_snow",
    73: "snow",
    75: "heavy_snow",
    77: "light_snow",
    80: "showers",
    81: "rain",
    82: "heavy_rain",
    85: "snow",
    86: "heavy_snow",
    95: "thunderstorm",
    96: "hail",
    99: "hail",
}


def wmo_to_condition(code: int | None) -> str:
    """Map an Open-Meteo WMO weather code to a GloryFitPro condition key."""
    if code is None:
        return "clear"
    return _WMO_CODE_MAP.get(int(code), "clear")


def _safe_watchface_path(filename: str) -> Path:
    if (
        not filename
        or Path(filename).name != filename
        or "/" in filename
        or "\\" in filename
        or filename in (".", "..")
        or not filename.endswith(".bin")
    ):
        raise HTTPException(status_code=400, detail="Invalid watchface filename")
    base = WATCHFACES_DIR.resolve()
    target = (base / filename).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="Invalid watchface path")
    return target


def _load_watchface_api() -> tuple[Any, Any, Any]:
    try:
        from app.watchface import WatchfaceSpec, build_watchface_bin, inspect_watchface_bin
    except ImportError as exc:
        raise HTTPException(status_code=501, detail=f"Watchface module unavailable: {exc}") from exc
    return WatchfaceSpec, build_watchface_bin, inspect_watchface_bin


class ScanRequest(BaseModel):
    timeout: float = Field(default=6.0, ge=0.5, le=30.0)


class ConnectRequest(BaseModel):
    address: str = DEFAULT_WATCH_ADDRESS


class RawWriteRequest(BaseModel):
    char_uuid: str
    hex_data: str
    response: bool = False


class ProbeRequest(BaseModel):
    cmd: int = Field(ge=0, le=255)


class SubscribeRequest(BaseModel):
    char_uuid: str


class NotifyRequest(BaseModel):
    title: str
    body: str
    icon: int = Field(default=4, ge=0, le=255)


class FindRequest(BaseModel):
    start: bool = True


class AlarmItem(BaseModel):
    slot: int = Field(ge=1, le=5)
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)
    enabled: bool = True
    weekday_mask: int = Field(default=0, ge=0, le=127)


class AlarmsRequest(BaseModel):
    alarms: list[AlarmItem]


class WeatherRequest(BaseModel):
    use_open_meteo: bool = False
    lat: float | None = None
    lon: float | None = None
    city: str = "Madrid"
    temp_c: float | None = None
    high_c: float | None = None
    low_c: float | None = None
    humidity: int = Field(default=50, ge=0, le=100)
    uv_index: int = Field(default=2, ge=0, le=15)
    condition: str = "clear"


class ContactItem(BaseModel):
    name: str
    number: str


class ContactsRequest(BaseModel):
    contacts: list[ContactItem]


class MusicRequest(BaseModel):
    artist: str
    track: str
    playing: bool = True
    vol_current: int = Field(default=8, ge=0, le=63)
    vol_max: int = Field(default=15, ge=1, le=63)


class PomodoroStartRequest(BaseModel):
    work_minutes: float = Field(default=25.0, gt=0)
    break_minutes: float = Field(default=5.0, ge=0)
    cycles: int = Field(default=4, ge=1, le=24)


class MacroProfileRequest(BaseModel):
    profile: str


class MediaBridgeRequest(BaseModel):
    enabled: bool


class WatchfaceSwitchRequest(BaseModel):
    dial_id: int
    version: str = Field(default="1.0.0", min_length=1, max_length=16)


def _init_app_state(target_app: FastAPI) -> None:
    if not hasattr(target_app.state, "macro_engine") or target_app.state.macro_engine is None:
        target_app.state.macro_engine = MacroEngine()
    if not hasattr(target_app.state, "ble_manager") or target_app.state.ble_manager is None:
        target_app.state.ble_manager = BLEManager(macro_engine=target_app.state.macro_engine)
    if not hasattr(target_app.state, "pomodoro") or target_app.state.pomodoro is None:

        async def _on_pomodoro_notify(title: str, body: str) -> None:
            ble: BLEManager = target_app.state.ble_manager
            ble.broadcast({"type": "pomodoro_notify", "title": title, "body": body})
            if ble.state.connected:
                try:
                    await ble.send_notification(title, body)
                except Exception:
                    pass

        def _on_pomodoro_status(status: dict[str, Any]) -> None:
            ble: BLEManager = target_app.state.ble_manager
            ble.broadcast({"type": "pomodoro", "pomodoro": status})

        target_app.state.pomodoro = PomodoroTimer(
            on_notify=_on_pomodoro_notify,
            on_status=_on_pomodoro_status,
        )
    if not hasattr(target_app.state, "media_bridge") or target_app.state.media_bridge is None:

        async def _on_media_update(
            artist: str,
            track: str,
            playing: bool,
            vol_current: int,
            vol_max: int,
        ) -> None:
            ble: BLEManager = target_app.state.ble_manager
            if ble.state.connected:
                await ble.set_music_info(
                    artist=artist,
                    track=track,
                    playing=playing,
                    vol_current=vol_current,
                    vol_max=vol_max,
                )

        def _is_ble_connected() -> bool:
            ble: BLEManager | None = getattr(target_app.state, "ble_manager", None)
            return bool(ble is not None and ble.state.connected)

        target_app.state.media_bridge = MediaSyncBridge(
            on_music_update=_on_media_update,
            is_connected=_is_ble_connected,
        )


@asynccontextmanager
async def lifespan(target_app: FastAPI) -> AsyncIterator[None]:
    """Ensure shared managers exist and clean up BLE/timers on shutdown."""
    _init_app_state(target_app)
    WATCHFACES_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    try:
        yield
    finally:
        media_bridge: MediaSyncBridge | None = getattr(target_app.state, "media_bridge", None)
        if media_bridge is not None:
            await media_bridge.stop()
        pomodoro: PomodoroTimer | None = getattr(target_app.state, "pomodoro", None)
        if pomodoro is not None:
            await pomodoro.stop()
        ble: BLEManager | None = getattr(target_app.state, "ble_manager", None)
        if ble is not None:
            await ble.disconnect()


app = FastAPI(title="DM58 / VWAR T-Rex 3 Control Center", lifespan=lifespan)
_init_app_state(app)


def get_ble(request: Request) -> BLEManager:
    """Resolve active BLEManager from app.state for easy test injection."""
    return request.app.state.ble_manager


def get_macros(request: Request) -> MacroEngine:
    """Resolve active MacroEngine from app.state."""
    return request.app.state.macro_engine


def get_pomodoro(request: Request) -> PomodoroTimer:
    """Resolve active PomodoroTimer from app.state."""
    return request.app.state.pomodoro


def get_media_bridge(request: Request) -> MediaSyncBridge:
    """Resolve active MediaSyncBridge from app.state."""
    return request.app.state.media_bridge


async def _run_ble_op(coro: Any) -> Any:
    try:
        return await coro
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (TimeoutError, ConnectionError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/health")
async def health(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Healthcheck endpoint."""
    return {"status": "ok", "connected": ble.state.connected}


@app.get("/api/state")
async def get_state(
    ble: BLEManager = Depends(get_ble),
    macros: MacroEngine = Depends(get_macros),
    pomodoro: PomodoroTimer = Depends(get_pomodoro),
    media_bridge: MediaSyncBridge = Depends(get_media_bridge),
) -> dict[str, Any]:
    """Return combined watch state, recent logs, Pomodoro status, and macro mappings."""
    return {
        "state": ble.get_state(),
        "upload_state": getattr(ble, "upload_state", {}),
        "logs": ble.get_logs(),
        "pomodoro": pomodoro.status(),
        "macros": macros.get_mapping(),
        "media_bridge": media_bridge.status(),
    }


@app.post("/api/ble/scan")
async def ble_scan(body: ScanRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Scan for nearby BLE devices."""
    devices = await ble.scan(timeout=body.timeout)
    return {"devices": devices}


@app.post("/api/ble/connect")
async def ble_connect(body: ConnectRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Connect to the target smartwatch address and run handshake."""
    try:
        state = await ble.connect(address=body.address)
    except ConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"BLE connect failed: {exc}") from exc
    return {"ok": True, "state": state}


@app.post("/api/ble/disconnect")
async def ble_disconnect(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Disconnect from the smartwatch."""
    state = await ble.disconnect()
    return {"ok": True, "state": state}


@app.get("/api/ble/services")
async def ble_services(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Return cached GATT services and characteristics."""
    return {"services": ble.get_services()}


@app.post("/api/ble/raw")
async def ble_raw_write(body: RawWriteRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Write raw hex payload bytes to a GATT characteristic."""
    await _run_ble_op(ble.raw_write(body.char_uuid, body.hex_data, response=body.response))
    return {"ok": True}


@app.post("/api/ble/probe")
async def ble_probe(body: ProbeRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Send a GloryFitPro read-all probe packet."""
    await _run_ble_op(ble.probe_get_cmd(body.cmd))
    return {"ok": True, "cmd": body.cmd}


@app.post("/api/ble/subscribe")
async def ble_subscribe(body: SubscribeRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Subscribe to notifications on a GATT characteristic."""
    await _run_ble_op(ble.subscribe_characteristic(body.char_uuid))
    return {"ok": True, "char_uuid": body.char_uuid}


@app.post("/api/watch/refresh")
async def watch_refresh(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Request updated device info, activity metrics, and alarms."""
    await _run_ble_op(ble.refresh_info())
    return {"ok": True}


@app.post("/api/watch/sync-time")
async def watch_sync_time(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Sync watch clock and timezone."""
    await _run_ble_op(ble.sync_time())
    return {"ok": True}


@app.post("/api/watch/notify")
async def watch_notify(body: NotifyRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Send a text notification to the watch."""
    await _run_ble_op(ble.send_notification(body.title, body.body, app_icon=body.icon))
    return {"ok": True}


@app.post("/api/watch/find")
async def watch_find(body: FindRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Start or stop watch find vibration."""
    await _run_ble_op(ble.find_watch(start=body.start))
    return {"ok": True, "start": body.start}


@app.post("/api/watch/alarms")
async def watch_alarms(body: AlarmsRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Configure watch alarms."""
    payload = [item.model_dump() for item in body.alarms]
    await _run_ble_op(ble.set_alarms(payload))
    return {"ok": True, "alarms": ble.state.alarms}


async def _fetch_open_meteo(
    lat: float,
    lon: float,
    city: str,
) -> tuple[dict[str, Any], list[HourlyForecastEntry], list[DailyForecastEntry]]:
    params = {
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,relative_humidity_2m,weather_code",
        "hourly": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,uv_index_max,weather_code,sunrise,sunset",
        "timeformat": "unixtime",
        "forecast_days": 7,
        "timezone": "auto",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(OPEN_METEO_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Open-Meteo request failed: {exc}") from exc

    current = data.get("current") or {}
    hourly = data.get("hourly") or {}
    daily = data.get("daily") or {}

    ts = int(current.get("time") or time.time())
    temp_c = current.get("temperature_2m", 20.0)
    highs = daily.get("temperature_2m_max") or [temp_c]
    lows = daily.get("temperature_2m_min") or [temp_c]
    uvs = daily.get("uv_index_max") or [2]
    humidity = int(round(float(current.get("relative_humidity_2m", 50))))

    current_dict = {
        "city": city,
        "temp_c": round(float(temp_c)),
        "high_c": round(float(highs[0])),
        "low_c": round(float(lows[0])),
        "humidity": humidity,
        "uv_index": int(round(float(uvs[0]))),
        "condition": wmo_to_condition(current.get("weather_code")),
        "timestamp": ts,
    }

    h_times = hourly.get("time") or []
    h_temps = hourly.get("temperature_2m") or []
    h_codes = hourly.get("weather_code") or []
    h_indices = [i for i, t in enumerate(h_times) if t is not None and int(t) >= ts - 3600]
    if not h_indices:
        h_indices = list(range(len(h_times)))
    hourly_entries: list[HourlyForecastEntry] = []
    for idx in h_indices[:24]:
        if idx >= len(h_temps) or h_temps[idx] is None:
            continue
        hourly_entries.append(
            HourlyForecastEntry(
                timestamp=int(h_times[idx]),
                temp_c=int(round(float(h_temps[idx]))),
                condition=wmo_to_condition(h_codes[idx] if idx < len(h_codes) else None),
            )
        )

    d_times = daily.get("time") or []
    d_codes = daily.get("weather_code") or []
    d_sunrises = daily.get("sunrise") or []
    d_sunsets = daily.get("sunset") or []
    daily_entries: list[DailyForecastEntry] = []
    for idx in range(min(7, len(d_times))):
        if d_times[idx] is None:
            continue
        hi = highs[idx] if idx < len(highs) and highs[idx] is not None else temp_c
        lo = lows[idx] if idx < len(lows) and lows[idx] is not None else temp_c
        sr = d_sunrises[idx] if idx < len(d_sunrises) and d_sunrises[idx] is not None else None
        ss = d_sunsets[idx] if idx < len(d_sunsets) and d_sunsets[idx] is not None else None
        daily_entries.append(
            DailyForecastEntry(
                day_start_ts=int(d_times[idx]),
                high_c=int(round(float(hi))),
                low_c=int(round(float(lo))),
                humidity=humidity,
                condition=wmo_to_condition(d_codes[idx] if idx < len(d_codes) else None),
                sunrise_ts=int(sr) if sr is not None else None,
                sunset_ts=int(ss) if ss is not None else None,
            )
        )

    return current_dict, hourly_entries, daily_entries


@app.post("/api/watch/weather")
async def watch_weather(body: WeatherRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Push direct weather values or live Open-Meteo 7-day weather to the watch."""
    if body.use_open_meteo:
        if body.lat is None or body.lon is None:
            raise HTTPException(status_code=400, detail="lat and lon are required when use_open_meteo=true")
        weather, hourly, daily = await _fetch_open_meteo(body.lat, body.lon, body.city)
        await _run_ble_op(ble.set_weather(weather))
        ts = int(weather.get("timestamp") or time.time())
        await _run_ble_op(ble.set_weather_forecast(ts, hourly, daily))
        return {
            "ok": True,
            "weather": weather,
            "hourly_count": len(hourly),
            "daily_count": len(daily),
        }

    if body.temp_c is None:
        raise HTTPException(status_code=400, detail="temp_c is required when use_open_meteo=false")
    weather = {
        "city": body.city,
        "temp_c": round(body.temp_c),
        "high_c": round(body.high_c if body.high_c is not None else body.temp_c),
        "low_c": round(body.low_c if body.low_c is not None else body.temp_c),
        "humidity": body.humidity,
        "uv_index": body.uv_index,
        "condition": body.condition,
    }
    await _run_ble_op(ble.set_weather(weather))
    return {"ok": True, "weather": weather}


@app.post("/api/watch/contacts")
async def watch_contacts(body: ContactsRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Sync quick contacts to the watch."""
    payload = [item.model_dump() for item in body.contacts]
    await _run_ble_op(ble.set_contacts(payload))
    return {"ok": True, "count": len(payload[:20])}


@app.post("/api/watch/music")
async def watch_music(body: MusicRequest, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Push active track metadata to the watch music screen."""
    await _run_ble_op(
        ble.set_music_info(
            artist=body.artist,
            track=body.track,
            playing=body.playing,
            vol_current=body.vol_current,
            vol_max=body.vol_max,
        )
    )
    return {"ok": True}


@app.get("/api/macros")
async def get_macros_endpoint(macros: MacroEngine = Depends(get_macros)) -> dict[str, Any]:
    """Return current macro mappings, allowed actions, and available profiles."""
    return {
        "mapping": macros.get_mapping(),
        "allowed_actions": sorted(ALLOWED_ACTIONS),
        "profiles": list(MACRO_PROFILES.keys()),
    }


@app.put("/api/macros")
async def put_macros_endpoint(
    payload: dict[str, Any],
    macros: MacroEngine = Depends(get_macros),
) -> dict[str, Any]:
    """Update and persist watch event macro mappings."""
    mapping_raw = payload.get("mapping", payload)
    if not isinstance(mapping_raw, dict):
        raise HTTPException(status_code=400, detail="Expected mapping object")
    try:
        updated = macros.update_mapping({str(k): str(v) for k, v in mapping_raw.items()})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "mapping": updated}


@app.post("/api/macros/profile")
async def apply_macro_profile_endpoint(
    body: MacroProfileRequest,
    macros: MacroEngine = Depends(get_macros),
) -> dict[str, Any]:
    """Apply a named macro profile ('media', 'presentation', or 'focus')."""
    try:
        mapping = macros.apply_profile(body.profile)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "profile": body.profile, "mapping": mapping}


@app.get("/api/media-bridge")
async def get_media_bridge_endpoint(
    media_bridge: MediaSyncBridge = Depends(get_media_bridge),
) -> dict[str, Any]:
    """Return current MPRIS/playerctl media sync bridge status."""
    return media_bridge.status()


@app.post("/api/media-bridge")
async def set_media_bridge_endpoint(
    body: MediaBridgeRequest,
    media_bridge: MediaSyncBridge = Depends(get_media_bridge),
) -> dict[str, Any]:
    """Enable or disable the automatic MPRIS/playerctl media sync bridge."""
    status = await media_bridge.start() if body.enabled else await media_bridge.stop()
    return {"ok": True, "media_bridge": status}


@app.get("/api/pomodoro")
async def get_pomodoro_endpoint(pomodoro: PomodoroTimer = Depends(get_pomodoro)) -> dict[str, Any]:
    """Return current Pomodoro timer status."""
    return pomodoro.status()


@app.post("/api/pomodoro/start")
async def start_pomodoro_endpoint(
    body: PomodoroStartRequest,
    pomodoro: PomodoroTimer = Depends(get_pomodoro),
) -> dict[str, Any]:
    """Start a Pomodoro session."""
    status = await pomodoro.start(
        work_minutes=body.work_minutes,
        break_minutes=body.break_minutes,
        cycles=body.cycles,
    )
    return {"ok": True, "pomodoro": status}


@app.post("/api/pomodoro/stop")
async def stop_pomodoro_endpoint(pomodoro: PomodoroTimer = Depends(get_pomodoro)) -> dict[str, Any]:
    """Stop the active Pomodoro session."""
    status = await pomodoro.stop()
    return {"ok": True, "pomodoro": status}


_SIM_PARAM_KEYS: tuple[str, ...] = (
    "hour",
    "minute",
    "second",
    "anim_frame",
    "battery",
    "steps",
    "heart_rate",
    "calories",
    "distance_km",
    "temp_c",
)


def _build_watchface_spec(watchface_spec_cls: Any, payload: dict[str, Any]) -> Any:
    spec_fields = {k: v for k, v in payload.items() if k != "filename"}
    if "bg_image_b64" in spec_fields and "bg_image_bytes" not in spec_fields:
        b64_raw = spec_fields.pop("bg_image_b64")
        if b64_raw:
            spec_fields["bg_image_bytes"] = base64.b64decode(str(b64_raw))
    if is_dataclass(watchface_spec_cls):
        allowed_keys = {f.name for f in dataclass_fields(watchface_spec_cls)}
        spec_fields = {k: v for k, v in spec_fields.items() if k in allowed_keys}
    return watchface_spec_cls(**spec_fields)


def _history_path() -> Path:
    return WATCHFACES_DIR.parent / "watchface_history.json"


def _load_watchface_history() -> dict[str, str]:
    path = _history_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k).lower(): str(v) for k, v in raw.items() if k and v}
    except (OSError, ValueError):
        pass
    return {}


def _record_watchface_name(dial_id_hex: str | None, label: str | None) -> None:
    if not dial_id_hex or not label:
        return
    key = str(dial_id_hex).strip().lower()
    clean = Path(str(label)).name
    if not key or not clean:
        return
    history = _load_watchface_history()
    if history.get(key) == clean:
        return
    history[key] = clean
    path = _history_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(history, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


@app.get("/api/watchfaces")
async def list_watchfaces() -> dict[str, Any]:
    """List generated watchface binaries in data/watchfaces plus known dial_id history."""
    WATCHFACES_DIR.mkdir(parents=True, exist_ok=True)
    history = _load_watchface_history()
    history_dirty = False
    items = []
    for path in sorted(WATCHFACES_DIR.glob("*.bin")):
        if path.is_file():
            entry: dict[str, Any] = {"filename": path.name, "size": path.stat().st_size}
            try:
                with path.open("rb") as fp:
                    hdr = fp.read(4)
                if len(hdr) == 4:
                    dial_id = int.from_bytes(hdr, "little")
                    hex_id = f"{dial_id:08x}"
                    entry["dial_id_dec"] = dial_id
                    entry["dial_id_hex"] = hex_id
                    if history.get(hex_id) != path.name:
                        history[hex_id] = path.name
                        history_dirty = True
            except OSError:
                pass
            items.append(entry)
    if history_dirty:
        try:
            _history_path().parent.mkdir(parents=True, exist_ok=True)
            _history_path().write_text(json.dumps(history, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        except OSError:
            pass
    return {"watchfaces": items, "history": history}


@app.get("/api/watchfaces/installed")
async def get_installed_watchfaces(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Return cached watchface capabilities and installed watchfaces from CMD_WATCHFACE."""
    return {"watchfaces_info": ble.state.watchfaces_info}


@app.get("/api/watchfaces/upload-status")
async def get_watchface_upload_status(ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Return current BLE watchface upload progress state."""
    return {"upload": getattr(ble, "upload_state", {})}


@app.post("/api/watchfaces/switch")
async def switch_watchface_endpoint(
    body: WatchfaceSwitchRequest,
    ble: BLEManager = Depends(get_ble),
) -> dict[str, Any]:
    """Activate an already-installed watchface on the connected DM58 by dial_id."""
    return await _run_ble_op(ble.switch_watchface(body.dial_id, version=body.version))


@app.post("/api/watchfaces/delete")
async def delete_watchface_endpoint(
    body: WatchfaceSwitchRequest,
    ble: BLEManager = Depends(get_ble),
) -> dict[str, Any]:
    """Delete an installed custom watchface on the connected DM58 by dial_id."""
    return await _run_ble_op(ble.delete_watchface(body.dial_id, version=body.version))


@app.get("/api/watchfaces/templates")
async def get_watchface_templates() -> dict[str, Any]:
    """Return built-in watchface templates from app.watchface."""
    try:
        from app.watchface import list_templates
    except ImportError as exc:
        raise HTTPException(status_code=501, detail=f"Watchface templates unavailable: {exc}") from exc
    templates = list_templates()
    if isinstance(templates, dict) and "templates" in templates:
        return templates
    return {"templates": templates}


@app.post("/api/watchfaces/preview")
async def preview_watchface_endpoint(payload: dict[str, Any]) -> dict[str, Any]:
    """Render a live simulation preview PNG for a WatchfaceSpec payload."""
    try:
        from app.watchface import WatchfaceSpec, render_simulation_frame
    except ImportError as exc:
        raise HTTPException(status_code=501, detail=f"Watchface simulation unavailable: {exc}") from exc

    try:
        spec = _build_watchface_spec(WatchfaceSpec, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid watchface spec: {exc}") from exc

    sim_kwargs = {k: payload[k] for k in _SIM_PARAM_KEYS if k in payload and payload[k] is not None}
    sig = inspect.signature(render_simulation_frame)
    if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        sim_kwargs = {k: v for k, v in sim_kwargs.items() if k in sig.parameters}

    try:
        rendered = render_simulation_frame(spec, **sim_kwargs)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Watchface preview failed: {exc}") from exc

    if isinstance(rendered, (bytes, bytearray)):
        png_bytes = bytes(rendered)
    elif hasattr(rendered, "save"):
        buf = BytesIO()
        rendered.save(buf, format="PNG")
        png_bytes = buf.getvalue()
    else:
        raise HTTPException(status_code=500, detail="Unexpected watchface preview return type")

    return {"ok": True, "preview_png_b64": base64.b64encode(png_bytes).decode("ascii")}


@app.post("/api/watchfaces/build")
async def build_watchface_endpoint(payload: dict[str, Any]) -> dict[str, Any]:
    """Build a DM58 watchface binary from a WatchfaceSpec payload."""
    WatchfaceSpec, build_watchface_bin, inspect_watchface_bin = _load_watchface_api()
    raw_name = str(payload.get("filename") or payload.get("name") or "custom_watchface")
    stem = Path(raw_name).stem or "custom_watchface"
    safe_filename = f"{stem}.bin"
    target = _safe_watchface_path(safe_filename)

    try:
        spec = _build_watchface_spec(WatchfaceSpec, payload)
        result = build_watchface_bin(spec)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Watchface build failed: {exc}") from exc

    WATCHFACES_DIR.mkdir(parents=True, exist_ok=True)
    preview_b64: str | None = None
    if isinstance(result, tuple) and len(result) == 2:
        binary = bytes(result[0])
        preview_b64 = base64.b64encode(bytes(result[1])).decode("ascii")
    elif isinstance(result, (bytes, bytearray)):
        binary = bytes(result)
    elif isinstance(result, Path):
        binary = result.read_bytes()
    else:
        raise HTTPException(status_code=500, detail="Unexpected watchface build return type")

    target.write_bytes(binary)
    info = inspect_watchface_bin(binary)
    response: dict[str, Any] = {
        "ok": True,
        "filename": safe_filename,
        "size": len(binary),
        "download_url": f"/api/watchfaces/download/{safe_filename}",
        "info": info,
    }
    if preview_b64 is not None:
        response["preview_png_b64"] = preview_b64
    return response


def _extract_multipart_file(body: bytes, content_type: str) -> bytes | None:
    """Extract the first multipart file part without requiring python-multipart."""
    boundary_token = "boundary="
    if boundary_token not in content_type:
        return None
    boundary = content_type.split(boundary_token, 1)[1].split(";", 1)[0].strip().strip('"').encode("latin-1")
    delimiter = b"--" + boundary
    for part in body.split(delimiter):
        if b"\r\n\r\n" not in part:
            continue
        headers_raw, payload = part.split(b"\r\n\r\n", 1)
        if b'name="file"' in headers_raw or b"filename=" in headers_raw:
            return payload[:-2] if payload.endswith(b"\r\n") else payload
    return None


async def _extract_watchface_payload(request: Request) -> tuple[bytes, str, str | None]:
    """Extract raw .bin bytes, optional version, and optional source filename."""
    content_type = request.headers.get("content-type", "")
    data: bytes = b""
    version = "1.0.0"
    source_name: str | None = None
    if "multipart/form-data" in content_type:
        try:
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="Missing multipart 'file' field")
            data = await upload.read()
            if getattr(upload, "filename", None):
                source_name = str(upload.filename)
            if form.get("version"):
                version = str(form.get("version"))
        except AssertionError:
            extracted = _extract_multipart_file(await request.body(), content_type)
            if extracted is None:
                raise HTTPException(status_code=400, detail="Missing multipart 'file' field")
            data = extracted
    elif "application/json" in content_type:
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Expected JSON object")
        version = str(body.get("version") or "1.0.0")
        if body.get("filename"):
            source_name = str(body.get("filename"))
        if "data_b64" in body:
            try:
                data = base64.b64decode(str(body["data_b64"]))
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid base64 watchface payload: {exc}") from exc
        else:
            filename = str(body.get("filename", ""))
            target = _safe_watchface_path(filename)
            if not target.is_file():
                raise HTTPException(status_code=404, detail="Watchface not found")
            data = target.read_bytes()
    else:
        data = await request.body()

    if not data:
        raise HTTPException(status_code=400, detail="Empty watchface payload")
    return data, version, source_name


@app.post("/api/watchfaces/upload")
async def upload_watchface_endpoint(request: Request, ble: BLEManager = Depends(get_ble)) -> dict[str, Any]:
    """Validate and upload a DM58 .bin watchface over BLE."""
    data, version, source_name = await _extract_watchface_payload(request)
    res = await _run_ble_op(ble.upload_watchface(data, version=version))
    if len(data) >= 4 and source_name:
        _record_watchface_name(f"{int.from_bytes(data[:4], 'little'):08x}", source_name)
    return {"ok": True, "result": res}


@app.post("/api/watchfaces/inspect")
async def inspect_watchface_endpoint(request: Request) -> dict[str, Any]:
    """Inspect an uploaded .bin file or existing generated watchface."""
    _, _, inspect_watchface_bin = _load_watchface_api()
    data, _, _ = await _extract_watchface_payload(request)
    try:
        info = inspect_watchface_bin(data)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Watchface inspect failed: {exc}") from exc
    return {"ok": True, "info": info}


@app.get("/api/watchfaces/download/{filename}")
async def download_watchface(filename: str) -> FileResponse:
    """Safely download a generated watchface .bin by basename."""
    target = _safe_watchface_path(filename)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Watchface not found")
    return FileResponse(path=target, filename=filename, media_type="application/octet-stream")


@app.get("/api/watchfaces/preview-bin/{filename}")
async def preview_saved_watchface(filename: str) -> Response:
    """Decode and return the circular PNG preview embedded inside a saved `.bin`."""
    from app.watchface import extract_preview_png

    target = _safe_watchface_path(filename)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Watchface not found")
    try:
        png = await asyncio.to_thread(extract_preview_png, target.read_bytes())
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"No se pudo decodificar la vista previa: {exc}") from exc
    if not png:
        raise HTTPException(status_code=404, detail="La esfera no contiene vista previa")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.delete("/api/watchfaces/{filename}")
async def delete_saved_watchface(filename: str) -> dict[str, Any]:
    """Delete a generated watchface .bin from data/watchfaces."""
    target = _safe_watchface_path(filename)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Watchface not found")
    target.unlink()
    return {"ok": True, "removed": filename}


class ImportNameRequest(BaseModel):
    name: str


@app.get("/api/imports")
async def list_imports() -> dict[str, Any]:
    """List Zepp OS watchface packages found in download/ and whether they are already converted."""
    from app.zepp_import import list_sources

    items = await asyncio.to_thread(list_sources, DOWNLOAD_DIR, WATCHFACES_DIR)
    return {"directory": str(DOWNLOAD_DIR), "items": items}


def _convert_one(name: str) -> dict[str, Any]:
    from app.zepp_import import ZeppImportError, convert_source

    base = DOWNLOAD_DIR.resolve()
    source = (base / name).resolve()
    if Path(name).name != name or source.parent != base or not source.exists():
        raise HTTPException(status_code=404, detail="Origen no encontrado en download/")
    try:
        res = convert_source(source, WATCHFACES_DIR)
        _record_watchface_name(res.get("dial_id_hex"), res.get("filename"))
        return res
    except ZeppImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/imports/convert")
async def convert_import(body: ImportNameRequest) -> dict[str, Any]:
    """Convert one Zepp package from download/ into a DM58 .bin in data/watchfaces."""
    return await asyncio.to_thread(_convert_one, body.name)


@app.post("/api/imports/convert-all")
async def convert_all_imports() -> dict[str, Any]:
    """Convert every supported, not yet converted package from download/."""
    from app.zepp_import import list_sources

    items = await asyncio.to_thread(list_sources, DOWNLOAD_DIR, WATCHFACES_DIR)
    results: list[dict[str, Any]] = []
    for item in items:
        if not item.get("supported") or (item.get("converted") and not item.get("outdated")):
            continue
        try:
            res = await asyncio.to_thread(_convert_one, item["name"])
            results.append({"name": item["name"], "ok": True, "filename": res["filename"], "size": res["size"]})
        except HTTPException as exc:
            results.append({"name": item["name"], "ok": False, "error": str(exc.detail)})
        except Exception as exc:  # noqa: BLE001 - one bad package must not stop the batch
            results.append({"name": item["name"], "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return {"ok": True, "results": results}


@app.delete("/api/imports/{name}")
async def delete_import(name: str) -> dict[str, Any]:
    """Delete a package from download/ together with its converted .bin."""
    from app.zepp_import import ZeppImportError, delete_source

    try:
        return await asyncio.to_thread(delete_source, DOWNLOAD_DIR, WATCHFACES_DIR, name)
    except ZeppImportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.websocket("/ws")
async def websocket_stream(websocket: WebSocket) -> None:
    """Stream real-time BLE and Pomodoro JSON events over WebSocket."""
    await websocket.accept()
    ble: BLEManager = websocket.app.state.ble_manager
    pomodoro: PomodoroTimer = websocket.app.state.pomodoro
    queue = ble.subscribe_events()
    try:
        await websocket.send_json(
            {
                "type": "init",
                "state": ble.get_state(),
                "logs": ble.get_logs(),
                "pomodoro": pomodoro.status(),
            }
        )
        while True:
            recv_task = asyncio.create_task(websocket.receive_text())
            queue_task = asyncio.create_task(queue.get())
            done, pending = await asyncio.wait(
                {recv_task, queue_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if queue_task in done:
                await websocket.send_json(queue_task.result())
            if recv_task in done:
                recv_task.result()
    except WebSocketDisconnect:
        pass
    finally:
        ble.unsubscribe_events(queue)


STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
