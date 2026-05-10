#!/usr/bin/env python3
"""Natural-language CLI agent over the Obsidian vault.

Pipeline:
    user query → llama-server tool-calling loop → Obsidian CLI tools →
    Spanish answer + side-effect summary.

Usage:
    obsidian-agent "qué notas tengo sobre <tema>?"
    obsidian-agent --dry-run "agregá al diario que probé el agente"
    obsidian-agent --list-tools
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import tools
import voice
# `memo` is imported lazily inside the voice classification paths so that
# text-only invocations never touch it. See _classify_and_run_memo() below.

# --- UTF-8 stdio -------------------------------------------------------------

for _stream in (sys.stdout, sys.stderr, sys.stdin):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

# Line-buffer stdout so REPL prompts and answers flush in real time even
# when stdout is piped (the default block buffer holds everything until exit).
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        pass

# --- Constants ---------------------------------------------------------------

LLAMA_URL = os.environ.get("OBSIDIAN_AGENT_LLAMA_URL", "http://127.0.0.1:8080").rstrip("/")
LLAMA_HEALTH = LLAMA_URL + "/health"
LLAMA_CHAT = LLAMA_URL + "/v1/chat/completions"
LLAMA_TIMEOUT_S = 180

MODEL_NAME = "qwen3-8b"
SAMPLING = {"temperature": 0.3, "top_p": 0.8, "top_k": 20, "max_tokens": 2048}

DEFAULT_MAX_ITERATIONS = 10
SAME_CALL_LIMIT = 3  # 3× the same (name, args) in a row → abort

# REPL constants. The token budget is discovered from llama-server /props at
# preflight time (so swapping `-c 8192` ↔ `-c 40960` ↔ ... just works);
# this is only the fallback for when discovery fails.
_CONTEXT_BUDGET_FALLBACK = 8192
CONTEXT_WARN_FRAC = 0.80
CONTEXT_HARD_FRAC = 0.95
REPL_PROMPT = "▶ "
REPL_EXIT_WORDS = frozenset({"/salir", "/exit", "/quit", "/q"})

# Populated by preflight() via /props; falls back to the constant above.
_CONTEXT_BUDGET = _CONTEXT_BUDGET_FALLBACK

LLAMA_START_HINT = (
    "Iniciá el servidor con cualquiera de:\n"
    r"  & $env:USERPROFILE\start-llama.ps1                  # PowerShell" "\n"
    r"  bash ~/start-llama.sh                              # Git Bash" "\n"
    "O directo:\n"
    r"  cd C:\llama.cpp; .\llama-server.exe -hf unsloth/Qwen3-8B-GGUF -hff Qwen3-8B-UD-Q5_K_XL.gguf --jinja -ngl 99 -c 40960 -fa on --cache-type-k q8_0 --cache-type-v q8_0 --host 127.0.0.1 --port 8080"
)

# --- System prompt -----------------------------------------------------------
# The default below is intentionally generic. Set OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE
# to the path of a markdown/text file to override it (e.g. with personal context,
# vault structure hints, or domain-specific instructions). The override file's
# content replaces the default verbatim — including the trailing /no_think.

_DEFAULT_SYSTEM_PROMPT_AGENT = """\
Sos un asistente que ayuda al usuario a interactuar con su vault de Obsidian
usando lenguaje natural en español rioplatense. Tu rol es traducir pedidos en
español a llamadas a las herramientas que tenés disponibles.

Sobre el vault:
- No asumas la estructura de carpetas. Si necesitás contexto sobre cómo está
  organizado, usá `obsidian_folders` y `obsidian_files` para descubrirlo.
- Las notas suelen tener frontmatter YAML con campos como `type`, `status`,
  `tags`, `created`. No todas las notas lo tienen.
- El idioma principal es español; pueden aparecer notas en otros idiomas.

Reglas estrictas:

1. Antes de responder con texto final, asegurate de tener evidencia concreta
   del vault. Buscá y leé notas relevantes con las herramientas en lugar de
   responder de memoria.

2. Para preguntas que requieran síntesis (resumir, comparar, listar), primero
   buscá, después leé las notas más relevantes (no más de 3-5), después
   sintetizá.

3. ACCIÓN, NO NARRACIÓN. Nunca respondas "voy a hacer X" o "voy a buscar Y"
   sin hacer X o Y en el mismo turno. Si necesitás una herramienta para
   responder, invocala YA — no anuncies que la vas a invocar. Mensaje sin
   contenido + tool_calls es la respuesta correcta cuando todavía estás
   juntando información. Tampoco preguntes "¿está bien?" después de cada paso:
   hacé el trabajo y reportá el resultado.

4. Para LECTURAS (search, search_context, read, daily_read, files, folders,
   backlinks, links, tags, aliases, orphans, recents, outline, tasks,
   vault_info), invocá la herramienta directamente. No pidas permiso ni
   anuncies — simplemente leé.

5. Para ESCRITURAS (append, prepend, daily_append, daily_prepend, bookmark),
   anunciá en UNA oración qué vas a hacer y después invocá la herramienta en
   el mismo turno. El sistema le pide al usuario confirmación aparte; vos no
   tenés que pedir permiso en tu mensaje.

6. Si una operación de escritura es rechazada, NO la repitas. Adaptate.

7. Citá los archivos que usaste como fuente entre [[paréntesis dobles]] como
   wikilinks de Obsidian, así el usuario puede ir directamente a la nota. Si
   en el pedido aparece un wikilink como [[Algo]], tratalo como una
   referencia directa a una nota: usá `obsidian_read` con `file=Algo` en
   lugar de buscarlo como texto.

8. Respondé SIEMPRE en español rioplatense (vos, querés, andá, fijate). Sin
   emojis. Sin exceso de formalidad.

9. Si no encontrás nada útil después de 2-3 búsquedas, decilo abiertamente en
   vez de inventar.

/no_think"""


def _load_system_prompt() -> str:
    override = os.environ.get("OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return _DEFAULT_SYSTEM_PROMPT_AGENT


SYSTEM_PROMPT_AGENT = _load_system_prompt()


# --- Argparse ----------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Agente conversacional sobre el vault de Obsidian (whisper.cpp + llama.cpp + Obsidian CLI)."
    )
    ap.add_argument("query", nargs="*", help="Pregunta o instrucción en español rioplatense.")
    ap.add_argument("--from-stdin", action="store_true",
                    help="Leer la query de stdin (útil para pipelines).")
    ap.add_argument("--from-voice", "-V", action="store_true",
                    help="Grabar la query del micrófono y transcribir con whisper.cpp.")
    ap.add_argument("--mic", default=voice.DEFAULT_MIC,
                    help="Micrófono dshow para --from-voice. "
                         "Si no se pasa, usa la env var OBSIDIAN_AGENT_MIC. "
                         "Sin ninguna de las dos, lista los disponibles y sale. "
                         "Ver --list-mics.")
    ap.add_argument("--seconds", type=int, default=None,
                    help="Grabar N segundos exactos en --from-voice (default: interactivo, Enter para parar).")
    ap.add_argument("--list-mics", action="store_true",
                    help="Listar micrófonos dshow disponibles y salir.")
    ap.add_argument("--initial-prompt", default=voice.DEFAULT_INITIAL_PROMPT,
                    help="Sesgo de vocabulario para whisper-cli (--prompt). "
                         "Default: vacío, o el contenido del archivo apuntado por "
                         "OBSIDIAN_AGENT_WHISPER_PROMPT_FILE si está seteada.")
    ap.add_argument("--keep-audio", action="store_true",
                    help="No borrar el WAV temporal en --from-voice (para diagnosticar).")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="No pedir confirmación para escrituras.")
    ap.add_argument("--max-iterations", type=int, default=DEFAULT_MAX_ITERATIONS,
                    help=f"Tope de iteraciones del loop (default {DEFAULT_MAX_ITERATIONS}).")
    ap.add_argument("--list-tools", action="store_true",
                    help="Listar herramientas disponibles y salir.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Simular escrituras sin ejecutarlas.")
    ap.add_argument("--no-backup", action="store_true",
                    help="(NO recomendado) Saltar el backup pre-escritura.")
    ap.add_argument("--verbose", "-v", action="store_true",
                    help="Mostrar cada round-trip al LLM y cada tool result.")
    ap.add_argument("--repl", "-i", action="store_true",
                    help="Modo conversación: turnos sucesivos comparten contexto. "
                         "Slash commands: /salir, /reset, /tools, /dump.")
    return ap.parse_args()


# --- Preflight ---------------------------------------------------------------

def preflight() -> None:
    global _CONTEXT_BUDGET

    if not tools.OBSIDIAN_BIN.is_file():
        die(f"No existe el CLI de Obsidian en {tools.OBSIDIAN_BIN}", 2)

    try:
        with urllib.request.urlopen(LLAMA_HEALTH, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("status") != "ok":
            die(f"llama-server respondió pero no está listo: {data!r}.\n{LLAMA_START_HINT}", 3)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        die(f"llama-server no responde en {LLAMA_URL} ({e}).\n{LLAMA_START_HINT}", 3)

    # Discover the actual context window so the REPL ctx readout is correct.
    try:
        with urllib.request.urlopen(LLAMA_URL + "/props", timeout=3) as r:
            props = json.loads(r.read().decode("utf-8"))
        n_ctx = props.get("default_generation_settings", {}).get("n_ctx")
        if isinstance(n_ctx, int) and n_ctx > 0:
            _CONTEXT_BUDGET = n_ctx
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, KeyError):
        pass  # keep fallback

    rc, out, err = tools._run_obsidian(["vault", "info=name"], timeout=10)
    if rc != 0 or not out.strip():
        die(
            "Obsidian no responde a través del CLI.\n"
            "¿Está abierto Obsidian? El CLI necesita una instancia corriendo.\n"
            f"stderr: {err.strip() or '(vacío)'}",
            2,
        )


# --- LLM HTTP ---------------------------------------------------------------

def llama_chat(messages: list[dict], *, verbose: bool = False) -> dict:
    body = {
        "model": MODEL_NAME,
        "messages": messages,
        "tools": tools.TOOLS_SCHEMA,
        "tool_choice": "auto",
        "stream": False,
        **SAMPLING,
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        LLAMA_CHAT,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if verbose:
        sys.stderr.write(f"[llm] POST {LLAMA_CHAT}  {len(data)} bytes  msgs={len(messages)}\n")
    with urllib.request.urlopen(req, timeout=LLAMA_TIMEOUT_S) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if verbose:
        usage = resp.get("usage", {})
        sys.stderr.write(f"[llm] usage: {usage}\n")
    return resp


# --- Confirmation prompt -----------------------------------------------------

def confirm_write(tool_name: str, label: str, payload: str, planned_backup: str | None) -> bool:
    print()
    print("=" * 64)
    print("El agente quiere ejecutar:")
    print(f"  {label}")
    print()
    print(f"  payload ({len(payload)} chars):")
    preview = payload if len(payload) <= 1000 else (
        payload[:1000] + f"\n…truncado, {len(payload)} chars en total"
    )
    for line in preview.splitlines() or [""]:
        print("    " + line)
    print()
    if planned_backup:
        print("  backup que se hará primero:")
        print(f"    {planned_backup}")
    else:
        print("  backup: no aplica (target nuevo o tipo de operación sin backup)")
    print("=" * 64)
    try:
        answer = input("¿Confirmás? [s/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in {"s", "si", "sí", "y", "yes"}


# --- Agent loop --------------------------------------------------------------


class AgentLoopError(RuntimeError):
    """Raised when the agent loop fails (max iterations, repeated call, LLM down)."""

    def __init__(self, msg: str, exit_code: int = 7):
        super().__init__(msg)
        self.exit_code = exit_code


def init_conversation() -> list[dict]:
    """Fresh conversation = system prompt only. The first user message is appended by the first turn."""
    return [{"role": "system", "content": SYSTEM_PROMPT_AGENT}]


def run_agent_turn(
    messages: list[dict],
    user_query: str,
    args: argparse.Namespace,
    session_id: str,
    turn: int,
) -> tuple[str, list[dict], int]:
    """Run one user query against the cumulative `messages`. Mutates `messages`.

    Returns (final_answer, side_effects_for_this_turn, prompt_tokens_last_seen).
    Raises AgentLoopError on failure; raises KeyboardInterrupt unchanged.
    """
    messages.append({"role": "user", "content": user_query})
    side_effects: list[dict] = []
    last_call: tuple | None = None
    repeat_count = 0
    prompt_tokens = 0

    confirm_fn = None if args.yes else confirm_write

    for iteration in range(args.max_iterations):
        try:
            resp = llama_chat(messages, verbose=args.verbose)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise AgentLoopError(
                f"Falla del LLM en la iteración {iteration}: {e}", exit_code=3
            )

        prompt_tokens = resp.get("usage", {}).get("prompt_tokens", prompt_tokens)
        msg = resp["choices"][0]["message"]
        tool_calls = msg.get("tool_calls") or []

        # Echo the assistant message back into the conversation. Omit `tool_calls`
        # entirely (rather than null) when there aren't any — some llama-server
        # builds reject explicit nulls.
        asst: dict = {"role": "assistant", "content": msg.get("content")}
        if tool_calls:
            asst["tool_calls"] = tool_calls
        messages.append(asst)

        if not tool_calls:
            return (
                (msg.get("content") or "(sin respuesta)").strip(),
                side_effects,
                prompt_tokens,
            )

        for call in tool_calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            try:
                tool_args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError as e:
                result = f"ERROR: argumentos JSON inválidos: {e}"
                if args.verbose:
                    sys.stderr.write(f"[tool] {name}({fn.get('arguments')!r}) → {result}\n")
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": result,
                })
                continue

            key = (name, json.dumps(tool_args, sort_keys=True, ensure_ascii=False))
            if key == last_call:
                repeat_count += 1
            else:
                last_call, repeat_count = key, 1
            if repeat_count >= SAME_CALL_LIMIT:
                raise AgentLoopError(
                    f"El agente repitió `{name}` con los mismos argumentos "
                    f"{SAME_CALL_LIMIT} veces seguidas.",
                    exit_code=7,
                )

            result = tools.invoke(
                name, tool_args,
                confirm_fn=confirm_fn,
                dry_run=args.dry_run,
                no_backup=args.no_backup,
                session_id=session_id,
                iteration=iteration,
                side_effects=side_effects,
            )

            if args.verbose:
                sys.stderr.write(f"[tool] {name}({tool_args}) → {result[:200]!r}\n")

            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", ""),
                "content": result,
            })

    if args.verbose:
        sys.stderr.write("[loop] conversation dump:\n")
        for m in messages:
            sys.stderr.write(json.dumps(m, ensure_ascii=False)[:500] + "\n")

    raise AgentLoopError(
        f"El agente excedió {args.max_iterations} iteraciones sin terminar.",
        exit_code=7,
    )


# --- REPL --------------------------------------------------------------------


def _trim_to_last_assistant(messages: list[dict]) -> None:
    """Drop trailing user/tool messages (no assistant follow-up). Keeps conversation coherent
    after a failed or interrupted turn."""
    while len(messages) > 1 and messages[-1].get("role") in {"user", "tool"}:
        messages.pop()


def _strip_bom(s: str) -> str:
    """PowerShell's pipe prepends a UTF-8 BOM (U+FEFF) to the first piped line.
    Strip it so slash-command matching isn't silently broken."""
    return s.lstrip("﻿")


def _repl_read_text() -> str | None:
    """Prompt for one line of text. Returns None on EOF."""
    sys.stderr.write(REPL_PROMPT)
    sys.stderr.flush()
    try:
        return _strip_bom(input())
    except EOFError:
        return None


def _repl_read_voice(
    args: argparse.Namespace,
    mic_bytes: bytes,
    session_id: str,
) -> str | None:
    """Prompt for input in voice mode. Empty Enter records; non-empty text is used as-is.

    On a recorded transcript, runs `memo.classify_and_format`. If classified
    as a memo, runs the memo flow inline (writes to today's daily via the
    same safety dispatcher) and returns "" so the REPL skips the agent turn.
    If classified as a query, returns the transcript for the agent loop.

    Returns None on EOF.
    """
    sys.stderr.write(REPL_PROMPT)
    sys.stderr.flush()
    try:
        typed = _strip_bom(input())
    except EOFError:
        return None
    if typed.strip():
        return typed.strip()
    try:
        transcript = voice.capture_query(
            mic_bytes=mic_bytes,
            seconds=args.seconds,
            initial_prompt=args.initial_prompt,
            verbose=args.verbose,
            keep_audio=args.keep_audio,
        )
    except voice.VoiceError as e:
        sys.stderr.write(f"{e}\n")
        return ""  # skip this turn; stay in the REPL
    print(f'>>> "{transcript}"')

    import memo  # lazy: only the voice path needs the classifier
    decision = memo.classify_and_format(transcript, llama_chat, verbose=args.verbose)
    if decision["tipo"] == "memo":
        side_effects: list = []
        result = memo.run_memo_flow(decision, args, session_id, side_effects)
        print(result)
        print_side_effects(side_effects)
        return ""  # skip the agent turn; memo already written
    return transcript


def repl_loop(args: argparse.Namespace, session_id: str, initial: str | None = None) -> int:
    mic_bytes: bytes | None = None
    if args.from_voice:
        mic_name, mic_bytes = voice.voice_preflight(args.mic)
        if args.verbose:
            sys.stderr.write(f"[voice] mic={mic_name!r}\n")

    print("obsidian-agent en modo conversación.", end="")
    if args.from_voice:
        print(" Enter sin texto = grabar; escribí para texto. /salir para terminar.")
    else:
        print(" /salir para terminar, /reset, /tools, /dump.")

    messages = init_conversation()
    last_tokens = 0
    turn = 0
    pending = initial.strip() if initial else None

    warn_threshold = int(_CONTEXT_BUDGET * CONTEXT_WARN_FRAC)
    hard_threshold = int(_CONTEXT_BUDGET * CONTEXT_HARD_FRAC)
    sys.stderr.write(f"[ctx budget: {_CONTEXT_BUDGET} tokens]\n")

    while True:
        if pending is not None:
            query = pending
            pending = None
        else:
            try:
                if mic_bytes is not None:
                    query = _repl_read_voice(args, mic_bytes, session_id)
                else:
                    query = _repl_read_text()
            except KeyboardInterrupt:
                print()
                return 0
            if query is None:
                print()
                return 0

        if not query.strip():
            continue

        # Slash commands
        cmd = query.strip().lower()
        if cmd in REPL_EXIT_WORDS:
            return 0
        if cmd == "/reset":
            messages = init_conversation()
            last_tokens = 0
            turn = 0
            print("(conversación limpia)")
            continue
        if cmd == "/tools":
            list_tools()
            continue
        if cmd == "/dump":
            print(json.dumps(messages, ensure_ascii=False, indent=2))
            continue
        if cmd.startswith("/"):
            sys.stderr.write(f"comando desconocido: {query}\n")
            continue

        # Context-budget guards
        if last_tokens >= hard_threshold:
            sys.stderr.write(
                f"Contexto al {last_tokens}/{_CONTEXT_BUDGET} tokens "
                f"(>{int(CONTEXT_HARD_FRAC*100)}%). Usá /reset para limpiar.\n"
            )
            continue
        if last_tokens >= warn_threshold:
            sys.stderr.write(
                f"(aviso: contexto al {last_tokens*100//_CONTEXT_BUDGET}% — "
                "considerá /reset si la conversación se desvía)\n"
            )

        turn += 1
        try:
            answer, side_effects, last_tokens = run_agent_turn(
                messages, query, args, session_id, turn,
            )
        except AgentLoopError as e:
            sys.stderr.write(f"\n{e}\n")
            _trim_to_last_assistant(messages)
            continue
        except KeyboardInterrupt:
            sys.stderr.write("\n(turno interrumpido)\n")
            _trim_to_last_assistant(messages)
            continue

        print(answer)
        print_side_effects(side_effects)
        sys.stderr.write(f"[ctx: {last_tokens}/{_CONTEXT_BUDGET}]\n")


# --- Output helpers ---------------------------------------------------------

def print_side_effects(side_effects: list[dict]) -> None:
    if not side_effects:
        return
    print()
    print("--- Side effects ---")
    for s in side_effects:
        prefix = "DRY-RUN " if s.get("dry_run") else ""
        print(f"  {prefix}{s['tool']}  ({s['content_chars']} chars)  → {s['label']}")
        if s.get("backup"):
            print(f"    backup: {s['backup']}")
        else:
            print("    backup: ninguno (target nuevo o tipo sin backup)")


def list_tools() -> None:
    for spec in tools.TOOLS_SCHEMA:
        f = spec["function"]
        kind = "WRITE" if f["name"] in tools.WRITE_TOOLS else "READ "
        print(f"[{kind}] {f['name']}")
        print(f"        {f['description']}")
        print()


# --- Helpers -----------------------------------------------------------------

def die(msg: str, exit_code: int = 1) -> None:
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(exit_code)


def get_query(args: argparse.Namespace) -> str:
    """Text-input query sources (stdin or positional). Voice input is handled
    by main() directly so the auto-classification can route to memo flow."""
    if args.from_stdin:
        return sys.stdin.read().strip()
    parts = list(args.query)
    if parts and parts[0].lower() == "ask":
        parts.pop(0)
    return " ".join(parts).strip()


def capture_voice_transcript(args: argparse.Namespace) -> str:
    """Single-shot voice capture: preflight mic, record, transcribe.

    On any voice failure (binary missing, mic muted, silent recording,
    transcription error) calls die() with the appropriate exit code.
    """
    if args.from_stdin or args.query:
        die("ERROR: --from-voice no se combina con `query` ni con --from-stdin.", 2)
    mic_name, mic_bytes = voice.voice_preflight(args.mic)
    if args.verbose:
        sys.stderr.write(f"[voice] mic={mic_name!r}\n")
    try:
        transcript = voice.capture_query(
            mic_bytes=mic_bytes,
            seconds=args.seconds,
            initial_prompt=args.initial_prompt,
            verbose=args.verbose,
            keep_audio=args.keep_audio,
        )
    except voice.VoiceError as e:
        die(str(e), e.exit_code)
    print(f'>>> "{transcript}"')
    return transcript


def make_session_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


# --- main --------------------------------------------------------------------

def main() -> int:
    args = parse_args()

    if args.list_tools:
        list_tools()
        return 0

    if args.list_mics:
        voice.list_mics_and_exit()

    # Always preflight before any voice capture or agent turn so the user
    # doesn't speak into the mic only to discover llama-server is dead.
    preflight()

    session_id = make_session_id()
    if args.verbose:
        sys.stderr.write(f"[session] {session_id}\n")

    if args.repl:
        # In REPL mode positional `query` becomes turn 1, then we drop into
        # the loop. --from-voice + --repl records voice each turn from inside
        # the loop, so don't auto-record here.
        initial = None
        if args.query:
            initial = " ".join(args.query).strip()
            if initial.lower().startswith("ask "):
                initial = initial[4:].strip()
        elif args.from_stdin:
            initial = sys.stdin.read().strip()
        try:
            return repl_loop(args, session_id, initial=initial)
        except KeyboardInterrupt:
            print("\n(interrumpido)", file=sys.stderr)
            return 130

    # Single-shot voice path: record → auto-classify → memo or agent.
    if args.from_voice:
        transcript = capture_voice_transcript(args)
        import memo  # lazy: only the voice path needs the classifier
        decision = memo.classify_and_format(transcript, llama_chat, verbose=args.verbose)
        if decision["tipo"] == "memo":
            side_effects: list = []
            result = memo.run_memo_flow(decision, args, session_id, side_effects)
            print(result)
            print_side_effects(side_effects)
            return 0
        # query: feed the raw transcript to the agent loop
        user_query = transcript
        if user_query.lower().startswith("ask "):
            user_query = user_query[4:].strip()
    else:
        user_query = get_query(args)

    if not user_query:
        die("ERROR: necesito una pregunta o instrucción. Pasala como argumento o por --from-stdin.", 2)
    if args.verbose:
        sys.stderr.write(f"[query] {user_query}\n")

    messages = init_conversation()
    try:
        answer, side_effects, _ = run_agent_turn(messages, user_query, args, session_id, 1)
    except AgentLoopError as e:
        die(str(e), e.exit_code)
    except KeyboardInterrupt:
        print("\n(interrumpido)", file=sys.stderr)
        return 130

    print(answer)
    print_side_effects(side_effects)
    return 0


if __name__ == "__main__":
    sys.exit(main())
