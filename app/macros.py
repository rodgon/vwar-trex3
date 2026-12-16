"""Desktop macro engine and async Pomodoro timer for DM58 watch events."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable

ALLOWED_ACTIONS: set[str] = {
    "none",
    "media_play_pause",
    "media_next",
    "media_previous",
    "volume_up",
    "volume_down",
    "notify_desktop",
    "mic_mute_toggle",
    "slide_next",
    "slide_prev",
}

DEFAULT_MACRO_MAP: dict[str, str] = {
    "PLAY": "media_play_pause",
    "PAUSE": "media_play_pause",
    "PREVIOUS": "media_previous",
    "NEXT": "media_next",
    "VOLUME_UP": "volume_up",
    "VOLUME_DOWN": "volume_down",
    "FIND_PHONE_START": "notify_desktop",
    "FIND_PHONE_STOP": "none",
}

MACRO_PROFILES: dict[str, dict[str, str]] = {
    "media": dict(DEFAULT_MACRO_MAP),
    "presentation": {
        "PLAY": "mic_mute_toggle",
        "PAUSE": "mic_mute_toggle",
        "PREVIOUS": "slide_prev",
        "NEXT": "slide_next",
        "VOLUME_UP": "volume_up",
        "VOLUME_DOWN": "volume_down",
        "FIND_PHONE_START": "notify_desktop",
        "FIND_PHONE_STOP": "none",
    },
    "focus": {
        "PLAY": "mic_mute_toggle",
        "PAUSE": "mic_mute_toggle",
        "PREVIOUS": "media_previous",
        "NEXT": "media_next",
        "VOLUME_UP": "volume_up",
        "VOLUME_DOWN": "volume_down",
        "FIND_PHONE_START": "notify_desktop",
        "FIND_PHONE_STOP": "none",
    },
}

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MACROS_PATH = _PROJECT_ROOT / "data" / "macros.json"

_ACTION_COMMANDS: dict[str, list[str]] = {
    "media_play_pause": ["playerctl", "play-pause"],
    "media_next": ["playerctl", "next"],
    "media_previous": ["playerctl", "previous"],
    "volume_up": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+5%"],
    "volume_down": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"],
    "mic_mute_toggle": ["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"],
    "slide_next": ["xdotool", "key", "Right"],
    "slide_prev": ["xdotool", "key", "Left"],
}


def _build_result(event: str, action: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"event": event, "action": action, "ok": ok, "detail": detail}


class MacroEngine:
    """Loads, persists, and executes safe desktop actions for watch events."""

    def __init__(self, config_path: Path | str | None = None) -> None:
        self.config_path = Path(config_path) if config_path is not None else DEFAULT_MACROS_PATH
        self._mapping: dict[str, str] = dict(DEFAULT_MACRO_MAP)
        self.load()

    def load(self) -> dict[str, str]:
        """Load macro mappings from JSON, keeping only allowed actions."""
        merged = dict(DEFAULT_MACRO_MAP)
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key, action in raw.items():
                        if isinstance(key, str) and isinstance(action, str) and action in ALLOWED_ACTIONS:
                            merged[key] = action
            except (OSError, json.JSONDecodeError):
                pass
        self._mapping = merged
        return dict(self._mapping)

    def save(self) -> None:
        """Persist current macro mapping to disk."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(self._mapping, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def get_mapping(self) -> dict[str, str]:
        """Return a shallow copy of the current event-to-action mapping."""
        return dict(self._mapping)

    def update_mapping(self, mapping: dict[str, str]) -> dict[str, str]:
        """Validate and save updated event-to-action mappings."""
        for event, action in mapping.items():
            if not isinstance(event, str) or not event.strip():
                raise ValueError(f"Invalid macro event name: {event!r}")
            if action not in ALLOWED_ACTIONS:
                raise ValueError(f"Unsupported macro action {action!r} for event {event!r}")
        self._mapping.update(mapping)
        self.save()
        return dict(self._mapping)

    def apply_profile(self, profile_name: str) -> dict[str, str]:
        """Apply a named preset macro profile and persist it to disk."""
        if profile_name not in MACRO_PROFILES:
            raise ValueError(f"Unknown macro profile: {profile_name!r}")
        return self.update_mapping(dict(MACRO_PROFILES[profile_name]))

    def _resolve_command(self, event: str, action: str, context: dict[str, Any] | None) -> list[str]:
        if action == "notify_desktop":
            ctx = context or {}
            title = str(ctx.get("title") or "DM58 Watch")
            body = str(ctx.get("body") or f"Watch event: {event}")
            return ["notify-send", title, body]
        return list(_ACTION_COMMANDS[action])

    async def _run_command(self, event: str, action: str, cmd: list[str]) -> dict[str, Any]:
        executable = shutil.which(cmd[0])
        if not executable:
            return _build_result(event, action, False, f"executable not found: {cmd[0]}")

        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *cmd[1:],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        except (OSError, asyncio.TimeoutError) as exc:
            return _build_result(event, action, False, str(exc))

        output = (stderr or stdout or b"").decode("utf-8", errors="replace").strip()
        ok = proc.returncode == 0
        detail = output or ("ok" if ok else f"exit code {proc.returncode}")
        return _build_result(event, action, ok, detail)

    async def execute(self, event: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute the configured desktop action for a watch event without shell=True."""
        action = self._mapping.get(event, "none")
        if action == "none" or action not in ALLOWED_ACTIONS:
            return _build_result(event, action, True, "no-op")
        cmd = self._resolve_command(event, action, context)
        return await self._run_command(event, action, cmd)

    async def set_absolute_volume(self, percent: int) -> dict[str, Any]:
        """Set default PulseAudio/PipeWire sink volume to an exact percentage (0..100)."""
        pct = max(0, min(100, int(percent)))
        result = await self._run_command(
            "VOLUME_SET",
            "set_absolute_volume",
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"],
        )
        result["volume_percent"] = pct
        return result


class PomodoroTimer:
    """Async Pomodoro cycle timer emitting status updates and phase notifications."""

    def __init__(
        self,
        on_notify: Callable[[str, str], Awaitable[Any]] | None = None,
        on_status: Callable[[dict[str, Any]], Awaitable[Any] | None] | None = None,
    ) -> None:
        self._on_notify = on_notify
        self._on_status = on_status
        self.state: str = "idle"
        self.work_minutes: float = 25.0
        self.break_minutes: float = 5.0
        self.cycles: int = 4
        self.current_cycle: int = 0
        self.remaining_seconds: int = 0
        self._task: asyncio.Task[None] | None = None

    def status(self) -> dict[str, Any]:
        """Return a serializable snapshot of the timer state."""
        return {
            "state": self.state,
            "work_minutes": self.work_minutes,
            "break_minutes": self.break_minutes,
            "cycles": self.cycles,
            "current_cycle": self.current_cycle,
            "remaining_seconds": self.remaining_seconds,
        }

    async def _emit_status(self) -> None:
        if not self._on_status:
            return
        res = self._on_status(self.status())
        if asyncio.iscoroutine(res):
            await res

    async def _emit_notify(self, title: str, body: str) -> None:
        if self._on_notify:
            await self._on_notify(title, body)

    async def start(
        self,
        work_minutes: float = 25.0,
        break_minutes: float = 5.0,
        cycles: int = 4,
    ) -> dict[str, Any]:
        """Start (or restart) a Pomodoro session."""
        if work_minutes <= 0 or break_minutes < 0 or cycles < 1:
            raise ValueError("Invalid Pomodoro parameters")
        await self.stop()
        self.work_minutes = float(work_minutes)
        self.break_minutes = float(break_minutes)
        self.cycles = int(cycles)
        self.current_cycle = 1
        self.state = "work"
        self.remaining_seconds = max(1, round(self.work_minutes * 60))
        self._task = asyncio.create_task(self._run_loop())
        await self._emit_status()
        return self.status()

    async def stop(self) -> dict[str, Any]:
        """Cancel any active Pomodoro session and reset state to idle."""
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.state = "idle"
        self.current_cycle = 0
        self.remaining_seconds = 0
        await self._emit_status()
        return self.status()

    async def _countdown(self, phase: str, duration_seconds: float, cycle: int) -> None:
        self.state = phase
        self.current_cycle = cycle
        remaining = max(0.0, duration_seconds)
        self.remaining_seconds = int(round(remaining))
        await self._emit_status()
        while remaining > 0:
            step = min(1.0, remaining)
            await asyncio.sleep(step)
            remaining -= step
            self.remaining_seconds = max(0, int(round(remaining)))
            await self._emit_status()

    async def _run_loop(self) -> None:
        try:
            for cycle in range(1, self.cycles + 1):
                await self._emit_notify("Pomodoro", f"Work cycle {cycle}/{self.cycles} started")
                await self._countdown("work", self.work_minutes * 60.0, cycle)

                if self.break_minutes > 0:
                    await self._emit_notify("Pomodoro", f"Break started ({cycle}/{self.cycles})")
                    await self._countdown("break", self.break_minutes * 60.0, cycle)

            await self._emit_notify("Pomodoro", "All Pomodoro cycles completed")
        finally:
            self.state = "idle"
            self.current_cycle = 0
            self.remaining_seconds = 0
            self._task = None
            await self._emit_status()


async def _exec_quiet(executable: str, *args: str, timeout: float = 2.0) -> tuple[int, str]:
    """Run a subprocess without shell=True and return (returncode, stdout)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return -1, ""
    return proc.returncode or 0, stdout.decode("utf-8", errors="replace").strip()


class MediaSyncBridge:
    """Optional background MPRIS/playerctl poller pushing track updates to the watch."""

    def __init__(
        self,
        on_music_update: Callable[[str, str, bool, int, int], Awaitable[Any]] | None = None,
        is_connected: Callable[[], bool] | None = None,
        poll_interval: float = 3.0,
    ) -> None:
        self._on_music_update = on_music_update
        self._is_connected = is_connected
        self.poll_interval = poll_interval
        self.enabled: bool = False
        self.last_track: dict[str, Any] | None = None
        self._last_sent_key: tuple[str, str, bool] | None = None
        self._task: asyncio.Task[None] | None = None

    def status(self) -> dict[str, Any]:
        """Return bridge runtime status and last observed track."""
        return {
            "enabled": self.enabled,
            "running": self._task is not None and not self._task.done(),
            "playerctl_available": shutil.which("playerctl") is not None,
            "last_track": dict(self.last_track) if self.last_track is not None else None,
        }

    async def start(self) -> dict[str, Any]:
        """Enable and start the background MPRIS polling loop."""
        self.enabled = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())
        return self.status()

    async def stop(self) -> dict[str, Any]:
        """Disable and cancel the background MPRIS polling loop."""
        self.enabled = False
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        return self.status()

    async def _read_sink_volume(self) -> tuple[int, int]:
        pactl_bin = shutil.which("pactl")
        if not pactl_bin:
            return 8, 15
        rc, out = await _exec_quiet(pactl_bin, "get-sink-volume", "@DEFAULT_SINK@")
        if rc != 0:
            return 8, 15
        match = re.search(r"(\d+)%", out)
        if not match:
            return 8, 15
        pct = max(0, min(100, int(match.group(1))))
        return round(pct * 15 / 100), 15

    async def poll_once(self) -> dict[str, Any] | None:
        """Query playerctl once and forward track updates if changed and connected."""
        playerctl_bin = shutil.which("playerctl")
        if not playerctl_bin:
            return None
        rc, out = await _exec_quiet(
            playerctl_bin,
            "metadata",
            "--format",
            "{{artist}}||{{title}}||{{status}}",
        )
        if rc != 0 or "||" not in out:
            return None

        artist_raw, title_raw, status_raw = out.split("||", 2)
        artist = artist_raw.strip()
        title = title_raw.strip()
        playing = status_raw.strip().lower() == "playing"
        if not artist and not title:
            return None

        track_info = {"artist": artist, "title": title, "playing": playing}
        self.last_track = track_info
        connected = self._is_connected() if self._is_connected is not None else True
        if not connected:
            self._last_sent_key = None
            return track_info

        key = (artist, title, playing)
        if key != self._last_sent_key and self._on_music_update is not None:
            vol_current, vol_max = await self._read_sink_volume()
            try:
                await self._on_music_update(artist, title, playing, vol_current, vol_max)
                self._last_sent_key = key
            except Exception:
                pass
        return track_info

    async def _run_loop(self) -> None:
        try:
            while self.enabled:
                await self.poll_once()
                await asyncio.sleep(self.poll_interval)
        finally:
            self._task = None
