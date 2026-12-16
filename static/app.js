"use strict";

const WEEKDAY_LABELS = ["Dom", "Lun", "Mar", "Mié", "Jue", "Vie", "Sáb"];
const DM58_MAX_BYTES = 679936;

const ACTION_LABELS = {
  media_play_pause: "Reproducir / Pausar (playerctl)",
  media_next: "Siguiente pista (playerctl)",
  media_previous: "Pista anterior (playerctl)",
  volume_up: "Subir volumen +5% (pactl)",
  volume_down: "Bajar volumen -5% (pactl)",
  mic_mute_toggle: "Silenciar / Activar micrófono (pactl)",
  slide_next: "Siguiente diapositiva (xdotool)",
  slide_prev: "Diapositiva anterior (xdotool)",
  notify_desktop: "Notificación escritorio (notify-send)",
  none: "Sin acción (ninguna)",
};

const TEMPLATE_DISPLAY_NAMES = {
  day_night_horizon: "Horizonte Día/Noche Ultra (Estilo A)",
  swiss_chrono_day_night: "Cronógrafo Suizo Día/Noche (Estilo B)",
  vintage_moonphase: "VWAR Vintage Lunar (Blanco Perla · 4 Fases)",
  dev_terminal: "Pizarra Matemática HD (Globo Solar · 4 Fases)",
  solar_cycle: "Ciclo Solar 24h (Amanecer→Sol→Atardecer→Noche)",
};

const appState = {
  ble: {},
  pomodoro: { state: "idle", current_cycle: 0, cycles: 0, remaining_seconds: 0 },
  macros: {},
  allowedActions: Object.keys(ACTION_LABELS),
  mediaBridge: { enabled: false, running: false, playerctl_available: false, last_track: null },
  mediaBridgePollTimer: null,
  watchfaceNamesById: {},
  contacts: [
    { name: "Casa", number: "600111222" },
  ],
  templates: [],
  sim: {
    hour: 10,
    minute: 9,
    second: 30,
    anim_frame: 0,
    battery: 85,
    steps: 6420,
    heart_rate: 72,
    temp_c: 22,
  },
  motionPlaying: false,
  motionTimer: null,
  sweepRunning: false,
  sweepTimer: null,
  previewDebounceTimer: null,
  previewSeq: 0,
  previewAbort: null,
  previewInFlight: false,
  wfBgImageB64: null,
  wfBgImageObj: null,
  lastBuiltFilename: null,
  uploadActive: false,
  autoScrollLogs: true,
  ws: null,
  wsReconnectTimer: null,
};

const $ = (id) => document.getElementById(id);

function showToast(message, kind = "info") {
  const container = $("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4200);
}

async function apiJson(url, options = {}) {
  const config = { ...options };
  if (config.body && typeof config.body === "object" && !(config.body instanceof FormData)) {
    config.headers = { "Content-Type": "application/json", ...(config.headers || {}) };
    config.body = JSON.stringify(config.body);
  }
  const resp = await fetch(url, config);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Error HTTP ${resp.status}`);
  }
  return data;
}

async function runAction(btn, task, successMsg) {
  const prevDisabled = btn ? btn.disabled : false;
  if (btn) btn.disabled = true;
  try {
    const res = await task();
    if (successMsg) showToast(successMsg, "ok");
    return res;
  } catch (err) {
    showToast(err.message || "Error inesperado", "err");
    return null;
  } finally {
    if (btn) btn.disabled = prevDisabled;
  }
}

function formatTimeIso(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString("es-ES", { hour12: false });
}

function formatClockSeconds(totalSeconds) {
  const secs = Math.max(0, Math.round(Number(totalSeconds) || 0));
  const m = String(Math.floor(secs / 60)).padStart(2, "0");
  const s = String(secs % 60).padStart(2, "0");
  return `${m}:${s}`;
}

/* ---------- Tabs ---------- */
function setupTabs() {
  const buttons = document.querySelectorAll(".tab-btn");
  const panels = document.querySelectorAll(".tab-panel");
  buttons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      buttons.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      panels.forEach((p) => {
        p.classList.toggle("active", p.id === `tab-${target}`);
      });
    });
  });
}

/* ---------- Watch State Rendering ---------- */
function renderWatchState(state) {
  if (!state) return;
  appState.ble = state;

  const connected = Boolean(state.connected);
  const pill = $("bleStatusPill");
  const dot = $("bleStatusDot");
  pill.classList.toggle("connected", connected);
  pill.classList.toggle("disconnected", !connected);
  dot.className = `dot ${connected ? "ok" : "err"}`;
  $("bleStatusText").textContent = connected ? "Conectado" : "Desconectado";

  const mac = state.address || "—";
  const mtu = state.mtu || "—";
  $("bleMetaText").textContent = `MAC: ${mac} · MTU: ${mtu}`;
  if (state.address && !$("bleMacInput").matches(":focus")) {
    $("bleMacInput").value = state.address;
  }

  $("statBattery").textContent = state.battery != null ? `${state.battery}%` : "—%";
  $("statCharging").textContent = state.charging ? "Estado: Cargando ⚡" : "Estado: Batería";

  $("statSteps").textContent = state.steps != null ? Number(state.steps).toLocaleString("es-ES") : "—";
  const dist = state.distance_m != null ? state.distance_m : 0;
  const kcal = state.calories != null ? state.calories : 0;
  $("statActivitySub").textContent = `${dist} m · ${kcal} kcal`;

  $("statModel").textContent = state.model || state.name || "—";
  $("statFwHw").textContent = `FW: ${state.firmware || "—"} · HW: ${state.hw_version || "—"}`;
  $("statLastEventTime").textContent = formatTimeIso(state.last_event_at);

  if (Array.isArray(state.alarms) && state.alarms.length > 0) {
    renderAlarms(state.alarms);
  }
  if (state.watchfaces_info) {
    renderInstalledWatchfaces(state.watchfaces_info);
  }
  updateBuiltUploadButtonState();
}

function renderLastEvent(ev) {
  if (!ev) return;
  const summary = `${ev.kind || "event"} (0x${Number(ev.cmd || 0).toString(16).padStart(2, "0")})`;
  $("statLastEventDetail").textContent = summary;
}

/* ---------- Alarms (5 slots) ---------- */
function renderAlarms(alarmsFromState = []) {
  const container = $("alarmsContainer");
  const bySlot = new Map();
  alarmsFromState.forEach((a) => {
    if (a && a.slot >= 1 && a.slot <= 5) bySlot.set(Number(a.slot), a);
  });

  container.innerHTML = "";
  for (let slot = 1; slot <= 5; slot += 1) {
    const item = bySlot.get(slot) || { slot, hour: 7, minute: 30, enabled: false, weekday_mask: 0 };
    const hh = String(Number(item.hour) || 0).padStart(2, "0");
    const mm = String(Number(item.minute) || 0).padStart(2, "0");
    const mask = Number(item.weekday_mask) || 0;

    const row = document.createElement("div");
    row.className = "alarm-row";
    row.dataset.slot = String(slot);

    const slotLabel = document.createElement("span");
    slotLabel.className = "mono";
    slotLabel.textContent = `#${slot}`;

    const timeInput = document.createElement("input");
    timeInput.type = "time";
    timeInput.className = "alarm-time";
    timeInput.value = `${hh}:${mm}`;

    const enabledLabel = document.createElement("label");
    enabledLabel.className = "checkbox-inline";
    const enabledCb = document.createElement("input");
    enabledCb.type = "checkbox";
    enabledCb.className = "alarm-enabled";
    enabledCb.checked = Boolean(item.enabled);
    enabledLabel.append(enabledCb, document.createTextNode("Activa"));

    const daysWrap = document.createElement("div");
    daysWrap.className = "weekdays";
    WEEKDAY_LABELS.forEach((dayName, bit) => {
      const chip = document.createElement("label");
      chip.className = "day-chip";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "alarm-day";
      cb.dataset.bit = String(bit);
      cb.checked = Boolean(mask & (1 << bit));
      chip.append(cb, document.createTextNode(dayName));
      daysWrap.appendChild(chip);
    });

    row.append(slotLabel, timeInput, enabledLabel, daysWrap);
    container.appendChild(row);
  }
}

function collectAlarmsPayload() {
  const rows = document.querySelectorAll("#alarmsContainer .alarm-row");
  return Array.from(rows).map((row) => {
    const slot = Number(row.dataset.slot);
    const [hStr, mStr] = (row.querySelector(".alarm-time").value || "07:00").split(":");
    const enabled = row.querySelector(".alarm-enabled").checked;
    let mask = 0;
    row.querySelectorAll(".alarm-day").forEach((cb) => {
      if (cb.checked) mask |= 1 << Number(cb.dataset.bit);
    });
    return {
      slot,
      hour: Number(hStr) || 0,
      minute: Number(mStr) || 0,
      enabled,
      weekday_mask: mask,
    };
  });
}

/* ---------- Quick Contacts ---------- */
function renderContacts() {
  const container = $("contactsContainer");
  container.innerHTML = "";
  if (appState.contacts.length === 0) {
    const empty = document.createElement("div");
    empty.className = "metric-sub";
    empty.textContent = "Sin contactos. Pulsa «+ Añadir» para crear uno.";
    container.appendChild(empty);
    return;
  }

  appState.contacts.forEach((contact, idx) => {
    const row = document.createElement("div");
    row.className = "contact-row";

    const nameIn = document.createElement("input");
    nameIn.type = "text";
    nameIn.placeholder = "Nombre";
    nameIn.value = contact.name;
    nameIn.addEventListener("input", () => {
      appState.contacts[idx].name = nameIn.value;
    });

    const numIn = document.createElement("input");
    numIn.type = "text";
    numIn.placeholder = "Teléfono";
    numIn.value = contact.number;
    numIn.addEventListener("input", () => {
      appState.contacts[idx].number = numIn.value;
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-sm btn-danger";
    delBtn.textContent = "✕";
    delBtn.title = "Eliminar contacto";
    delBtn.addEventListener("click", () => {
      appState.contacts.splice(idx, 1);
      renderContacts();
    });

    row.append(nameIn, numIn, delBtn);
    container.appendChild(row);
  });
}

/* ---------- BLE Scan & Header Controls ---------- */
function renderScanResults(devices) {
  const tbody = $("scanResultsBody");
  tbody.innerHTML = "";
  if (!devices || devices.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4" class="metric-sub">No se encontraron dispositivos BLE.</td></tr>';
    return;
  }

  devices.forEach((dev) => {
    const tr = document.createElement("tr");

    const tdName = document.createElement("td");
    tdName.textContent = dev.name || "(Sin nombre)";
    if (dev.is_dm58) {
      const badge = document.createElement("span");
      badge.className = "badge badge-orange";
      badge.style.marginLeft = "6px";
      badge.textContent = "DM58";
      tdName.appendChild(badge);
    }

    const tdMac = document.createElement("td");
    tdMac.className = "mono";
    tdMac.textContent = dev.address;

    const tdRssi = document.createElement("td");
    tdRssi.className = "mono";
    tdRssi.textContent = dev.rssi != null ? `${dev.rssi} dBm` : "—";

    const tdAct = document.createElement("td");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-sm btn-primary";
    btn.textContent = "Conectar";
    btn.addEventListener("click", () => connectBleAddress(dev.address, btn));
    tdAct.appendChild(btn);

    tr.append(tdName, tdMac, tdRssi, tdAct);
    tbody.appendChild(tr);
  });
}

async function performBleScan(triggerBtn) {
  const data = await runAction(
    triggerBtn,
    () => apiJson("/api/ble/scan", { method: "POST", body: { timeout: 6.0 } }),
    "Escaneo BLE completado"
  );
  if (data) renderScanResults(data.devices || []);
}

async function connectBleAddress(address, triggerBtn) {
  const mac = (address || $("bleMacInput").value || "").trim();
  if (!mac) {
    showToast("Introduce una dirección MAC válida", "err");
    return;
  }
  $("bleMacInput").value = mac;
  const data = await runAction(
    triggerBtn,
    () => apiJson("/api/ble/connect", { method: "POST", body: { address: mac } }),
    `Conectado a ${mac}`
  );
  if (data && data.state) {
    renderWatchState(data.state);
    refreshGattServices();
  }
}

/* ---------- Macro Mapper & Pomodoro & Media ---------- */
function renderMacrosTable() {
  const tbody = $("macrosTableBody");
  tbody.innerHTML = "";
  const entries = Object.entries(appState.macros || {});
  if (entries.length === 0) {
    tbody.innerHTML = '<tr><td colspan="2" class="metric-sub">Sin macros cargadas.</td></tr>';
    return;
  }

  entries.forEach(([eventName, currentAction]) => {
    const tr = document.createElement("tr");
    const tdEv = document.createElement("td");
    tdEv.className = "mono";
    tdEv.textContent = eventName;

    const tdAct = document.createElement("td");
    const sel = document.createElement("select");
    sel.dataset.event = eventName;
    appState.allowedActions.forEach((act) => {
      const opt = document.createElement("option");
      opt.value = act;
      opt.textContent = ACTION_LABELS[act] || act;
      opt.selected = act === currentAction;
      sel.appendChild(opt);
    });
    tdAct.appendChild(sel);
    tr.append(tdEv, tdAct);
    tbody.appendChild(tr);
  });
}

async function applyMacroProfile(profile, btn) {
  const res = await runAction(
    btn,
    () => apiJson("/api/macros/profile", { method: "POST", body: { profile } }),
    `Perfil "${profile}" aplicado`
  );
  if (res && res.mapping) {
    appState.macros = res.mapping;
    renderMacrosTable();
  }
}

function renderMediaBridgeStatus(status) {
  if (!status) return;
  appState.mediaBridge = status;
  const available = Boolean(status.playerctl_available);
  const running = Boolean(status.running);

  const pBadge = $("mediaBridgePlayerctlBadge");
  pBadge.textContent = available ? "playerctl: disponible" : "playerctl: no instalado";
  pBadge.className = `badge ${available ? "badge-ok" : "badge-err"}`;

  const sBadge = $("mediaBridgeStateBadge");
  sBadge.textContent = running ? "Sincronizando" : "Detenido";
  sBadge.className = `badge ${running ? "badge-ok" : "badge-cyan"}`;

  const track = status.last_track;
  const trackTextEl = $("mediaBridgeTrackText");
  const playBadgeEl = $("mediaBridgePlayBadge");
  if (track && (track.artist || track.title)) {
    trackTextEl.textContent = `${track.artist || "Desconocido"} — ${track.title || "Sin título"}`;
    playBadgeEl.textContent = track.playing ? "PLAY" : "PAUSA";
    playBadgeEl.className = `badge ${track.playing ? "badge-orange" : "badge"}`;
  } else {
    trackTextEl.textContent = "Sin reproducción detectada";
    playBadgeEl.textContent = "—";
    playBadgeEl.className = "badge";
  }

  const toggleBtn = $("btnToggleMediaBridge");
  toggleBtn.textContent = running ? "Detener sincronización playerctl" : "Activar sincronización playerctl";
  toggleBtn.className = `btn ${running ? "btn-danger" : "btn-primary"}`;

  if (running && !appState.mediaBridgePollTimer) {
    appState.mediaBridgePollTimer = setInterval(() => {
      refreshMediaBridge();
    }, 4000);
  } else if (!running && appState.mediaBridgePollTimer) {
    clearInterval(appState.mediaBridgePollTimer);
    appState.mediaBridgePollTimer = null;
  }
}

async function refreshMediaBridge(btn = null) {
  const data = btn
    ? await runAction(btn, () => apiJson("/api/media-bridge"), "Estado multimedia actualizado")
    : await apiJson("/api/media-bridge").catch(() => null);
  if (data) renderMediaBridgeStatus(data);
}

async function toggleMediaBridge(btn) {
  const nextEnabled = !Boolean(appState.mediaBridge.running);
  const res = await runAction(
    btn,
    () => apiJson("/api/media-bridge", { method: "POST", body: { enabled: nextEnabled } }),
    nextEnabled ? "Puente automático playerctl activado" : "Puente automático detenido"
  );
  if (res && res.media_bridge) renderMediaBridgeStatus(res.media_bridge);
}

function renderPomodoroStatus(pomo) {
  if (!pomo) return;
  appState.pomodoro = pomo;
  const state = (pomo.state || "idle").toUpperCase();
  const badge = $("pomodoroPhaseBadge");
  badge.textContent = state;
  badge.className = `badge ${state === "WORK" ? "badge-orange" : state === "BREAK" ? "badge-ok" : "badge-cyan"}`;

  $("pomodoroClock").textContent = formatClockSeconds(pomo.remaining_seconds);
  $("pomodoroCycleText").textContent = `${pomo.current_cycle || 0} / ${pomo.cycles || 0}`;
}

function updateCurlExample() {
  const origin = window.location.origin;
  $("curlExampleCode").textContent =
    `curl -s -X POST "${origin}/api/watch/notify" \\\n` +
    `  -H "Content-Type: application/json" \\\n` +
    `  -d '{"title":"Build Linux","body":"Despliegue completado","icon":4}'`;
}

/* ---------- Watchface Studio & 24h Simulator ---------- */
function getWatchfaceFormSpec() {
  const spec = {
    name: $("wfName").value.trim() || "T-Rex Horizon Pro",
    label: $("wfLabel").value.trim(),
    template: $("wfTemplate").value || "day_night_horizon",
    version: Number($("wfVersion").value) || 4,
    bg_color: $("wfBgColor").value,
    accent_color: $("wfAccentColor").value,
    secondary_accent: $("wfSecondaryColor").value,
    text_color: $("wfTextColor").value,
    enable_animation: $("wfEnableAnimation").checked,
    enable_day_night: $("wfEnableDayNight").checked,
    enable_hands: $("wfEnableHands").checked,
    show_steps: $("wfShowSteps").checked,
  };
  if (appState.wfBgImageB64) {
    spec.bg_image_b64 = appState.wfBgImageB64;
  }
  return spec;
}

function getSkyPhaseInfo(hour) {
  const h = ((Number(hour) || 0) % 24 + 24) % 24;
  if (h >= 7 && h <= 9) return { label: "Amanecer", cls: "badge-orange" };
  if (h >= 10 && h <= 16) return { label: "Día", cls: "badge-cyan" };
  if (h >= 17 && h <= 19) return { label: "Atardecer", cls: "badge-orange" };
  return { label: "Noche", cls: "badge-purple" };
}

function syncSimFromInputs() {
  appState.sim.hour = Number($("simHour").value) || 0;
  appState.sim.minute = Number($("simMinute").value) || 0;
  appState.sim.battery = Number($("simBattery").value) || 0;
  appState.sim.steps = Number($("simSteps").value) || 0;
  appState.sim.heart_rate = Number($("simHeartRate").value) || 72;
  appState.sim.temp_c = Number($("simTempC").value) || 0;
  updateSimulatorReadouts();
}

function updateSimulatorReadouts() {
  const s = appState.sim;
  $("simHourVal").textContent = `${String(s.hour).padStart(2, "0")}h`;
  $("simMinuteVal").textContent = `${String(s.minute).padStart(2, "0")}m`;
  $("simBatteryVal").textContent = `${s.battery}%`;
  $("simStepsVal").textContent = Number(s.steps).toLocaleString("es-ES");
  $("simHeartRateVal").textContent = `${s.heart_rate} bpm`;
  $("simTempCVal").textContent = `${s.temp_c}°C`;

  const phase = getSkyPhaseInfo(s.hour);
  const phaseBadge = $("simPhaseBadge");
  phaseBadge.textContent = phase.label;
  phaseBadge.className = `badge ${phase.cls}`;

  const hh = String(s.hour).padStart(2, "0");
  const mm = String(s.minute).padStart(2, "0");
  const ss = String(s.second).padStart(2, "0");
  const ff = String(s.anim_frame).padStart(2, "0");
  $("simStatusText").textContent = `${hh}:${mm}:${ss} · F${ff}`;
}

function blendHex(hexA, hexB, t) {
  const parse = (h) => {
    const c = h.replace("#", "");
    return [parseInt(c.slice(0, 2), 16), parseInt(c.slice(2, 4), 16), parseInt(c.slice(4, 6), 16)];
  };
  const [r1, g1, b1] = parse(hexA);
  const [r2, g2, b2] = parse(hexB);
  const r = Math.round(r1 + (r2 - r1) * t);
  const g = Math.round(g1 + (g2 - g1) * t);
  const b = Math.round(b1 + (b2 - b1) * t);
  return `rgb(${r}, ${g}, ${b})`;
}

function drawFallbackWatchfaceCanvas() {
  const canvas = $("watchfaceCanvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const cx = w / 2;
  const cy = h / 2;
  const spec = getWatchfaceFormSpec();

  ctx.clearRect(0, 0, w, h);
  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, w * 0.495, 0, Math.PI * 2);
  ctx.clip();

  const grad = ctx.createRadialGradient(cx, cy, 10, cx, cy, w * 0.49);
  grad.addColorStop(0, blendHex(spec.bg_color, spec.accent_color, 0.18));
  grad.addColorStop(1, spec.bg_color);
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = spec.accent_color;
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.arc(cx, cy, w * 0.475, 0, Math.PI * 2);
  ctx.stroke();

  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = "bold 70px monospace";
  ctx.fillStyle = spec.text_color;
  const hh = String(appState.sim.hour).padStart(2, "0");
  const mm = String(appState.sim.minute).padStart(2, "0");
  ctx.fillText(`${hh}:${mm}`, cx, h * 0.48);
  ctx.restore();
}

function drawPngOnCanvas(b64Png) {
  const img = new Image();
  img.onload = () => {
    const canvas = $("watchfaceCanvas");
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  };
  img.src = `data:image/png;base64,${b64Png}`;
}

async function renderLivePreviewFromServer() {
  const seq = ++appState.previewSeq;
  if (appState.previewAbort) appState.previewAbort.abort();
  const controller = new AbortController();
  appState.previewAbort = controller;
  appState.previewInFlight = true;

  const s = appState.sim;
  const payload = {
    ...getWatchfaceFormSpec(),
    hour: s.hour,
    minute: s.minute,
    second: s.second,
    anim_frame: s.anim_frame,
    battery: s.battery,
    steps: s.steps,
    heart_rate: s.heart_rate,
    calories: Math.round(s.steps * 0.045),
    distance_km: Number((s.steps * 0.00075).toFixed(1)),
    temp_c: s.temp_c,
  };

  try {
    const res = await apiJson("/api/watchfaces/preview", {
      method: "POST",
      body: payload,
      signal: controller.signal,
    });
    if (seq === appState.previewSeq && res && res.preview_png_b64) {
      drawPngOnCanvas(res.preview_png_b64);
    }
  } catch (err) {
    if (err.name !== "AbortError") {
      drawFallbackWatchfaceCanvas();
    }
  } finally {
    if (seq === appState.previewSeq) {
      appState.previewInFlight = false;
    }
  }
}

function schedulePreview(immediate = false) {
  clearTimeout(appState.previewDebounceTimer);
  if (immediate) {
    renderLivePreviewFromServer();
    return;
  }
  appState.previewDebounceTimer = setTimeout(renderLivePreviewFromServer, 120);
}

function stopMotionPlayback() {
  appState.motionPlaying = false;
  clearInterval(appState.motionTimer);
  appState.motionTimer = null;
  const btn = $("btnToggleMotion");
  if (btn) {
    btn.textContent = "▶ Simular Movimiento";
    btn.className = "btn btn-primary btn-sm";
  }
}

function toggleMotionPlayback() {
  if (appState.motionPlaying) {
    stopMotionPlayback();
    return;
  }
  if (appState.sweepRunning) stopDayNightSweep();
  appState.motionPlaying = true;
  const btn = $("btnToggleMotion");
  btn.textContent = "⏸ Pausar Movimiento";
  btn.className = "btn btn-danger btn-sm";

  appState.motionTimer = setInterval(() => {
    if (appState.previewInFlight) return;
    appState.sim.anim_frame = (appState.sim.anim_frame + 1) % 12;
    appState.sim.second = (appState.sim.second + 1) % 60;
    if (appState.sim.second === 0) {
      appState.sim.minute = (appState.sim.minute + 1) % 60;
      $("simMinute").value = String(appState.sim.minute);
    }
    updateSimulatorReadouts();
    renderLivePreviewFromServer();
  }, 380);
}

function stopDayNightSweep() {
  appState.sweepRunning = false;
  clearInterval(appState.sweepTimer);
  appState.sweepTimer = null;
  const btn = $("btnSweepDayNight");
  if (btn) {
    btn.textContent = "☀ Ciclo 24h Rápido";
    btn.className = "btn btn-cyan btn-sm";
  }
}

function toggleDayNightSweep() {
  if (appState.sweepRunning) {
    stopDayNightSweep();
    return;
  }
  if (appState.motionPlaying) stopMotionPlayback();
  appState.sweepRunning = true;
  const btn = $("btnSweepDayNight");
  btn.textContent = "⏹ Detener Ciclo 24h";
  btn.className = "btn btn-danger btn-sm";

  let currentHour = 0;
  const stepHour = () => {
    if (!appState.sweepRunning) return;
    if (appState.previewInFlight) return;
    appState.sim.hour = currentHour;
    appState.sim.anim_frame = (appState.sim.anim_frame + 1) % 12;
    $("simHour").value = String(currentHour);
    updateSimulatorReadouts();
    renderLivePreviewFromServer();
    if (currentHour >= 23) {
      stopDayNightSweep();
      showToast("Ciclo 24h completado", "ok");
      return;
    }
    currentHour += 1;
  };
  stepHour();
  appState.sweepTimer = setInterval(stepHour, 420);
}

function applyTemplateMetadata(tplId, syncControls = true) {
  const tpl = appState.templates.find((item) => item.id === tplId);
  if (!tpl) {
    $("wfTemplateDesc").textContent = "";
    return;
  }
  $("wfTemplateDesc").textContent = tpl.description || "";
  if (!syncControls) return;
  if (tpl.default_bg) $("wfBgColor").value = tpl.default_bg;
  if (tpl.default_accent) $("wfAccentColor").value = tpl.default_accent;
  if (tpl.default_secondary) $("wfSecondaryColor").value = tpl.default_secondary;
  $("wfEnableAnimation").checked = Boolean(tpl.has_animation);
  $("wfEnableDayNight").checked = Boolean(tpl.has_day_night);
  $("wfEnableHands").checked = Boolean(tpl.has_hands);
}

async function loadWatchfaceTemplates() {
  try {
    const data = await apiJson("/api/watchfaces/templates");
    const templates = data.templates || [];
    if (templates.length === 0) return;
    appState.templates = templates;
    const select = $("wfTemplate");
    select.innerHTML = "";
    templates.forEach((tpl) => {
      const opt = document.createElement("option");
      opt.value = tpl.id;
      const label = TEMPLATE_DISPLAY_NAMES[tpl.id] || tpl.name || tpl.id;
      opt.textContent = tpl.recommended ? `${label} ★` : label;
      opt.selected = tpl.id === "day_night_horizon";
      select.appendChild(opt);
    });
    if (!templates.some((t) => t.id === "day_night_horizon")) {
      select.value = templates[0].id;
    }
    applyTemplateMetadata(select.value, true);
  } catch (err) {
    showToast(`No se pudieron cargar plantillas: ${err.message}`, "err");
  }
}

function updateBuiltUploadButtonState() {
  const btn = $("btnUploadBuiltWatchface");
  if (!btn) return;
  const connected = Boolean(appState.ble && appState.ble.connected);
  btn.disabled = !connected || !appState.lastBuiltFilename || Boolean(appState.uploadActive);
}

function renderUploadProgress(upload) {
  const wrap = $("wfUploadProgressWrap");
  const bar = $("wfUploadProgressBar");
  const text = $("wfUploadProgressText");
  if (!wrap || !bar || !text) return;

  appState.uploadActive = Boolean(upload && upload.active);
  updateBuiltUploadButtonState();

  if (!upload || (upload.stage === "idle" && !upload.active && !upload.error)) {
    wrap.classList.add("hidden");
    return;
  }

  wrap.classList.remove("hidden");
  const pct = Math.min(100, Math.max(0, Number(upload.percent) || 0));
  const isErr = upload.stage === "error" || Boolean(upload.error);
  bar.style.width = `${pct.toFixed(1)}%`;
  bar.className = `budget-fill ${isErr ? "err" : "ok"}`;

  const stageLabels = {
    apply: "Preparando esfera (0xE3)...",
    start: "Esperando READY (0x02)...",
    transfer: `Transfiriendo ${upload.section || 0}/${upload.total_sections || 0} · ${pct.toFixed(1)}% (${((Number(upload.bytes_sent) || 0) / 1024).toFixed(1)}/${((Number(upload.total_bytes) || 0) / 1024).toFixed(1)} KB)`,
    finish: "Confirmando en reloj (COMMIT)...",
    refresh: "Actualizando lista de esferas...",
    done: `Subida completada (${pct.toFixed(1)}%)`,
    error: `Error: ${upload.error || "fallo en subida BLE"}`,
  };
  text.textContent = stageLabels[upload.stage] || `${upload.stage || "ble"} · ${pct.toFixed(1)}%`;
}

async function uploadSavedWatchface(filename, btn = null, askConfirm = true) {
  if (!filename) return null;
  if (askConfirm && !window.confirm(`¿Subir la esfera "${filename}" al DM58 por BLE?`)) {
    return null;
  }
  const res = await runAction(
    btn,
    () => apiJson("/api/watchfaces/upload", { method: "POST", body: { filename } }),
    `Esfera ${filename} subida al DM58`
  );
  updateBuiltUploadButtonState();
  if (res) refreshInstalledWatchfaces();
  return res;
}

async function switchInstalledWatchface(wf, btn = null) {
  if (!wf || wf.id_dec == null) return null;
  const res = await runAction(
    btn,
    () =>
      apiJson("/api/watchfaces/switch", {
        method: "POST",
        body: { dial_id: Number(wf.id_dec), version: wf.version || "1.0.0" },
      }),
    `Esfera ${wf.id_hex || wf.id_dec} activada`
  );
  if (res) refreshInstalledWatchfaces();
  return res;
}

async function deleteInstalledWatchface(wf, btn = null) {
  if (!wf || wf.id_dec == null) return null;
  const res = await runAction(
    btn,
    () =>
      apiJson("/api/watchfaces/delete", {
        method: "POST",
        body: { dial_id: Number(wf.id_dec), version: wf.version || "1.0.0" },
      }),
    `Esfera ${wf.id_hex || wf.id_dec} eliminada`
  );
  if (res) refreshInstalledWatchfaces();
  return res;
}

function renderBuildOutput(res) {
  appState.lastBuiltFilename = res.filename || null;
  $("wfBuildOutput").classList.remove("hidden");
  $("wfBuildFilename").textContent = res.filename;
  $("wfBuildDownload").href = res.download_url;
  $("wfBuildDownload").download = res.filename;
  updateBuiltUploadButtonState();

  const info = res.info || {};
  const sizeBytes = Number(res.size || info.file_size || 0);
  const maxBytes = Number(info.dm58_max_bytes || DM58_MAX_BYTES);
  const withinLimit = info.within_dm58_limit != null ? Boolean(info.within_dm58_limit) : sizeBytes <= maxBytes;
  const pct = Math.min(100, Math.max(0, (sizeBytes / maxBytes) * 100));

  $("wfBudgetValue").textContent =
    `${(sizeBytes / 1024).toFixed(1)} KB / ${(maxBytes / 1024).toFixed(0)} KB ` +
    `(${sizeBytes.toLocaleString("es-ES")} / ${maxBytes.toLocaleString("es-ES")} B)`;
  const bar = $("wfBudgetBar");
  bar.style.width = `${pct.toFixed(1)}%`;
  bar.className = `budget-fill ${withinLimit ? "ok" : "err"}`;

  const blocks = info.block_count ?? "?";
  const dedup = info.deduplicated_blocks ?? 0;
  const methods = Array.isArray(info.compression_methods) && info.compression_methods.length > 0
    ? info.compression_methods.join(" + ")
    : "—";

  const dialIdLabel = info.dial_id_hex ? `0x${info.dial_id_hex}` : (info.dial_id_dec ?? "?");
  $("wfBuildMeta").textContent = `ID: ${dialIdLabel} · Bloques: ${blocks} · Deduplicados: ${dedup} · v${info.version ?? "?"}`;
  $("wfBuildCrc").textContent = `CRC32: ${info.crc32_hex ?? "?"} (${info.crc_valid ? "Válido" : "Error"})`;
  $("wfBuildDetails").textContent = `Compresión: ${methods}`;

  const badgesEl = $("wfBuildBadges");
  badgesEl.innerHTML = "";
  const badges = [
    { text: withinLimit ? "Dentro límite DM58" : "Excede 664 KB", cls: withinLimit ? "badge-ok" : "badge-err" },
    { text: info.has_animation ? "Animación" : "Estática", cls: info.has_animation ? "badge-cyan" : "" },
    { text: info.has_hands ? "Manecillas" : "Sin manecillas", cls: info.has_hands ? "badge-orange" : "" },
    { text: info.has_day_night ? "Día↔Noche" : "Sin Día/Noche", cls: info.has_day_night ? "badge-purple" : "" },
  ];
  badges.forEach((b) => {
    const span = document.createElement("span");
    span.className = `badge ${b.cls}`.trim();
    span.textContent = b.text;
    badgesEl.appendChild(span);
  });

  if (res.preview_png_b64) {
    $("wfCompiledPreview").src = `data:image/png;base64,${res.preview_png_b64}`;
  }
}

function renderInstalledWatchfaces(info) {
  const tbody = $("installedWatchfacesBody");
  if (!info) {
    $("installedScreenMeta").textContent = "—";
    $("installedMaxSizeMeta").textContent = "—";
    $("installedModelMeta").textContent = "—";
    $("installedCountMeta").textContent = "0";
    tbody.innerHTML =
      '<tr><td colspan="7" class="metric-sub">Conecta el reloj DM58 para consultar las esferas instaladas (CMD 0xe3).</td></tr>';
    return;
  }

  const w = info.width ?? "—";
  const h = info.height ?? "—";
  $("installedScreenMeta").textContent = `${w}×${h}${info.shape ? ` (${info.shape})` : ""}`;
  $("installedMaxSizeMeta").textContent =
    info.max_size_bytes != null
      ? `${(Number(info.max_size_bytes) / 1024).toFixed(0)} KB`
      : "—";
  $("installedModelMeta").textContent = info.dial_model_code || info.engine_version || "—";

  const items = Array.isArray(info.installed) ? info.installed : [];
  $("installedCountMeta").textContent = String(info.installed_count ?? items.length);

  tbody.innerHTML = "";
  if (items.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" class="metric-sub">No hay esferas instaladas reportadas.</td></tr>';
    return;
  }

  items.forEach((wf, idx) => {
    const tr = document.createElement("tr");
    if (wf.active) tr.classList.add("row-active");
    else if (wf.is_aod) tr.classList.add("row-aod");

    const idHex = (wf.id_hex || "").toLowerCase();
    const knownName = idHex && appState.watchfaceNamesById ? appState.watchfaceNamesById[idHex] : null;
    const idHexLabel = wf.id_hex
      ? `${wf.id_hex} (${knownName || "Slot anterior / Externa"})`
      : "—";
    const cells = [
      String(idx + 1),
      idHexLabel,
      wf.id_dec != null ? String(wf.id_dec) : "—",
      wf.version || "—",
      wf.flags_hex || "0x00",
    ];
    cells.forEach((text) => {
      const td = document.createElement("td");
      td.className = "mono";
      td.textContent = text;
      tr.appendChild(td);
    });

    const tdState = document.createElement("td");
    tdState.className = "btn-group";
    if (wf.active) {
      const badge = document.createElement("span");
      badge.className = "badge badge-ok";
      badge.textContent = "ACTIVA";
      tdState.appendChild(badge);
    }
    if (wf.is_aod) {
      const badge = document.createElement("span");
      badge.className = "badge badge-purple";
      badge.textContent = "AOD";
      tdState.appendChild(badge);
    }
    if (!wf.active && !wf.is_aod) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "Instalada";
      tdState.appendChild(badge);
    }

    const tdAction = document.createElement("td");
    tdAction.className = "btn-group";
    if (!wf.is_aod && wf.id_dec != null) {
      const btnActivate = document.createElement("button");
      btnActivate.type = "button";
      btnActivate.className = "btn btn-sm btn-cyan";
      btnActivate.textContent = "Activar";
      btnActivate.disabled = Boolean(wf.active);
      btnActivate.addEventListener("click", () => switchInstalledWatchface(wf, btnActivate));
      tdAction.appendChild(btnActivate);

      const btnDelete = document.createElement("button");
      btnDelete.type = "button";
      btnDelete.className = "btn btn-sm btn-err";
      btnDelete.textContent = "Eliminar";
      btnDelete.disabled = Boolean(wf.active);
      btnDelete.title = wf.active ? "Activa otra esfera primero" : "Eliminar esfera del reloj";
      btnDelete.addEventListener("click", () => deleteInstalledWatchface(wf, btnDelete));
      tdAction.appendChild(btnDelete);
    } else {
      tdAction.className = "mono";
      tdAction.textContent = "—";
    }

    tr.append(tdState, tdAction);
    tbody.appendChild(tr);
  });
}

async function refreshInstalledWatchfaces(btn = null) {
  const res = btn
    ? await runAction(btn, () => apiJson("/api/watchfaces/installed"), "Esferas instaladas actualizadas")
    : await apiJson("/api/watchfaces/installed").catch(() => null);
  if (res) renderInstalledWatchfaces(res.watchfaces_info);
}

function renderInspectResult(info) {
  if (!info) return;
  const sizeBadge = info.size_valid ? "OK" : "INVÁLIDO";
  const crcBadge = info.crc_valid ? "OK" : "INVÁLIDO";
  const dialIdLabel = info.dial_id_hex
    ? `0x${info.dial_id_hex} (${info.dial_id_dec ?? "?"})`
    : info.opaque_id;
  $("inspectSummary").textContent =
    `ID: ${dialIdLabel} · v${info.version} · ${info.width}×${info.height} · ` +
    `Tamaño: ${info.file_size} B (payload ${info.actual_payload_size}/${info.payload_size}, ${sizeBadge}) · ` +
    `CRC32: ${info.crc32_hex} (${crcBadge}) · Bloques: ${info.block_count} · Terminador: ${info.terminator_present ? "Sí" : "No"}`;

  const tbody = $("inspectBlocksBody");
  tbody.innerHTML = "";
  (info.blocks || []).forEach((blk) => {
    const tr = document.createElement("tr");
    const frame = blk.first_frame || {};
    const magic = frame.magic_valid ? "OK" : "ERR";
    const cells = [
      `${blk.type_id} (${blk.name})`,
      `${blk.x}, ${blk.y}`,
      `${blk.width}×${blk.height}`,
      String(blk.images_count),
      `m=${frame.method ?? "—"} · ${frame.compressed_size ?? "—"} B · ${magic}`,
    ];
    cells.forEach((text) => {
      const td = document.createElement("td");
      td.className = "mono";
      td.textContent = text;
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
}

function showSavedPreview(filename, metaText = "") {
  const wrap = $("importReport");
  wrap.classList.remove("hidden");
  $("importReportTitle").textContent = metaText ? `${filename} · ${metaText}` : filename;
  $("importReportPreview").src = `/api/watchfaces/preview-bin/${encodeURIComponent(filename)}?t=${Date.now()}`;
  $("importReportText").textContent = "Vista previa extraída directamente del archivo .bin guardado (sin reconvertir).";
  wrap.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function showImportReport(res) {
  const wrap = $("importReport");
  wrap.classList.remove("hidden");
  $("importReportTitle").textContent =
    `${res.filename} · ${(res.size / 1024).toFixed(0)} KB · ID 0x${res.dial_id_hex}`;
  if (res.preview_png_b64) $("importReportPreview").src = `data:image/png;base64,${res.preview_png_b64}`;
  const lines = [`Pantalla origen: ${res.source_screen}px (escala ${res.scale})`, ""];
  lines.push(`Convertido (${res.mapped.length}):`, ...res.mapped.map((m) => `  ✓ ${m}`));
  if (res.skipped.length) {
    lines.push("", `Omitido (${res.skipped.length}):`, ...res.skipped.map((m) => `  ✗ ${m.type}: ${m.reason}`));
  }
  if (res.warnings.length) lines.push("", "Avisos:", ...res.warnings.map((w) => `  ⚠ ${w}`));
  $("importReportText").textContent = lines.join("\n");
}

async function convertImport(name, btn) {
  const res = await runAction(
    btn,
    () => apiJson("/api/imports/convert", { method: "POST", body: { name } }),
    `Esfera ${name} convertida`
  );
  if (res) {
    showImportReport(res);
    refreshWatchfacesList();
    refreshImports();
  }
  return res;
}

async function refreshImports() {
  const tbody = $("importsBody");
  if (!tbody) return;
  try {
    const data = await apiJson("/api/imports");
    tbody.innerHTML = "";
    const items = data.items || [];
    if (items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="3" class="metric-sub">No hay paquetes en ${data.directory}</td></tr>`;
      return;
    }
    items.forEach((item) => {
      const tr = document.createElement("tr");
      const tdName = document.createElement("td");
      tdName.className = "mono";
      tdName.textContent = `${item.name} (${(item.size / 1024).toFixed(0)} KB)`;

      const tdState = document.createElement("td");
      const badge = document.createElement("span");
      if (!item.supported) {
        badge.className = "badge badge-err";
        badge.textContent = `No soportada: ${item.reason || ""}`;
      } else if (item.converted && item.outdated) {
        badge.className = "badge badge-orange";
        badge.textContent = `Desactualizada · ${(item.bin_size / 1024).toFixed(0)} KB · 0x${item.dial_id_hex || "?"}`;
      } else if (item.converted) {
        badge.className = "badge badge-ok";
        badge.textContent = `Convertida · ${(item.bin_size / 1024).toFixed(0)} KB · 0x${item.dial_id_hex || "?"}`;
      } else {
        badge.className = "badge";
        badge.textContent = "Pendiente";
      }
      tdState.appendChild(badge);

      const tdAct = document.createElement("td");
      tdAct.className = "btn-group";
      if (item.supported) {
        if (item.converted && item.filename) {
          const btnView = document.createElement("button");
          btnView.type = "button";
          btnView.className = "btn btn-sm";
          btnView.textContent = "Ver";
          btnView.addEventListener("click", () =>
            showSavedPreview(
              item.filename,
              `${(item.bin_size / 1024).toFixed(0)} KB · ID 0x${item.dial_id_hex || "?"}`
            )
          );
          tdAct.appendChild(btnView);
        }
        const btnConv = document.createElement("button");
        btnConv.type = "button";
        btnConv.className = "btn btn-sm btn-cyan";
        btnConv.textContent = item.converted ? "Reconvertir" : "Convertir";
        btnConv.addEventListener("click", () => convertImport(item.name, btnConv));

        const btnUp = document.createElement("button");
        btnUp.type = "button";
        btnUp.className = "btn btn-sm btn-primary";
        btnUp.textContent = item.converted && !item.outdated ? "Subir al DM58" : "Convertir y subir";
        btnUp.addEventListener("click", async () => {
          let filename = item.filename;
          if (!item.converted || item.outdated) {
            const res = await convertImport(item.name, btnUp);
            if (!res) return;
            filename = res.filename;
          }
          uploadSavedWatchface(filename, btnUp, true);
        });
        tdAct.append(btnConv, btnUp);
      }
      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-sm btn-err";
      btnDel.textContent = "Eliminar";
      btnDel.addEventListener("click", async () => {
        if (!confirm(`¿Eliminar ${item.name} de download/ y su .bin convertido?`)) return;
        const res = await runAction(
          btnDel,
          () => apiJson(`/api/imports/${encodeURIComponent(item.name)}`, { method: "DELETE" }),
          `${item.name} eliminada`
        );
        if (res) {
          refreshImports();
          refreshWatchfacesList();
        }
      });
      tdAct.appendChild(btnDel);
      tr.append(tdName, tdState, tdAct);
      tbody.appendChild(tr);
    });
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function convertAllImports(btn) {
  const res = await runAction(
    btn,
    () => apiJson("/api/imports/convert-all", { method: "POST" }),
    "Conversión por lotes terminada"
  );
  if (res) {
    const bad = (res.results || []).filter((r) => !r.ok);
    if (bad.length) showToast(`${bad.length} con error: ${bad.map((b) => `${b.name} (${b.error})`).join("; ")}`, "err");
    refreshImports();
    refreshWatchfacesList();
  }
}

async function refreshWatchfacesList() {
  try {
    const data = await apiJson("/api/watchfaces");
    const tbody = $("watchfacesListBody");
    tbody.innerHTML = "";
    const items = data.watchfaces || [];
    appState.watchfaceNamesById = {};
    if (data.history && typeof data.history === "object") {
      Object.entries(data.history).forEach(([idHex, name]) => {
        if (idHex && name) appState.watchfaceNamesById[String(idHex).toLowerCase()] = String(name);
      });
    }
    items.forEach((item) => {
      if (item.dial_id_hex) {
        appState.watchfaceNamesById[String(item.dial_id_hex).toLowerCase()] = item.filename;
      }
    });
    if (appState.ble && appState.ble.watchfaces_info) {
      renderInstalledWatchfaces(appState.ble.watchfaces_info);
    }
    if (items.length === 0) {
      tbody.innerHTML = '<tr><td colspan="3" class="metric-sub">No hay esferas generadas todavía.</td></tr>';
      return;
    }

    items.forEach((item) => {
      const tr = document.createElement("tr");
      const tdName = document.createElement("td");
      tdName.className = "mono";
      tdName.textContent = item.dial_id_hex
        ? `${item.filename} (0x${item.dial_id_hex})`
        : item.filename;

      const tdSize = document.createElement("td");
      tdSize.className = "mono";
      tdSize.textContent = `${(item.size / 1024).toFixed(1)} KB`;

      const tdAct = document.createElement("td");
      tdAct.className = "btn-group";

      const btnView = document.createElement("button");
      btnView.type = "button";
      btnView.className = "btn btn-sm";
      btnView.textContent = "Ver";
      btnView.addEventListener("click", () =>
        showSavedPreview(
          item.filename,
          `${(item.size / 1024).toFixed(1)} KB${item.dial_id_hex ? ` · ID 0x${item.dial_id_hex}` : ""}`
        )
      );

      const btnInsp = document.createElement("button");
      btnInsp.type = "button";
      btnInsp.className = "btn btn-sm";
      btnInsp.textContent = "Inspeccionar";
      btnInsp.addEventListener("click", async () => {
        const res = await runAction(
          btnInsp,
          () => apiJson("/api/watchfaces/inspect", { method: "POST", body: { filename: item.filename } }),
          `Inspeccionado ${item.filename}`
        );
        if (res && res.info) renderInspectResult(res.info);
      });

      const dl = document.createElement("a");
      dl.className = "btn btn-sm btn-cyan";
      dl.href = `/api/watchfaces/download/${encodeURIComponent(item.filename)}`;
      dl.download = item.filename;
      dl.textContent = "Descargar";

      const btnUpload = document.createElement("button");
      btnUpload.type = "button";
      btnUpload.className = "btn btn-sm btn-primary";
      btnUpload.textContent = "Subir al DM58";
      btnUpload.addEventListener("click", () => uploadSavedWatchface(item.filename, btnUpload, true));

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-sm btn-err";
      btnDel.textContent = "Eliminar";
      btnDel.addEventListener("click", async () => {
        if (!confirm(`¿Eliminar ${item.filename} de data/watchfaces?`)) return;
        const res = await runAction(
          btnDel,
          () => apiJson(`/api/watchfaces/${encodeURIComponent(item.filename)}`, { method: "DELETE" }),
          `Eliminada ${item.filename}`
        );
        if (res) {
          refreshWatchfacesList();
          refreshImports();
        }
      });

      tdAct.append(btnView, btnInsp, dl, btnUpload, btnDel);
      tr.append(tdName, tdSize, tdAct);
      tbody.appendChild(tr);
    });
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ---------- BLE Lab: GATT Services & Live Logs ---------- */
async function refreshGattServices(btn = null) {
  const data = await runAction(btn, () => apiJson("/api/ble/services"));
  if (!data) return;

  const container = $("servicesList");
  const services = data.services || [];
  container.innerHTML = "";

  if (services.length === 0) {
    container.innerHTML = '<p class="metric-sub">No hay servicios cacheados. Conecta el reloj primero.</p>';
    return;
  }

  services.forEach((svc) => {
    const details = document.createElement("details");
    details.className = "service-item";
    details.open = true;

    const summary = document.createElement("summary");
    summary.textContent = `${svc.uuid}${svc.description ? ` · ${svc.description}` : ""}`;
    details.appendChild(summary);

    (svc.characteristics || []).forEach((ch) => {
      const row = document.createElement("div");
      row.className = "char-item";

      const info = document.createElement("div");
      const uuidEl = document.createElement("div");
      uuidEl.className = "mono";
      uuidEl.style.fontSize = "12px";
      uuidEl.textContent = ch.uuid;
      const propsEl = document.createElement("div");
      propsEl.className = "metric-sub";
      propsEl.textContent = (ch.properties || []).join(", ") || "—";
      info.append(uuidEl, propsEl);

      const actions = document.createElement("div");
      actions.className = "btn-group";

      const subBtn = document.createElement("button");
      subBtn.type = "button";
      subBtn.className = "btn btn-sm btn-cyan";
      subBtn.textContent = "Subscribe";
      subBtn.addEventListener("click", () =>
        runAction(
          subBtn,
          () => apiJson("/api/ble/subscribe", { method: "POST", body: { char_uuid: ch.uuid } }),
          `Suscrito a ${ch.uuid}`
        )
      );

      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "btn btn-sm";
      useBtn.textContent = "Usar en Write";
      useBtn.addEventListener("click", () => {
        $("rawCharUuid").value = ch.uuid;
        showToast(`UUID copiado a Write: ${ch.uuid}`, "info");
      });

      actions.append(subBtn, useBtn);
      row.append(info, actions);
      details.appendChild(row);
    });

    container.appendChild(details);
  });
}

function formatLogBody(entry) {
  const { ts, kind, ...rest } = entry;
  if (kind === "tx" || kind === "rx") {
    return `[${rest.char_uuid || ""}] (${rest.len ?? "?"}B) ${rest.hex || ""}`;
  }
  if (kind === "decoded") {
    return `${rest.event_kind || "decoded"} cmd=0x${Number(rest.cmd || 0).toString(16)} ${JSON.stringify(rest.data || {})}`;
  }
  if (kind === "macro") {
    return `${rest.event || "?"} -> ${rest.action || "?"} (${rest.ok ? "OK" : "ERR"}: ${rest.detail || ""})`;
  }
  return JSON.stringify(rest);
}

function appendLogEntry(entry) {
  if (!entry) return;
  const consoleEl = $("logConsole");
  const row = document.createElement("div");
  row.className = "log-entry";

  const tsEl = document.createElement("span");
  tsEl.className = "log-ts";
  tsEl.textContent = formatTimeIso(entry.ts);

  const kindEl = document.createElement("span");
  const kind = entry.kind || "status";
  kindEl.className = `log-kind ${kind}`;
  kindEl.textContent = kind;

  const bodyEl = document.createElement("span");
  bodyEl.textContent = formatLogBody(entry);

  row.append(tsEl, kindEl, bodyEl);
  consoleEl.appendChild(row);

  while (consoleEl.childElementCount > 400) {
    consoleEl.firstElementChild.remove();
  }
  if (appState.autoScrollLogs) {
    consoleEl.scrollTop = consoleEl.scrollHeight;
  }
}

/* ---------- WebSocket ---------- */
function setWsIndicator(status, text) {
  $("wsStatusDot").className = `dot ${status}`;
  $("wsStatusText").textContent = text;
}

function connectWebSocket() {
  if (appState.ws && appState.ws.readyState <= 1) return;
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/ws`);
  appState.ws = ws;
  setWsIndicator("warn", "WS: Conectando");

  ws.onopen = () => {
    setWsIndicator("ok", "WS: Activo");
  };

  ws.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }

    if (msg.type === "init") {
      renderWatchState(msg.state);
      renderPomodoroStatus(msg.pomodoro);
      if (msg.upload_state) renderUploadProgress(msg.upload_state);
      $("logConsole").innerHTML = "";
      (msg.logs || []).forEach(appendLogEntry);
    } else if (msg.type === "state") {
      renderWatchState(msg.state);
    } else if (msg.type === "log") {
      appendLogEntry(msg.entry);
    } else if (msg.type === "event") {
      renderWatchState(msg.state);
      renderLastEvent(msg.event);
    } else if (msg.type === "watchface_upload") {
      renderUploadProgress(msg);
    } else if (msg.type === "pomodoro") {
      renderPomodoroStatus(msg.pomodoro);
    } else if (msg.type === "pomodoro_notify") {
      showToast(`Pomodoro: ${msg.body || msg.title}`, "ok");
    }
  };

  ws.onclose = () => {
    setWsIndicator("err", "WS: Reconectando");
    clearTimeout(appState.wsReconnectTimer);
    appState.wsReconnectTimer = setTimeout(connectWebSocket, 2500);
  };

  ws.onerror = () => {
    ws.close();
  };
}

/* ---------- Event Wiring ---------- */
function wireEvents() {
  // Header & Panel BLE controls
  $("btnScanBle").addEventListener("click", (e) => performBleScan(e.currentTarget));
  $("btnPanelScan").addEventListener("click", (e) => performBleScan(e.currentTarget));
  $("btnConnectBle").addEventListener("click", (e) => connectBleAddress(null, e.currentTarget));
  $("btnDisconnectBle").addEventListener("click", async (e) => {
    const res = await runAction(
      e.currentTarget,
      () => apiJson("/api/ble/disconnect", { method: "POST" }),
      "Reloj desconectado"
    );
    if (res && res.state) renderWatchState(res.state);
  });

  // Quick actions
  $("btnSyncTime").addEventListener("click", (e) =>
    runAction(e.currentTarget, () => apiJson("/api/watch/sync-time", { method: "POST" }), "Hora sincronizada")
  );
  $("btnRefreshInfo").addEventListener("click", (e) =>
    runAction(e.currentTarget, () => apiJson("/api/watch/refresh", { method: "POST" }), "Actualización solicitada")
  );
  $("btnFindStart").addEventListener("click", (e) =>
    runAction(e.currentTarget, () => apiJson("/api/watch/find", { method: "POST", body: { start: true } }), "Vibrando reloj")
  );
  $("btnFindStop").addEventListener("click", (e) =>
    runAction(e.currentTarget, () => apiJson("/api/watch/find", { method: "POST", body: { start: false } }), "Vibración detenida")
  );

  // Notification
  $("notifyForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    runAction(
      btn,
      () =>
        apiJson("/api/watch/notify", {
          method: "POST",
          body: {
            title: $("notifyTitle").value.trim(),
            body: $("notifyBody").value.trim(),
            icon: Number($("notifyIcon").value),
          },
        }),
      "Notificación enviada al reloj"
    );
  });

  // Weather toggle & submit
  $("weatherUseOpenMeteo").addEventListener("change", (e) => {
    const openMeteo = e.target.checked;
    $("weatherOpenMeteoFields").classList.toggle("hidden", !openMeteo);
    $("weatherManualFields").classList.toggle("hidden", openMeteo);
  });

  $("weatherForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    const useOpenMeteo = $("weatherUseOpenMeteo").checked;
    const payload = useOpenMeteo
      ? {
          use_open_meteo: true,
          city: $("weatherCity").value.trim() || "Madrid",
          lat: Number($("weatherLat").value),
          lon: Number($("weatherLon").value),
        }
      : {
          use_open_meteo: false,
          city: $("weatherCity").value.trim() || "Madrid",
          temp_c: Number($("weatherTemp").value),
          high_c: Number($("weatherHigh").value),
          low_c: Number($("weatherLow").value),
          humidity: Number($("weatherHumidity").value),
          uv_index: Number($("weatherUv").value),
          condition: $("weatherCondition").value,
        };
    const res = await runAction(btn, () => apiJson("/api/watch/weather", { method: "POST", body: payload }), null);
    if (!res) return;
    const w = res.weather || {};
    if (res.hourly_count != null || res.daily_count != null) {
      showToast(
        `Clima 7d + solar sincronizado (${w.city || payload.city}: ${w.temp_c ?? "?"}°C · ${res.hourly_count ?? 0}h / ${res.daily_count ?? 0}d)`,
        "ok"
      );
    } else {
      showToast(`Clima sincronizado (${w.city || payload.city}: ${w.temp_c ?? "?"}°C)`, "ok");
    }
  });

  // Alarms & Contacts
  $("btnSaveAlarms").addEventListener("click", (e) =>
    runAction(
      e.currentTarget,
      () => apiJson("/api/watch/alarms", { method: "POST", body: { alarms: collectAlarmsPayload() } }),
      "Alarmas guardadas en el reloj"
    )
  );

  $("btnAddContact").addEventListener("click", () => {
    if (appState.contacts.length >= 20) {
      showToast("Máximo 20 contactos permitidos", "err");
      return;
    }
    appState.contacts.push({ name: "", number: "" });
    renderContacts();
  });

  $("btnSaveContacts").addEventListener("click", (e) => {
    const valid = appState.contacts
      .map((c) => ({ name: c.name.trim(), number: c.number.trim() }))
      .filter((c) => c.name && c.number);
    runAction(
      e.currentTarget,
      () => apiJson("/api/watch/contacts", { method: "POST", body: { contacts: valid } }),
      `Sincronizados ${valid.length} contactos`
    );
  });

  // Macros & Profiles
  document.querySelectorAll(".profile-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyMacroProfile(btn.dataset.profile, btn));
  });

  $("btnSaveMacros").addEventListener("click", async (e) => {
    const mapping = {};
    document.querySelectorAll("#macrosTableBody select").forEach((sel) => {
      mapping[sel.dataset.event] = sel.value;
    });
    const res = await runAction(
      e.currentTarget,
      () => apiJson("/api/macros", { method: "PUT", body: { mapping } }),
      "Macros guardadas"
    );
    if (res && res.mapping) {
      appState.macros = res.mapping;
      renderMacrosTable();
    }
  });

  // MPRIS Media Bridge
  $("btnToggleMediaBridge").addEventListener("click", (e) => toggleMediaBridge(e.currentTarget));
  $("btnRefreshMediaBridge").addEventListener("click", (e) => refreshMediaBridge(e.currentTarget));

  // Pomodoro
  $("pomodoroForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    const res = await runAction(
      btn,
      () =>
        apiJson("/api/pomodoro/start", {
          method: "POST",
          body: {
            work_minutes: Number($("pomoWorkMin").value),
            break_minutes: Number($("pomoBreakMin").value),
            cycles: Number($("pomoCycles").value),
          },
        }),
      "Pomodoro iniciado"
    );
    if (res && res.pomodoro) renderPomodoroStatus(res.pomodoro);
  });

  $("btnStopPomodoro").addEventListener("click", async (e) => {
    const res = await runAction(
      e.currentTarget,
      () => apiJson("/api/pomodoro/stop", { method: "POST" }),
      "Pomodoro detenido"
    );
    if (res && res.pomodoro) renderPomodoroStatus(res.pomodoro);
  });

  // Media info & curl copy
  $("musicForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    runAction(
      btn,
      () =>
        apiJson("/api/watch/music", {
          method: "POST",
          body: {
            artist: $("musicArtist").value.trim(),
            track: $("musicTrack").value.trim(),
            playing: $("musicPlaying").checked,
            vol_current: Number($("musicVolCur").value),
            vol_max: Number($("musicVolMax").value),
          },
        }),
      "Metadatos multimedia enviados"
    );
  });

  $("btnCopyCurl").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("curlExampleCode").textContent);
      showToast("Comando curl copiado", "ok");
    } catch {
      showToast("No se pudo copiar al portapapeles", "err");
    }
  });

  // Watchface studio inputs & 24h Simulator
  $("wfTemplate").addEventListener("change", (e) => {
    applyTemplateMetadata(e.target.value, true);
    schedulePreview(true);
  });

  $("wfVersion").addEventListener("change", (e) => {
    $("wfVersionBadge").textContent = `DM58 v${e.target.value}`;
    schedulePreview(true);
  });

  [
    "wfName",
    "wfLabel",
    "wfBgColor",
    "wfAccentColor",
    "wfSecondaryColor",
    "wfTextColor",
    "wfEnableAnimation",
    "wfEnableDayNight",
    "wfEnableHands",
    "wfShowSteps",
  ].forEach((id) => {
    $(id).addEventListener("input", () => schedulePreview(false));
    $(id).addEventListener("change", () => schedulePreview(false));
  });

  ["simHour", "simMinute", "simBattery", "simSteps", "simHeartRate", "simTempC"].forEach((id) => {
    $(id).addEventListener("input", () => {
      syncSimFromInputs();
      schedulePreview(false);
    });
  });

  $("btnToggleMotion").addEventListener("click", toggleMotionPlayback);
  $("btnSweepDayNight").addEventListener("click", toggleDayNightSweep);
  $("btnRefreshInstalled").addEventListener("click", (e) => refreshInstalledWatchfaces(e.currentTarget));

  $("wfBgFile").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || "");
      const commaIdx = dataUrl.indexOf(",");
      appState.wfBgImageB64 = commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl;
      const img = new Image();
      img.onload = () => {
        appState.wfBgImageObj = img;
        schedulePreview(true);
      };
      img.src = dataUrl;
    };
    reader.readAsDataURL(file);
  });

  $("btnClearWfImage").addEventListener("click", () => {
    $("wfBgFile").value = "";
    appState.wfBgImageB64 = null;
    appState.wfBgImageObj = null;
    schedulePreview(true);
  });

  $("watchfaceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    const payload = getWatchfaceFormSpec();
    const res = await runAction(
      btn,
      () => apiJson("/api/watchfaces/build", { method: "POST", body: payload }),
      "Esfera .bin compilada correctamente"
    );
    if (!res) return;

    renderBuildOutput(res);
    if (res.info) renderInspectResult(res.info);
    refreshWatchfacesList();
  });

  $("btnUploadBuiltWatchface").addEventListener("click", (e) => {
    uploadSavedWatchface(appState.lastBuiltFilename, e.currentTarget, false);
  });

  $("btnRefreshWatchfaces").addEventListener("click", refreshWatchfacesList);
  $("btnImportsRefresh").addEventListener("click", refreshImports);
  $("btnImportsConvertAll").addEventListener("click", (e) => convertAllImports(e.currentTarget));

  $("inspectBinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = $("inspectBinFile").files && $("inspectBinFile").files[0];
    if (!file) {
      showToast("Selecciona un archivo .bin primero", "err");
      return;
    }
    const form = new FormData();
    form.append("file", file);
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    const res = await runAction(
      btn,
      () => apiJson("/api/watchfaces/inspect", { method: "POST", body: form }),
      `Inspeccionado ${file.name}`
    );
    if (res && res.info) renderInspectResult(res.info);
  });

  // BLE Lab
  $("btnRefreshServices").addEventListener("click", (e) => refreshGattServices(e.currentTarget));

  document.querySelectorAll(".probe-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("probeCmdInput").value = btn.dataset.cmd;
    });
  });

  $("probeForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const raw = $("probeCmdInput").value.trim();
    const cmd = raw.toLowerCase().startsWith("0x") ? parseInt(raw, 16) : parseInt(raw, 10);
    if (!Number.isInteger(cmd) || cmd < 0 || cmd > 255) {
      showToast("El comando debe ser un byte entre 0x00 y 0xFF", "err");
      return;
    }
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    runAction(
      btn,
      () => apiJson("/api/ble/probe", { method: "POST", body: { cmd } }),
      `Sonda 0x${cmd.toString(16).padStart(2, "0")} enviada`
    );
  });

  $("rawWriteForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector('button[type="submit"]');
    runAction(
      btn,
      () =>
        apiJson("/api/ble/raw", {
          method: "POST",
          body: {
            char_uuid: $("rawCharUuid").value.trim(),
            hex_data: $("rawHexData").value.trim(),
            response: $("rawWithResponse").checked,
          },
        }),
      "Payload hexadecimal enviado"
    );
  });

  $("btnToggleAutoScroll").addEventListener("click", () => {
    appState.autoScrollLogs = !appState.autoScrollLogs;
    $("btnToggleAutoScroll").textContent = `Auto-scroll: ${appState.autoScrollLogs ? "ON" : "OFF"}`;
  });

  $("btnClearLogs").addEventListener("click", () => {
    $("logConsole").innerHTML = "";
  });
}

/* ---------- Bootstrap ---------- */
async function bootstrap() {
  setupTabs();
  renderAlarms([]);
  renderContacts();
  updateCurlExample();
  syncSimFromInputs();
  drawFallbackWatchfaceCanvas();
  wireEvents();
  connectWebSocket();

  try {
    const [combined, macroMeta] = await Promise.all([
      apiJson("/api/state"),
      apiJson("/api/macros"),
    ]);
    if (macroMeta.allowed_actions) appState.allowedActions = macroMeta.allowed_actions;
    appState.macros = macroMeta.mapping || combined.macros || {};
    renderMacrosTable();
    renderWatchState(combined.state);
    renderPomodoroStatus(combined.pomodoro);
    if (combined.upload_state) renderUploadProgress(combined.upload_state);
    if (combined.media_bridge) renderMediaBridgeStatus(combined.media_bridge);
    (combined.logs || []).forEach(appendLogEntry);
  } catch (err) {
    showToast(`Error cargando estado inicial: ${err.message}`, "err");
  }

  await loadWatchfaceTemplates();
  schedulePreview(true);
  refreshInstalledWatchfaces();
  refreshMediaBridge();
  refreshWatchfacesList();
  refreshImports();
  refreshGattServices();
}

document.addEventListener("DOMContentLoaded", bootstrap);
