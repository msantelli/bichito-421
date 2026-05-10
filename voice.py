"""Voice input pipeline for obsidian-agent.

Records mic audio with ffmpeg dshow → transcribes with whisper.cpp →
returns Spanish text to feed into the agent loop.

Public surface used by `obsidian_agent.py`:
    voice_preflight(requested_mic) -> (mic_name, mic_bytes)
    capture_query(mic_bytes, seconds, initial_prompt, verbose) -> str
    list_mics_and_exit() -> NoReturn
    DEFAULT_MIC, DEFAULT_INITIAL_PROMPT
"""
from __future__ import annotations

import array
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime
from pathlib import Path

# Force UTF-8 on stdio (matches obsidian_agent.py).
for _stream in (sys.stdout, sys.stderr, sys.stdin):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

# --- Paths and tools ---------------------------------------------------------

WHISPER_DIR = Path(os.environ.get(
    "OBSIDIAN_AGENT_WHISPER_DIR",
    r"C:\whisper.cpp-vulkan",
))
WHISPER_BIN = Path(os.environ.get(
    "OBSIDIAN_AGENT_WHISPER_BIN",
    str(WHISPER_DIR / "whisper-cli.exe"),
))
WHISPER_MODEL = Path(os.environ.get(
    "OBSIDIAN_AGENT_WHISPER_MODEL",
    str(WHISPER_DIR / "models" / "ggml-large-v3-turbo.bin"),
))

# --- Defaults ----------------------------------------------------------------

# Mic: CLI flag --mic > OBSIDIAN_AGENT_MIC env var > error (no implicit default).
# Pass `--list-mics` to see what's available.
DEFAULT_MIC = os.environ.get("OBSIDIAN_AGENT_MIC")


def _load_whisper_initial_prompt() -> str:
    """Bias vocabulary for whisper-cli, loaded from a file path in
    OBSIDIAN_AGENT_WHISPER_PROMPT_FILE if set; otherwise empty.

    The file should contain a comma-separated list of names/terms that whisper
    is likely to mishear (proper nouns, jargon, acronyms). Kept outside the
    repo because it's typically very domain-specific.
    """
    override = os.environ.get("OBSIDIAN_AGENT_WHISPER_PROMPT_FILE")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


DEFAULT_INITIAL_PROMPT = _load_whisper_initial_prompt()

WHISPER_THREADS = "12"
MIN_WAV_BYTES = 4 * 1024  # below this, treat as empty/permission denied
# How long to wait after spawning ffmpeg for dshow to actually open the mic.
# The audio cue plays BEFORE this so the beep doesn't fight ffmpeg for the
# audio device (some USB headsets serialize playback behind active capture,
# which queues both beeps to the end of the recording).
DSHOW_INIT_S = 0.3

# Audio cues are unreliable on Windows when ffmpeg holds dshow exclusively
# (winsound.Beep gets serialized behind active capture on some hardware paths,
# notably USB headsets registered as Communications devices). We try two
# audio paths as best-effort and rely on a prominent visual cue as the real
# "talk now" signal.
try:
    import winsound  # noqa: E402

    _HAVE_WINSOUND = True
except ImportError:
    _HAVE_WINSOUND = False


def _cue_start() -> None:
    """Best-effort 'ready' cue: terminal bell + system asterisk sound + visual."""
    sys.stderr.write("\a")
    sys.stderr.flush()
    if _HAVE_WINSOUND:
        try:
            # MessageBeep uses a different audio path than Beep — system events
            # mixer rather than PCM-tone synthesis — and is more likely to
            # actually play while a capture stream is active.
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except (RuntimeError, OSError):
            pass


def _cue_stop() -> None:
    """Best-effort 'stopped' cue."""
    sys.stderr.write("\a")
    sys.stderr.flush()
    if _HAVE_WINSOUND:
        try:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except (RuntimeError, OSError):
            pass


def _print_talk_marker(seconds: int | None) -> None:
    """Loud visual 'talk now' cue. This is the *primary* signal — audio is bonus."""
    bar = "═" * 40
    label = f"HABLÁ AHORA — {seconds}s" if seconds is not None else "HABLÁ AHORA — Enter para parar"
    sys.stderr.write(f"\n{bar}\n  ▶▶▶  {label}\n{bar}\n")
    sys.stderr.flush()


def _print_stop_marker() -> None:
    sys.stderr.write("─" * 40 + "\n  ■   detenido\n")
    sys.stderr.flush()


class VoiceError(RuntimeError):
    """Voice pipeline failure. Caller decides exit code."""

    def __init__(self, message: str, exit_code: int = 4):
        super().__init__(message)
        self.exit_code = exit_code


def _die(msg: str, exit_code: int = 1) -> None:
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(exit_code)


# --- Mic enumeration --------------------------------------------------------

# ffmpeg lists devices on stderr, exits non-zero. Lines look like:
#   [dshow @ 0xNNN]  "Microphone (USB Audio)" (audio)
MIC_RE = re.compile(r'"([^"]+)"\s*\((audio)\)', re.IGNORECASE)


def list_dshow_mics() -> tuple[list[str], dict[str, bytes]]:
    """Return (display_names, name_to_bytes) for available dshow audio devices.

    The bytes mapping preserves the original encoding so ffmpeg can be
    re-invoked with the same byte sequence even when the active code page
    mangles the display name.
    """
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-list_devices",
            "true",
            "-f",
            "dshow",
            "-i",
            "dummy",
        ],
        capture_output=True,
        timeout=15,
    )
    raw = proc.stderr  # bytes
    text = raw.decode("utf-8", errors="replace")

    names: list[str] = []
    seen: set[str] = set()
    name_bytes: dict[str, bytes] = {}

    for line in text.splitlines():
        m = MIC_RE.search(line)
        if not m:
            continue
        name = m.group(1)
        if name in seen:
            continue
        seen.add(name)
        names.append(name)

        try:
            line_idx = text.index(line)
        except ValueError:
            continue
        try:
            before = text[: text.index('"' + name + '"', line_idx) + 1]
            byte_start = len(before.encode("utf-8", errors="replace"))
            name_b = name.encode("utf-8", errors="replace")
            candidate = raw[byte_start : byte_start + len(name_b)]
            name_bytes[name] = candidate if candidate else name_b
        except ValueError:
            name_bytes[name] = name.encode("utf-8", errors="replace")

    return names, name_bytes


def resolve_mic(
    requested: str, names: list[str], name_bytes: dict[str, bytes]
) -> tuple[str, bytes] | None:
    """Match a user-supplied mic name against the enumerated list (case-fold + substring)."""
    target = requested.casefold().strip()
    for n in names:
        if n.casefold().strip() == target:
            return n, name_bytes.get(n, n.encode("utf-8", errors="replace"))
    for n in names:
        if target in n.casefold():
            return n, name_bytes.get(n, n.encode("utf-8", errors="replace"))
    return None


# --- Preflight ---------------------------------------------------------------


def voice_preflight(requested_mic: str | None) -> tuple[str, bytes]:
    """Verify the voice toolchain is available and the mic resolves.

    Hard-exits (code 2) on missing binaries or unresolvable mic, matching the
    rest of obsidian_agent's preflight conventions. Returns (mic_name, mic_bytes)
    on success.
    """
    if shutil.which("ffmpeg") is None:
        _die(
            "ffmpeg no está en el PATH.\n"
            "Instalalo con:  winget install Gyan.FFmpeg\n"
            "Después abrí una terminal nueva y volvé a probar.",
            exit_code=2,
        )

    if not WHISPER_BIN.is_file():
        _die(f"No existe whisper-cli.exe en {WHISPER_BIN}", exit_code=2)
    if not WHISPER_MODEL.is_file():
        _die(f"No existe el modelo de whisper en {WHISPER_MODEL}", exit_code=2)

    names, name_bytes = list_dshow_mics()
    if not names:
        _die("ffmpeg no detectó ningún micrófono dshow.", exit_code=2)

    if not requested_mic:
        sys.stderr.write(
            "ERROR: no especificaste un micrófono.\n"
            "Pasá uno con --mic 'Nombre' o seteá la variable de entorno OBSIDIAN_AGENT_MIC.\n"
            "Micrófonos disponibles:\n"
        )
        for n in names:
            sys.stderr.write(f"  - {n}\n")
        sys.exit(2)

    match = resolve_mic(requested_mic, names, name_bytes)
    if match is None:
        sys.stderr.write(
            f"ERROR: el micrófono {requested_mic!r} no aparece en la lista de dshow.\n"
            "Disponibles:\n"
        )
        for n in names:
            sys.stderr.write(f"  - {n}\n")
        sys.exit(2)
    return match


# --- Recording --------------------------------------------------------------


def record_audio(
    mic_bytes: bytes, seconds: int | None, out_path: Path, verbose: bool = False
) -> float:
    """Record from the given mic to out_path. Returns elapsed wall time.

    Both fixed and interactive modes spawn ffmpeg with stdin=PIPE, wait
    DSHOW_INIT_S for the dshow device to actually open, then play the start
    cue. From that point on `seconds` (fixed) or until-Enter (interactive) is
    *usable* recording time — ffmpeg's `-t` is only a generous safety upper
    bound; the real stop signal is `q` on stdin.
    """
    mic_arg = b"audio=" + mic_bytes
    mic_arg_str = mic_arg.decode("utf-8", errors="surrogateescape")

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-loglevel", "error",
        "-f", "dshow",
        "-i", mic_arg_str,
        "-ac", "1",
        "-ar", "16000",
        "-sample_fmt", "s16",
    ]
    if seconds is not None:
        # Safety upper bound only; primary stop is `q` after our own sleep.
        cmd.extend(["-t", str(seconds + 10)])
    cmd.append(str(out_path))

    t0 = time.monotonic()

    # Best-effort audio cue BEFORE ffmpeg grabs dshow (may or may not be heard).
    _cue_start()

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL if not verbose else None,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="surrogateescape",
    )
    try:
        # dshow needs a moment to actually open the device before audio frames
        # land in the file. We block here so the "HABLÁ AHORA" visual marker
        # (the real cue the user reacts to) prints right when capture is real.
        time.sleep(DSHOW_INIT_S)
        _print_talk_marker(seconds)
        if seconds is not None:
            try:
                time.sleep(seconds)
            except KeyboardInterrupt:
                pass
        else:
            try:
                sys.stdin.readline()
            except KeyboardInterrupt:
                pass
        _print_stop_marker()
        # Graceful stop: `q` on ffmpeg's stdin makes it flush + write a valid
        # WAV header. terminate()/kill() can leave a corrupt file.
        try:
            if proc.stdin:
                proc.stdin.write("q")
                proc.stdin.flush()
                proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        raise

    # Best-effort audio cue AFTER ffmpeg releases the device.
    _cue_stop()

    elapsed = time.monotonic() - t0

    if not out_path.is_file() or out_path.stat().st_size < MIN_WAV_BYTES:
        raise VoiceError(
            "El archivo grabado está vacío.\n"
            "¿Permisos del micrófono? (Configuración → Privacidad → Micrófono)\n"
            "¿Está muteado el mic? ¿Otra app lo está usando?",
            exit_code=4,
        )

    # Whisper hallucinates "Gracias por ver el video" / "Thanks for watching"
    # on silent input (training-data leak from YouTube subtitles). Catch
    # silence here so we surface the real problem (muted mic, wrong device,
    # privacy denial) instead of forwarding a fake transcript to the agent.
    peak = _peak_amplitude(out_path)
    if peak < SILENCE_PEAK_THRESHOLD:
        raise VoiceError(
            f"El audio grabado parece silencio (pico={peak}, umbral={SILENCE_PEAK_THRESHOLD}).\n"
            "Causas habituales:\n"
            "  - el mic está muteado (revisá el switch físico o el botón del headset)\n"
            "  - permisos: Configuración → Privacidad → Micrófono\n"
            "  - otra app tiene el mic en modo exclusivo\n"
            "  - el dispositivo dshow seleccionado no es el correcto; probá con --list-mics y --mic NAME\n"
            "Si dudás, corré `obsidian-agent --from-voice --seconds 5 --keep-audio` y reproducí el WAV.",
            exit_code=4,
        )

    size_kb = out_path.stat().st_size / 1024
    print(f"[record] {size_kb:.1f} KB grabados en {elapsed:.2f}s, pico={peak} ({out_path.name})")
    return elapsed


SILENCE_PEAK_THRESHOLD = 200  # 16-bit signed PCM; ~0.6% of full scale (-44 dBFS)


def _peak_amplitude(wav_path: Path) -> int:
    """Return the peak absolute sample amplitude in the recorded WAV.

    Skips the first 300 ms (dshow init artifacts) and reads as 16-bit signed
    mono PCM, matching the ffmpeg recording params above.
    """
    try:
        with wave.open(str(wav_path), "rb") as w:
            sr = w.getframerate()
            n = w.getnframes()
            skip = min(int(0.3 * sr), max(0, n // 4))
            w.setpos(skip)
            raw = w.readframes(n - skip)
    except (wave.Error, OSError):
        return 0
    if len(raw) < 2:
        return 0
    samples = array.array("h")  # 16-bit signed
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if not samples:
        return 0
    return max(max(samples), -min(samples))


# --- Transcription -----------------------------------------------------------


def transcribe(
    audio_path: Path, initial_prompt: str, verbose: bool = False
) -> tuple[str, float]:
    txt_sidecar = audio_path.with_suffix(audio_path.suffix + ".txt")
    cmd = [
        str(WHISPER_BIN),
        "-m",
        str(WHISPER_MODEL),
        "-l",
        "es",
        "-t",
        WHISPER_THREADS,
        "-f",
        str(audio_path),
        "--prompt",  # this build of whisper-cli uses --prompt, not --initial-prompt
        initial_prompt,
        "--output-txt",
        "--no-prints",
        "--no-timestamps",
    ]

    t0 = time.monotonic()
    try:
        # cwd needs to exist (subprocess fails otherwise) and to host any
        # sidecar DLLs the build of whisper-cli loads relatively. Derive from
        # the binary path rather than WHISPER_DIR so users can override
        # WHISPER_BIN / WHISPER_MODEL alone without needing to set
        # WHISPER_DIR to an existing directory.
        result = subprocess.run(
            cmd,
            cwd=str(WHISPER_BIN.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
            check=True,
        )
    except subprocess.CalledProcessError as e:
        raise VoiceError(
            f"whisper-cli.exe falló (exit {e.returncode}).\n"
            f"stderr:\n{e.stderr or '(vacío)'}",
            exit_code=5,
        )
    elapsed = time.monotonic() - t0

    if verbose:
        print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)

    text = ""
    if txt_sidecar.is_file():
        try:
            text = txt_sidecar.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
    if not text.strip():
        text = result.stdout or ""

    if txt_sidecar.is_file():
        try:
            txt_sidecar.unlink()
        except OSError:
            pass

    print(
        f"[transcribe] {len(text.strip())} chars en {elapsed:.2f}s"
        + (f": {text.strip()[:80]!r}…" if text.strip() else " (vacío)")
    )
    return text.strip(), elapsed


# --- Helpers -----------------------------------------------------------------


def make_temp_wav_path() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(tempfile.gettempdir()) / f"obsidian-agent-{stamp}.wav"


# --- Public entry points -----------------------------------------------------


def list_mics_and_exit() -> None:
    """Print available mics and exit 0. Used by `--list-mics`."""
    if shutil.which("ffmpeg") is None:
        _die(
            "ffmpeg no está en el PATH. Instalalo con: winget install Gyan.FFmpeg",
            exit_code=2,
        )
    names, _ = list_dshow_mics()
    if not names:
        _die("ffmpeg no detectó ningún micrófono dshow.", exit_code=2)
    for n in names:
        print(n)
    sys.exit(0)


def capture_query(
    mic_bytes: bytes,
    seconds: int | None,
    initial_prompt: str,
    verbose: bool = False,
    keep_audio: bool = False,
) -> str:
    """Record + transcribe + clean up. Returns the trimmed Spanish transcript.

    Raises VoiceError on recording or transcription failure (caller decides
    how to surface it). Raises VoiceError(exit_code=4) if the transcript is
    empty.
    """
    wav_path = make_temp_wav_path()
    try:
        record_audio(mic_bytes, seconds, wav_path, verbose=verbose)
        transcript, _ = transcribe(wav_path, initial_prompt, verbose=verbose)
    finally:
        if not keep_audio:
            try:
                if wav_path.is_file():
                    wav_path.unlink()
            except OSError:
                pass

    if not transcript.strip():
        raise VoiceError(
            "No escuché nada. ¿El mic está muteado o hablaste muy bajo?",
            exit_code=4,
        )
    return transcript.strip()


# --- Smoke harness -----------------------------------------------------------

if __name__ == "__main__":
    print("=== voice.py smoke test ===")
    print()
    print("--- Mics ---")
    if shutil.which("ffmpeg") is None:
        _die("ffmpeg no está en el PATH.", exit_code=2)
    names, name_bytes = list_dshow_mics()
    for n in names:
        print(f"  - {n}")
    if not names:
        _die("Sin mics.", exit_code=2)

    print()
    print(f"--- Resolviendo {DEFAULT_MIC!r} ---")
    match = resolve_mic(DEFAULT_MIC, names, name_bytes)
    if match is None:
        sys.stderr.write(
            f"No se pudo resolver {DEFAULT_MIC!r}. Pasá un --mic explícito si "
            "querés probar la grabación.\n"
        )
        sys.exit(0)
    mic_name, mic_bytes = match
    print(f"  → {mic_name}")

    print()
    print("--- Grabando 3 segundos ---")
    try:
        text = capture_query(
            mic_bytes=mic_bytes,
            seconds=3,
            initial_prompt=DEFAULT_INITIAL_PROMPT,
            verbose=False,
        )
    except VoiceError as e:
        sys.stderr.write(f"VoiceError: {e}\n")
        sys.exit(e.exit_code)

    print()
    print("--- Transcripción ---")
    print(text)
