# VWAR T-Rex 3 / DM58 Local Control Center & Watchface Studio

Suite local en **Python + FastAPI + Bleak + HTML/JS** para controlar, automatizar y crear esferas personalizadas (`.bin` v4) para smartwatches **DM58 / VWAR T-Rex 3** (SoC Actions `ATS3085L`, plataforma `GloryFitPro`) directamente desde Linux por Bluetooth Low Energy (BLE), sin depender de la nube ni de la aplicación móvil propietaria.

> **Enfoque del proyecto (nota sobre la interfaz):** la interfaz web (`static/`) es deliberadamente sencilla y funcional (*tosca* en lo visual), ya que el objetivo principal y el núcleo real del programa era lograr **conectarse al reloj por BLE** y **diseñar, convertir y subir nuevas esferas**. El resto de pestañas y utilidades (`Puente PC ↔ Reloj`, Pomodoro, macros y `Laboratorio BLE`) quedan como entorno de laboratorio experimental.

---

## Qué hemos logrado (Ingeniería Inversa & Capacidades)

### 1. Emulación completa del protocolo BLE `GloryFitPro` (`app/protocol.py` + `app/ble_manager.py`)
- **Servicios GATT verificados en hardware real (`DM58`, modelo `NAL-WB00`, firmware `AT328NNV002939`)**:
  - Servicio **CMD** `0x55ff` (`0x35f1` write / `0x35f2` notify).
  - Servicio **DATA** `0x56ff` (`0x34f1` write / `0x34f2` notify).
- **Reensamblador y verificación de integridad**: `FrameReassembler` reconstruye tramas multi-chunk con validación de checksum **XOR** y decodifica información del dispositivo, batería, actividad diaria, alarmas, estado de slots de esferas y eventos en vivo por **WebSocket**.
- **Control total del reloj desde PC**:
  - Sincronización de hora, notificaciones push, alarmas, contactos, pronóstico meteorológico (integrado con **Open-Meteo**, sin API key) y control multimedia/volumen.
  - **Puente PC ↔ Reloj (`app/macros.py`)**: dispara acciones seguras en Linux (`playerctl`, `pactl`, `notify-send` con lista blanca) y temporizador **Pomodoro** sincronizado con el reloj.
  - **Subida OTA de esferas por BLE (`CMD 0xE3` / `0xE4`)**: transferencia con control de flujo cada **4 KB**, reintentos automáticos, negociación de MTU en BlueZ y validación estricta pre-envío (versión, resolución, CRC32 y límite de tamaño).

### 2. Compilador e Inspector Nativo de Esferas DM58 v4 (`app/watchface.py`)
Mediante análisis de capturas BLE (`tools/parse_ble_capture.py`) y 32 binarios oficiales (`AT328NN`), se documentaron e implementaron las reglas exactas del renderizador 2D del `ATS3085L`:
- **Formato binario v4 (`466×466` AMOLED)**: cabecera de 24 bytes, tabla de descriptores de bloque, CRC32 y flujo de frames comprimidos con **LZ4** en dos codificaciones:
  - `RGB565` (`flag=0`, `method=2`) para fondos opacos y vistas previas.
  - `ARGB6666` (`flag=1`, `method=3`) para **transparencia real limpia** en agujas, dígitos, iconos y capas crepusculares.
- **Invariantes de hardware DM58 implementados y testeados**:
  - **Alineación par obligatoria**: todo bloque no-manecilla debe tener `x` par (`x % 2 == 0`) y ancho `w` par (`w % 2 == 0`); el firmware descarta silenciosamente los bloques con `x` impar.
  - **Techo de buffer LZ4 en dígitos (`57`/`58`)**: `< 65.536 B` (`64 KB` sin comprimir) por frame (`DM58_MAX_DIGIT_FRAME_BYTES`).
  - **Límite total del `.bin`**: `679.936 B` (`664 KB`, `DM58_MAX_SIZE_BYTES`) y **4 slots personalizados** en el reloj.
  - **Deduplicación automática de recursos**: bloques que comparten secuencias de frames idénticas (por ejemplo, `HoursDigits` y `MinutesDigits`, o los dígitos de telemetría) apuntan a la misma dirección de memoria para ahorrar espacio.
  - **Inspector `.bin` (`inspect_watchface_bin`)**: audita CRC32, versión, `dial_id`, bloques, codificación, alineación y extrae la vista previa embebida.

### 3. Motor 4 Fases Solares (Amanecer → Día → Atardecer → Noche) y Animaciones
- **Ciclo solar real en hardware sin script (`57` + `58`)**: combinando `Background (17)` (Noche), `HoursTensDigits (57)` (Día en `10–16h`) y `HoursOnesDigits (58)` (`ARGB6666` semitransparente para el crepúsculo en horas `'7'`, `'8'`, `'9'`), las esferas cambian automáticamente entre **Amanecer (`07–09h`)**, **Día (`10–16h`)**, **Atardecer (`17–19h`)** y **Noche (`20–06h`)** en el propio reloj.
- **Animaciones continuas y manecillas analógicas HD**: soporte para bloques `Animation (51)` (frames en bucle), manecillas rotatorias supersampleadas (`1`, `2`, `3` — Horas, Minutos, Segundero perimetral) y simulador web en tiempo real de hora, batería, pasos, pulso, clima y fase solar.

### 4. Conversor de Esferas Zepp OS → DM58 (`app/zepp_import.py`)
- Lee paquetes `.zip` o carpetas de **Zepp OS / Amazfit** depositadas en `download/`, interpreta sus widgets y recursos gráficos (incluyendo decodificación de imágenes cuando aplica) y los recompila en un `.bin` v4 válido y alineado para el **DM58**.

### 5. Catálogo de Esferas Incluidas (`data/watchfaces/`)
- **Horizonte Día/Noche Ultra** (`day_night_horizon`): chasis 3D de titanio y carbono con panorámica alpina en 4 fases, dígitos cromados y segundero orbital.
- **Cronógrafo Suizo Día/Noche** (`swiss_chrono_day_night`): esfera antracita *sunburst*, complicación Sol/Luna en oro 24K (4 fases), agujas Dauphine y *Grande Date*.
- **VWAR Vintage Lunar** (`vintage_moonphase`): dial blanco perla con ondas guilloché 3D, bisel GMT bicolor, manecillas náuticas y ventana celestial 4 fases a las 6.
- **Pizarra Matemática HD** (`dev_terminal`): pizarra verde de aula con fórmulas intactas, dígitos manuscritos en tiza de `2_mark_18` y **Globo Terráqueo Solar en ventana arqueada de 4 fases**.
- **Ciclo Solar 24h** (`solar_cycle`), **Tactical Chrono** (`tactical_chrono`), **Cyber Telemetry HUD** (`cyber_telemetry`) y **Minimal Classic** (`minimal_classic`).

---

## Estructura del Proyecto

- `app/protocol.py`: Codificador de tramas `GloryFitPro`, `FrameReassembler` con validación XOR y decodificador de eventos.
- `app/ble_manager.py`: Gestor BLE asíncrono con `bleak`, adquisición de MTU en BlueZ y stream WebSocket.
- `app/watchface.py`: Motor gráfico, compilador `.bin` v4 (`RGB565`/`ARGB6666` + LZ4), simulador e inspector.
- `app/zepp_import.py`: Importador y conversor de paquetes Zepp OS a DM58 `.bin`.
- `app/macros.py`: Puente de macros Linux (`playerctl`, `pactl`, `notify-send`) y Pomodoro conectado al reloj.
- `app/server.py` y `run.py`: Servidor FastAPI REST + WebSocket + interfaz web.
- `static/`: Interfaz web local (`Panel`, `Puente PC ↔ Reloj`, `Estudio de Esferas`, `Laboratorio BLE`).
- `tools/ble_scan.py` y `tools/parse_ble_capture.py`: Escáner GATT CLI y parser de capturas `btsnoop` / `pklg` / bugreport.
- `tests/`: Suite de pruebas (`test_api.py`, `test_protocol.py`, `test_watchface.py`, `test_zepp_import.py`, `test_capture_parser.py`).

---

## Ejecución Local

1. Desconecta temporalmente el reloj de tu teléfono para que emita publicidad BLE (`DM58`).
2. Inicia el servidor web local:

```bash
.venv/bin/python run.py
```

3. Abre en tu navegador: `http://127.0.0.1:8765`, escanea tu reloj por BLE y conéctate.

## Pruebas

```bash
.venv/bin/pytest -v
```
