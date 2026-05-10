# Tracker de cross-platform

*[Read in English](cross-platform.md)*

Qué haría falta para correr `obsidian-agent` en Linux y macOS, organizado por superficie de manera que el trabajo parcial pueda landear de a poco.

El agent loop, el tool dispatcher, los schemas, el REPL, la lógica de audit/backup, el system prompt, y los wrappers de Obsidian en `tools.py` ya son platform-agnostic — stdlib de Python, sin APIs específicas de Windows. El acoplamiento a Windows vive en tres lugares: defaults de paths hardcoded (ya overrideables por env var), captura de audio (`voice.py`), y el binario del CLI de Obsidian.

## Inventario de superficies

| Superficie | Windows (actual) | macOS | Linux | Estado |
|---|---|---|---|---|
| **Binario del CLI de Obsidian** | `C:\Program Files\Obsidian\obsidian.com` | `/Applications/Obsidian.app/Contents/MacOS/Obsidian`? — TODO: confirmar si la misma superficie de subcomandos `obsidian.com`/`obsidian-cli` viene en el bundle de macOS | `obsidian` desde AppImage / Flatpak / `.deb`? — TODO: verificar | overrideable por env var; **funcionalidad no verificada fuera de Windows** |
| **Dir de app-data** | `%LOCALAPPDATA%\obsidian-agent` | `~/Library/Application Support/obsidian-agent` | `$XDG_DATA_HOME/obsidian-agent` (default `~/.local/share/obsidian-agent`) | hardcoded a la env var `LOCALAPPDATA` con fallback a `~/AppData/Local`; necesita branching por plataforma |
| **Captura de audio (input de ffmpeg)** | `-f dshow -i "audio=<name>"` | `-f avfoundation -i ":<index>"` | `-f pulse -i default` (o `-f alsa -i hw:0`) | Solo Windows |
| **Enumeración de mics** | `ffmpeg -list_devices true -f dshow -i dummy` (parsea stderr) | `ffmpeg -f avfoundation -list_devices true -i ""` | `pactl list short sources` o `arecord -L` | Solo Windows; el regex asume el formato de output de dshow |
| **API de cue de audio** | `winsound.MessageBeep` | `afplay /System/Library/Sounds/Ping.aiff` o NSBeep vía PyObjC | `paplay`/`aplay` de un sonido del sistema, o solo terminal `\a` | Solo Windows; degrada a la campanita del terminal en `ImportError` |
| **Binario de whisper** | `C:\whisper.cpp-vulkan\whisper-cli.exe` | `whisper-cli` en PATH (Homebrew o build local) | `whisper-cli` en PATH | overrideable por env var |
| **Archivo del modelo de whisper** | `<WHISPER_DIR>\models\ggml-large-v3-turbo.bin` | mismo `.bin`, distinta convención de path | mismo `.bin`, distinta convención de path | overrideable por env var; el archivo es portable |
| **Convenciones de path en el código** | mezcla de strings raw `r"C:\..."` y `Path` | POSIX | POSIX | ahora mayormente atrás de env vars; los strings raw que quedan son fallbacks default |
| **Hint de arranque de llama-server** | `start-llama.ps1` (PowerShell) | `start-llama.sh` (bash) | `start-llama.sh` (bash) | la constante `LLAMA_START_HINT` en `obsidian_agent.py` muestra ambas formas, defaultea a PowerShell primero |
| **Strip de BOM en PowerShell** | necesario (`obsidian_agent.py:_strip_bom`) | innecesario | innecesario | always-on; inocuo en plataformas que no emiten BOMs |

## Plan de porting por fases

### Fase 1 — Escape hatches por env var (actual)

Los paths hardcoded y la URL de llama se leen de env vars `OBSIDIAN_AGENT_*` con los defaults Windows como fallback. Esto desbloquea correr en una segunda máquina Windows sin tocar código, y le da a las fases siguientes un API estable de override. Ver la tabla [README "Variables de entorno"](../README.md#variables-de-entorno).

### Fase 2 — Defaults conscientes de la plataforma

Introducir una sola fuente de verdad para los paths default por plataforma. Dos opciones:

**Opción A — `paths.py`** (módulo nuevo, solo stdlib):
```python
# paths.py
import os
import sys
from pathlib import Path

def app_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "obsidian-agent"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "obsidian-agent"
    # Linux + otros: XDG
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "obsidian-agent"

def default_obsidian_bin() -> Path: ...
def default_whisper_dir() -> Path: ...
```

Las constantes al tope de `tools.py`, `voice.py`, `obsidian_agent.py` llaman a estos helpers; las env vars siguen overrideando.

**Opción B — branches inline con `sys.platform`** en cada constante. Menos abstracción pero spreadea el chequeo de plataforma por tres archivos.

Recomendación: A. Self-contained, fácil de testear.

### Fase 3 — Abstracción del backend de audio

`voice.py` tiene atado el recording, la enumeración de mics, y los cues de audio a dshow + winsound. Para correr en macOS o Linux, factorizarlo en un protocol `Recorder` con implementaciones por plataforma:

```
voice/
  __init__.py            # superficie pública (capture_query, voice_preflight, list_mics_and_exit)
  _common.py             # invocación de whisper, detección de silencio, _cue_* (fallback solo-terminal)
  _recorder.py           # protocol Recorder
  _recorder_dshow.py     # Windows
  _recorder_avfoundation.py  # macOS
  _recorder_pulse.py     # Linux
```

Selección de backend por `sys.platform`. El manejo de nombres de mic (el matcher por substring, la preservación de bytes) vive en el backend; el protocol expone `list_mics() -> list[str]` y `record_to_wav(mic, seconds, out_path) -> None`. Los cues de audio degradan a `\a` + visual en plataformas sin equivalente a winsound — ya es el no-op path en `ImportError`.

El item de roadmap "lazy import de `voice`" se acopla naturalmente con esto — el import del package `voice` se vuelve más lazy como side effect.

### Fase 4 — Verificación del CLI de Obsidian (el palo más alto)

La incógnita que bloquea todo lo demás. El setup actual usa `obsidian.com` — el helper que viene con Obsidian en Windows. No está oficialmente documentado como un CLI; los subcomandos disponibles (`search`, `read`, `daily:append`, etc.) salen de la instancia de Obsidian corriendo, vía handlers del URI scheme.

**Preguntas abiertas:**
1. ¿El bundle de Obsidian para macOS expone la misma superficie? El URI scheme `obsidian://` es cross-platform, pero el binario que traduce una invocación CLI a llamadas URI es de lo que dependemos.
2. Misma pregunta para Linux (AppImage, Flatpak, `.deb`).
3. Si la respuesta es "no", ¿cuál es el camino más limpio? Opciones:
   - Reemplazar las llamadas a subprocess con HTTP al plugin Obsidian Local REST API (un plugin real, cross-platform, bien documentado). Trade-off: agrega una dependencia de plugin a los prerequisitos.
   - Reemplazar con manipulación directa de archivos del vault para lecturas (caminar el filesystem) y launches del URI scheme `obsidian://` para escrituras. Trade-off: las escrituras quedan desincronizadas con la instancia de Obsidian corriendo hasta que tome el cambio del archivo.
   - Construir un CLI shim chico en Rust/Go que emita URIs `obsidian://` y espere a que terminen. Trade-off: otro binario para shippear.

**Hasta que se resuelva, el proyecto es Windows-only.** `pyproject.toml` debería reflejarlo:
```toml
classifiers = ["Operating System :: Microsoft :: Windows"]
```

## Won't-do

Estas piezas ya son platform-agnostic — no refactorizar por refactorizar:

- El agent loop (`agent_loop`, `run_agent_turn`).
- El dispatcher de tools y los schemas (`tools.invoke`, `TOOLS_SCHEMA`).
- El system prompt y las traducciones al español.
- El REPL.
- La lógica de audit log + backup.
- El gate de subprocess `_run_obsidian()` (la diferencia de plataforma vive en el binario que llama, no en el wrapper).
