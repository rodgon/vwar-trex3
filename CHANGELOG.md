# Changelog & Memoria del Proyecto — VWAR T-Rex 3 / DM58

Registro persistente de cambios, hallazgos confirmados en hardware real (`DM58` / `ATS3085L`, firmware `AT328NNV002939`) y estado actual para mantener continuidad entre sesiones y forks.

---

## Hardware & Protocolo DM58 Confirmados

- **Pantalla y formato**: `466×466` AMOLED, GloryFitPro **v4**, LZ4 (`RGB565` flag=0/method=2 y `ARGB6666` flag=1/method=3).
- **Límite de tamaño `.bin`**: `679.936 B` (`664 KB`).
- **Slots personalizados en reloj**: `custom_slots = 4` (si los 4 slots custom están ocupados, una subida nueva termina pero no se aplica hasta borrar uno).
- **Alineación obligatoria DM58 (`ATS3085L`)**: verificado sobre **431 bloques no-manecilla en 32 `.bin` oficiales de `AT328NN` (`platform=2`)** extraídos de la tablet (`marco.bin`, `camuflaje.bin`, `energia.bin`, etc.): **100% tienen `x` par (`x % 2 == 0`) y ancho `w` par (`w % 2 == 0`)**. Si un bloque no-manecilla tiene `x` impar, el firmware DM58 lo descarta silenciosamente:
  - Explicado por qué `DaysOfWeek (15)` no aparecía ni en `Vintage Lunar.bin` (`x=181`) ni en `2_mark_18.bin` (`x=153`, incluso en inglés).
  - Explicado por qué `T-Rex Horizon Pro.bin` (`day_night_horizon`) se quedaba fijo en Noche: `HoursTensDigits (57)` tenía `x=93` (impar) y `HoursOnesDigits (58)` tenía `x=103` (impar).
- **Bluetooth PC actual**: adaptador Atheros **BT 4.0** (`HCI/LMP 4.0`) → sin DLE/2M PHY → el reloj fija `watch_mtu = 17` (`11 B`/chunk, ~3–4 min por esfera). En móvil BT 5.x negocia `watch_mtu = 244` (`238 B`/chunk, ~20–30 s).
- **Bloques verificados en hardware real (actualizado con foto real de `CAMI-CARO-PAULI`)**:
  - `57` (`HoursTensDigits`), `58` (`HoursOnesDigits`), `59` (`MinutesTensDigits`), `60` (`MinutesOnesDigits`) con `cnt=14` (`-./0123456789:`) **funcionan correctamente** en las esferas importadas (`2_mark_18.bin`, `the-punisher-watch.bin`, `ultra_face_204.bin`).
  - `ARGB6666` (`1`, `2`, `3`, `13`, `19`, `21`, `25`, `32`) tiene **transparencia real limpia** sobre fondos claros en DM58.
  - `RGB565` en `18` (`PulseImages`) y `20` (`WeatherImages`) **NO transparenta el negro `(0,0,0)`** en DM58 (pinta cuadrado negro sólido) → usar `ARGB6666` (`use_alpha=True`).
  - `TemperatureDigits (21)` en DM58 se alinea a la derecha (cuando marca `0`, aparece desplazado ~24 px a la derecha respecto a `x`) → dejar suficiente margen izquierdo antes de `°C`.
  - Límite práctico observado: mantener `block_count <= 14` y `DaysOfWeek (15)` por debajo de `~50 KB` comprimidos (`span`); con `16` bloques y `DaysOfWeek = 71 KB`, el firmware omitió `8`, `9`, `15` y `33`.
  - El DM58 **no soporta** `MOON` (30 fases lunares de Zepp OS), `DATE_POINTER` ni `IMG_POINTER` de batería (por eso `3-xmax-watchbase00-trex3pro.bin` horneó esos elementos estáticos en `Background`).

---

## 2026-12-16

### Cambiado
- **`dev_terminal` («Pizarra Matemática HD», [Pizarra Matematica HD.bin](file:///datos/Desarrollos_IA/vwar-trex3/data/watchfaces/Pizarra%20Matematica%20HD.bin), `548.299 B` / `535.4 KB`, `dial_id=01f0d3b3`, `15` bloques, `5` deduplicados)**:
  - Sustituidos los antiguos micro-diagramas (`58`) y onda lateral (`51`) —poco visibles en pantalla AMOLED real— por un **Globo Terráqueo Solar protagonista de 4 fases** (`132×162 ARGB6666 = 64.152 B < 64 KB`) en **ventana arqueada de latón y tiza** en `(236, 222)` apoyada sobre la repisa de madera, usando los assets permanentes `app/assets/dev_terminal/globe_{dawn,day,sunset,night}.png` con el motor verificado `57` + `58` (`07–09` Amanecer, `10–16` Día, `17–19` Atardecer, `20–06` Noche).
  - **Diseño Opción B1 con 0 % solapamientos**: se conservan intactas todas las fórmulas y dibujos de la pizarra (`E=mc²`, `π≈3.14`, parábola, `a²+b²=c²`, `∫f(x)dx`, `∑`, escuadra y gráfica sinusoidal); `DaysOfWeek (15)` compacto (`126×26`, `x=170, y=78`), hora `2_mark_18` (`44×64`) con óvalo azul `BAT` a la derecha (`310..398, 124..168`, `BatteryChargeDigits` en `x=326` con margen para `100 %`) y columna izquierda de telemetría (`DIA`, clima `°C`, pulso, pasos y `km`), todos en `ARGB6666` con `x` y `w` pares.
  - Activado `has_day_night=True` en `_TEMPLATE_META["dev_terminal"]`, ajustada detección `has_day_night` en `inspect_watchface_bin()` (`width >= 120`), actualizadas etiquetas en [static/index.html](file:///datos/Desarrollos_IA/vwar-trex3/static/index.html) y [static/app.js](file:///datos/Desarrollos_IA/vwar-trex3/static/app.js), y añadida `dev_terminal` a `test_4phase_sky_distinct_and_digit_frames_under_64kb` en [tests/test_watchface.py](file:///datos/Desarrollos_IA/vwar-trex3/tests/test_watchface.py) (`.venv/bin/pytest -v` → `56 passed`).

---

## 2026-12-15

### Cambiado
- **Diferenciación Amanecer vs Atardecer y reducción `< 64 KB` por frame en `app/watchface.py`**:
  - Añadido `DM58_MAX_DIGIT_FRAME_BYTES = 65_536`.
  - **`day_night_horizon` (`T-Rex Horizon Pro.bin`)**:
    - Bloque `57` (`HoursTensDigits`, `RGB565`): recortado de `288×115` (`66.240 B`) a `280×112` (`62.720 B` < 64 KB) en `(93, 83)`.
    - Bloque `58` (`HoursOnesDigits`, `ARGB6666` semitransparente): nueva capa crepuscular `_render_horizon_twilight_overlay()` de `260×76` (`59.280 B` < 64 KB) en `(103, 83)` → sobre Noche (`07–09`) genera **Amanecer** frío púrpura-rosa con luna; sobre Día (`17–19`) genera **Atardecer** cálido coral-naranja intenso.
    - Peso total reducido de `545.769 B` a `442.837 B` (`dial_id=01f0eb24`).
  - **`swiss_chrono_day_night` (`Cronografo Suizo Dia-Noche.bin`)**:
    - Bloque `57`: `218×87` `RGB565` (`37.932 B`).
    - Bloque `58`: capa crepuscular `218×87` `ARGB6666` (`56.898 B`) diferenciando Amanecer (luna sobre borgoña-rosa) vs Atardecer (sol 24K sobre violeta-ámbar).
    - Peso total: `380.541 B` (`dial_id=01f0d436`).
  - Alineadas franjas horarias del simulador en `app/watchface.py` (`_sky_phase_for_hour`) y `static/app.js` (`getSkyPhaseInfo`) a `07–09` Amanecer / `10–16` Día / `17–19` Atardecer / `20–06` Noche.
- **Tests (`tests/test_watchface.py`)**:
  - Añadido `test_4phase_sky_distinct_and_digit_frames_under_64kb` para `day_night_horizon` y `swiss_chrono_day_night`.
  - Actualizado `test_vintage_moonphase_7_distinct_lunar_phases_and_limits` con `block_count <= 14` y `DaysOfWeek` `104×50` (`< 50 KB` span).
- **Corrección `vintage_moonphase` (`VWAR Vintage Lunar.bin`) tras foto real del DM58**:
  - Pasados `PulseImages (18)` y `WeatherImages (20)` a `ARGB6666` (`use_alpha=True`) para eliminar cuadrados negros y quitada píldora oscura de clima.
  - Desplazado `TemperatureDigits (21)` a `x=344` y `°C` a `x=390` para evitar solapamiento al marcar `0`.
  - Reducido `DaysOfWeek (15)` a `104×50` (`< 50 KB` span comprimido) y reducido total de bloques de `16` a `14` (sin `8` ni `9`, dejando `BatteryChargeDigits (33)` en `(206, 358)` con caja `%` y `BATERIA`).
  - Acortadas las colas traseras de `HoursHand` y `MinutesHand` para no cruzar sobre la ventana lunar.

- **Fix raíz DM58 en `app/watchface.py` tras auditoría de 32 `.bin` oficiales (`AT328NN`) y APK (`GloryFitPro`) de la tablet**:
  - **`_compile_bin()`**: fuerza `x = block.x & ~1` (alineación par obligatoria del blitter 2D ATS3085L) en todos los bloques que no son manecillas (`type_id not in (1, 2, 3)`).
  - **`vintage_moonphase` (`VWAR Vintage Lunar.bin`, `420 KB`, `16` bloques, Edición Blanco Perla Náutica 4 Fases)**:
    - Nuevo dial fotorrealista **blanco perla con ondas guilloché 3D**, bisel GMT 24h bicolor (azul marino arriba / plata abajo), índices aplicados y 2 subesferas azul marino a las 9 y las 3 ([white_wave_chassis.png](file:///datos/Desarrollos_IA/vwar-trex3/app/assets/vintage_lunar/white_wave_chassis.png)).
    - **Ventana celestial dinámica 4 fases a las 6 (`166, 260, 136×68 ARGB6666 = 27.744 B`)** mediante `57` + `58` (`ARGB6666`, sin esquinas ni cajas negras) usando esmaltes HD [sky_day.png](file:///datos/Desarrollos_IA/vwar-trex3/app/assets/vintage_lunar/sky_day.png) (sol 24K + nubes) y [sky_night.png](file:///datos/Desarrollos_IA/vwar-trex3/app/assets/vintage_lunar/sky_night.png) (luna con cráteres + cielo estrellado) + capa crepuscular para **Amanecer (`07–09`), Día (`10–16`), Atardecer (`17–19`) y Noche (`20–06`)**.
    - **Manecillas 4x HD en acero azulado 3D** (`_render_vintage_breguet_hands` con `scale=4`, sombreado metálico biselado por píxel, canal Super-LumiNova hundido, sombra difusa gaussiana y piñón central metálico abombado) + segundero fino con puntero triangular luminoso; activado `has_day_night=True` en el catálogo para que el simulador web muestre las 4 fases automáticamente (`VWAR Vintage Lunar.bin`, `426.944 B`, `id=01f06821`).
  - **`day_night_horizon` (`T-Rex Horizon Pro.bin`, `443.132 B`, `dial_id=01f090c6`)**:
    - Alineados `HoursTensDigits (57)` (`280×112`) a **`x=92`** (par) y `HoursOnesDigits (58)` (`260×76 ARGB6666`) a **`x=102`** (par), manteniendo la cúpula base en `(89, 83)`.
  - **`swiss_chrono_day_night` (`Cronografo Suizo Dia-Noche.bin`, `380.674 B`, `dial_id=01f07ea5`)**:
    - Alineado `DayDigits (13)` de `x=221` a **`x=220`** (par).
  - **`tactical_chrono` y `cyber_telemetry`**: alineados `AmPmText (16)` y `Animation (51)` a `x` par.
- **Hardware (`DM58`, foto real `17:40` y `20:31` de `T-Rex Horizon Pro`)**:
  - Confirmado que `RGB565` en `HoursTensDigits (57)` se dibuja **opaco sin colorkey negro `(0,0,0)`** en DM58: por eso a las `17:40` se veía el atardecer alpino completo pero con esquinas triangulares negras, y a las `20:31` (`blank_tens` negro) tapaba la cúpula con un rectángulo negro sólido.
  - **Fix visual sin rectángulos ni esquinas negras + alineación UI limpia**:
    - **`day_night_horizon` (`T-Rex Horizon Pro.bin`, `560.722 B` / `547.6 KB`, `dial_id=01f0a68d`)**:
      - `_build_4phase_24h_layers` recibe `night_img` y rellena `'0'` y `'2'` (`00–09` y `20–23`) con el paisaje nocturno y `'1'` (`10–19`) con el diurno, pre-compuestos sobre el recorte exacto del bisel de titanio `(90, 83, 284×112)` (`63.616 B`) con borde exterior unificado (`inner_mask`), eliminando el rectángulo negro nocturno, las esquinas negras y la costura perimetral de 1–3 px.
      - Pasados **todos los dígitos y widgets pequeños (`8, 9, 13, 15, 18, 19, 20, 21, 25, 30, 32, 33`) a `ARGB6666` (`use_alpha=True`)** para eliminar recuadros negros en la barra inferior, pods y fecha.
      - Corregidos solapamientos con alineación derecha DM58: `TemperatureDigits (21)` en `x=282` (`°C` en `x=338`) para que `0` no pise `°C`; barra inferior ensanchada con `Connection (9)` en `x=126`, `BatteryImages (8)` en `x=150`, `BatteryChargeDigits (33)` en `x=182` (`%` en `x=232`), `KCAL` en `x=266` y `CaloriesDigits (30)` en `x=286`; `BPM` recogido a `740` (2x).
    - **`swiss_chrono_day_night` (`Cronografo Suizo Dia-Noche.bin`, `395.554 B` / `386.3 KB`, `dial_id=01f06af3`)**:
      - `day_plate` y `57` (`HoursTensDigits`, `218×87`) en **`ARGB6666` (`use_alpha=True`, `56.898 B`)** con transparencia real fuera del arco y en Noche/Amanecer.
      - Rediseño horológico de la mitad inferior en `2x`: sub-registros gemelos `PASOS` y `BAT %` con doble bisel acero/oro, ventana *Grande Date* (`14`) a las 6 en punto, divisoria con acento dorado, `°C` movido a `x=323` (`646` en `2x`) y **todos los dígitos e iconos (`9, 13, 15, 20, 21, 25, 33`) migrados a `ARGB6666` (`_render_alpha_digit_pool` + `use_alpha=True`)** sin bordes pixelados ni cajas negras.
- **Validado en reloj físico (`DM58`, `AT328NNV002939`)**:
  - **`VWAR Vintage Lunar.bin` (`01f069f1`)**: ventana lunar `DaysOfWeek (15)` (`x=180`, `ARGB6666`) y todos los subdials renderizan limpios sin cuadros negros.
  - **`Horizonte.bin` / `T-Rex Horizon Pro.bin` (`01f041f4` / `01f0a68d`)**: validada en vivo por BLE la transición completa de las 4 fases (`08:40` Amanecer → `13:40` Día → `18:40` Atardecer → `02:31` Noche, restaurando `sync-time` al final). Cero recuadros negros, bisel sin costuras y lectura limpia de `0 °C` y `95 %`.
  - **`dev_terminal` («Pizarra Matemática HD», [Pizarra Matematica HD.bin](file:///datos/Desarrollos_IA/vwar-trex3/data/watchfaces/Pizarra%20Matematica%20HD.bin), `418.313 B` / `408.5 KB`, `dial_id=01f056c7`, `16` bloques, `6` deduplicados)**:
    - Rediseño fotorrealista de aula sobre **pizarra verde bosque oscuro** ([chalkboard_bg.png](file:///datos/Desarrollos_IA/vwar-trex3/app/assets/dev_terminal/chalkboard_bg.png)) con fórmulas matemáticas en tiza fina (`E=mc²`, `π≈3.14`, `a²+b²=c²`, `∫f(x)dx`, `∑`, triángulo `θ`), escuadra a las 9h y repisa curva de madera con borrador y tizas de colores en el borde inferior.
    - **Dinamismo horario + animación continua DM58**:
      - **10 diagramas matemáticos que rotan cada hora** (`HoursOnesDigits (58)` en `x=184, y=16`, `98×64 ARGB6666 = 18.816 B`/frame): Parábola $x^2$, Identidad de Euler, Espiral de Fibonacci $\varphi$, Cubo 3D, Onda $\sin/\cos$, Pitágoras visual, Átomo orbital, Campana de Gauss $\sigma$, Prisma óptico y Órbita de Kepler.
      - **Onda sinusoidal animada continua** a las 3h (`Animation (51)` en `x=392, y=208`, `62×50 ARGB6666 = 9.300 B`/frame, `8` frames con punto trazador amarillo, activable desde el checkbox «Animación» de la web).
    - **Números originales de tiza manuscrita de `2_mark_18`**: extraídos y limpiados en `app/assets/dev_terminal/` (`t_0..t_9`, `t_colon`, `p_0..p_9`, `k_dot`) y cargados vía `_load_dev_terminal_digit_pool` en `ARGB6666`.
    - **Correcciones DM58 respecto a `2_mark_18.bin`**: `DaysOfWeek (15)` en `x=152` par (`ARGB6666`, español), óvalo amarillo izquierdo con `DIA` + `DayDigits (13)`, óvalo azul `BAT` (`y=113..158`) con `BatteryChargeDigits (33)` en `x=294, y=131` sin solapar `%`, clima `°C`, pulso, calorías, pasos y `km` todos en `ARGB6666` con `x` y `w` pares.
    - Registrada en `TEMPLATE_IDS`/`TEMPLATE_CATALOG` (`has_animation=True`, [app/watchface.py](file:///datos/Desarrollos_IA/vwar-trex3/app/watchface.py)), `TEMPLATE_DISPLAY_NAMES` ([static/app.js](file:///datos/Desarrollos_IA/vwar-trex3/static/app.js)) y `#wfTemplate` ([static/index.html](file:///datos/Desarrollos_IA/vwar-trex3/static/index.html)).
  - **Tests**: `.venv/bin/pytest -v` → `55 passed` (incluyendo `dev_terminal` en compilación, inspección DM58 y alineación `x` par).
- **Mejoras UX pendientes**:
  - Avisar en la UI antes de subir un `.bin` si los 4 `custom_slots` del reloj ya están llenos.
  - Actualizar automáticamente el campo `#wfName` («Nombre de archivo / esfera») en `applyTemplateMetadata()` ([static/app.js](file:///datos/Desarrollos_IA/vwar-trex3/static/app.js)) al cambiar de plantilla (si no se ha editado manualmente), para evitar sobrescribir `T-Rex Horizon Pro.bin` por accidente.
