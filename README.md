# VWAR T-Rex 3 / DM58 Local Control Center

Aplicación web local (Python + FastAPI + Bleak + HTML/JS) para conectar y administrar el smartwatch **DM58 (VWAR T-Rex 3)** vía Bluetooth Low Energy desde Linux sin depender de la nube ni de la app móvil propietaria.

## Hardware y Protocolo Verificados

- **Reloj objetivo:** `DM58` (SoC Actions `ATS3085L`, modelo reportado `NAL-WB00`, firmware observado `AT328NNV002939`, pantalla AMOLED 466×466).
- **Protocolo:** `GloryFitPro` sobre GATT:
  - Servicio DATA `0x56ff` (`0x34f1` write / `0x34f2` notify)
  - Servicio CMD `0x55ff` (`0x35f1` write / `0x35f2` notify)
  - Servicios vendor adicionales detectados en el reloj: `0xffd0` y UUIDs Actions `e49a25f8-...`, `e49a3001-...`.

## Estructura del Proyecto

- `app/protocol.py`: Codificador de tramas `GloryFitPro`, reensamblador multi-chunk con verificación XOR (`FrameReassembler`) y decodificador de eventos.
- `app/ble_manager.py`: Gestor BLE asíncrono con `bleak`, adquisición de MTU en BlueZ y stream de eventos por WebSocket.
- `app/macros.py`: Puente de macros Linux (`playerctl`, `pactl`, `notify-send` con lista blanca segura) + temporizador Pomodoro conectado al reloj.
- `app/watchface.py`: Estudio de esferas AMOLED 466×466 (compilador `.bin` v3 RGB565 + LZ4 con cabecera de 24 bytes y CRC32, e inspector `.bin`).
- `app/server.py` y `run.py`: Servidor FastAPI REST + WebSocket + UI estática.
- `static/`: Interfaz web local (`Panel`, `Puente PC ↔ Reloj`, `Estudio de Esferas`, `Laboratorio BLE`).
- `tools/ble_scan.py`: Herramienta CLI independiente para escanear e inspeccionar servicios GATT.

## Ejecución Local

1. Desconecta temporalmente el reloj de tu teléfono (para que emita publicidad BLE `DM58`).
2. Inicia el servidor web local:

```bash
.venv/bin/python run.py
```

3. Abre en tu navegador: `http://127.0.0.1:8765`

## Pruebas

```bash
.venv/bin/pytest -v
```

> **Nota sobre esferas `.bin` (DM58 v4 verificado):** El estudio compila esferas en formato **v4 (`466×466`, LZ4 `RGB565`/`ARGB6666`, 14 glifos ASCII `0x2D..0x3A`, máx. `664 KB`)** y permite tanto activar esferas instaladas (`CMD 0xE3`) como subir esferas personalizadas directamente por BLE (`CMD 0xE3`/`0xE4` con control de flujo cada 4 KB y validación estricta pre-envío de CRC32, versión v4, resolución y tamaño).
