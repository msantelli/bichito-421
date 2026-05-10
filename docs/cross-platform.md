# Cross-platform tracker

*[Leer en español](cross-platform.es.md)*

What it would take to run `obsidian-agent` on Linux and macOS, organized by surface so partial work can land independently.

The agent loop, tool dispatcher, schemas, REPL, audit/backup logic, system prompt, and `tools.py` Obsidian wrappers are already platform-agnostic — Python stdlib, no Windows-specific APIs. The Windows coupling lives in three places: hardcoded path defaults (already env-overridable), audio capture (`voice.py`), and the Obsidian CLI binary itself.

## Surface inventory

| Surface | Windows (current) | macOS | Linux | Status |
|---|---|---|---|---|
| **Obsidian CLI binary** | `C:\Program Files\Obsidian\obsidian.com` | `/Applications/Obsidian.app/Contents/MacOS/Obsidian`? — TODO: confirm whether the same `obsidian.com`/`obsidian-cli` subcommand surface ships in the macOS bundle | `obsidian` from AppImage / Flatpak / `.deb`? — TODO: verify | env-overridable; **functionality unverified outside Windows** |
| **App-data dir** | `%LOCALAPPDATA%\obsidian-agent` | `~/Library/Application Support/obsidian-agent` | `$XDG_DATA_HOME/obsidian-agent` (default `~/.local/share/obsidian-agent`) | hardcoded to `LOCALAPPDATA` env var with `~/AppData/Local` fallback; needs platform branching |
| **Audio capture (ffmpeg input)** | `-f dshow -i "audio=<name>"` | `-f avfoundation -i ":<index>"` | `-f pulse -i default` (or `-f alsa -i hw:0`) | Windows only |
| **Mic enumeration** | `ffmpeg -list_devices true -f dshow -i dummy` (parse stderr) | `ffmpeg -f avfoundation -list_devices true -i ""` | `pactl list short sources` or `arecord -L` | Windows only; regex assumes dshow output format |
| **Audio cue API** | `winsound.MessageBeep` | `afplay /System/Library/Sounds/Ping.aiff` or NSBeep via PyObjC | `paplay`/`aplay` of a system sound, or terminal `\a` only | Windows only; falls back gracefully to terminal bell on ImportError |
| **Whisper binary** | `C:\whisper.cpp-vulkan\whisper-cli.exe` | `whisper-cli` on PATH (Homebrew or built locally) | `whisper-cli` on PATH | env-overridable |
| **Whisper model file** | `<WHISPER_DIR>\models\ggml-large-v3-turbo.bin` | same `.bin` file, different path convention | same `.bin` file, different path convention | env-overridable; the file itself is portable |
| **Path conventions in code** | mix of raw `r"C:\..."` strings and `Path` | POSIX | POSIX | now mostly behind env vars; remaining raw strings are in default fallbacks |
| **llama-server start hint** | `start-llama.ps1` (PowerShell) | `start-llama.sh` (bash) | `start-llama.sh` (bash) | the `LLAMA_START_HINT` constant in `obsidian_agent.py` shows both forms, defaults to PowerShell first |
| **PowerShell BOM strip** | needed (`obsidian_agent.py:_strip_bom`) | not needed | not needed | always-on; harmless on platforms that don't emit BOMs |

## Phased porting plan

### Phase 1 — Env-var escape hatches (current)

Hardcoded paths and the llama URL read from `OBSIDIAN_AGENT_*` env vars with the existing Windows defaults as fallback. This unblocks running on a second Windows machine without code edits and gives later phases a stable override API. See the [README "Environment variables"](../README.en.md#environment-variables) table.

### Phase 2 — Platform-aware defaults

Introduce a single source of truth for default paths per platform. Two options:

**Option A — `paths.py`** (new module, stdlib only):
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
    # Linux + others: XDG
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "obsidian-agent"

def default_obsidian_bin() -> Path: ...
def default_whisper_dir() -> Path: ...
```

Top-of-module constants in `tools.py`, `voice.py`, `obsidian_agent.py` call these helpers; env vars still override.

**Option B — inline `sys.platform` branches** at each constant. Less abstraction but spreads the platform check across three files.

Recommendation: A. Self-contained, easy to test.

### Phase 3 — Audio backend abstraction

`voice.py` ties recording, mic enumeration, and audio cues to dshow + winsound. To run on macOS or Linux, factor it into a `Recorder` protocol with platform-specific implementations:

```
voice/
  __init__.py            # public surface (capture_query, voice_preflight, list_mics_and_exit)
  _common.py             # whisper invocation, silence detection, _cue_* (terminal-only fallback)
  _recorder.py           # Recorder protocol
  _recorder_dshow.py     # Windows
  _recorder_avfoundation.py  # macOS
  _recorder_pulse.py     # Linux
```

Backend selection by `sys.platform`. Mic-name handling (the substring matcher, byte preservation) lives in the backend; the protocol exposes `list_mics() -> list[str]` and `record_to_wav(mic, seconds, out_path) -> None`. Audio cues degrade to `\a` + visual on platforms without a winsound equivalent — already the no-op path on `ImportError`.

The roadmap's "lazy import of `voice`" item pairs naturally with this — the `voice` package import becomes lazier as a side effect.

### Phase 4 — Obsidian CLI verification (the tall pole)

The unknown that blocks everything else. The current setup uses `obsidian.com` — the helper that ships alongside Obsidian on Windows. It's not officially documented as a CLI; the available subcommands (`search`, `read`, `daily:append`, etc.) come from the running Obsidian instance via URI scheme handlers.

**Open questions:**
1. Does the macOS Obsidian bundle expose the same surface? The `obsidian://` URI scheme is cross-platform, but the binary that translates a CLI invocation into URI calls is what we're depending on.
2. Same question for Linux (AppImage, Flatpak, `.deb`).
3. If the answer is "no", what's the cleanest path? Options:
   - Replace subprocess calls with HTTP calls to the Obsidian Local REST API plugin (a real plugin, cross-platform, well-documented). Trade-off: adds a plugin dependency to the prerequisites.
   - Replace with direct vault-file manipulation for reads (just walk the filesystem) and `obsidian://` URI scheme launches for writes. Trade-off: writes become unsynchronized with the running Obsidian instance until it picks up the file change.
   - Build a thin shim CLI in Rust/Go that emits `obsidian://` URIs and waits for completion. Trade-off: another binary to ship.

**Until resolved, the project is Windows-only.** `pyproject.toml` should reflect that:
```toml
classifiers = ["Operating System :: Microsoft :: Windows"]
```

## Won't-do

These pieces are already platform-agnostic — don't refactor for the sake of it:

- The agent loop (`agent_loop`, `run_agent_turn`).
- The tool dispatcher and schemas (`tools.invoke`, `TOOLS_SCHEMA`).
- The system prompt and Spanish translations.
- The REPL.
- Audit log + backup logic.
- The `_run_obsidian()` subprocess gate (the platform difference lives in the binary it calls, not the wrapper).
