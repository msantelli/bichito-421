"""Voice-memo classification and dispatch.

After voice transcription (`voice.capture_query`), this module decides whether
the transcript is a memo (to write into today's daily note) or a query (to
send to the agent loop). For memos, it runs the format detection — PROSA or
LISTA — and writes via the same safety dispatcher used by the agent
(`tools.invoke("obsidian_daily_append", ...)`), so backup, audit log, and
confirmation all apply.

The classifier is a single LLM round-trip. On any failure (network, JSON
parse, missing fields), the caller falls back to treating the transcript as
a query and feeds it to the agent loop verbatim.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from typing import Callable

import tools

# --- System prompt -----------------------------------------------------------

SYSTEM_PROMPT_CLASSIFY_FORMAT = """\
Recibís la transcripción cruda de un mensaje hablado en español rioplatense.
Tu tarea es clasificar el input y, si es un memo, formatearlo apropiadamente.

TIPOS DE INPUT:

1. QUERY — un pedido al asistente para que busque, lea, o haga algo en el vault.
   Ejemplos:
   - "buscame mis notas sobre el proyecto X"
   - "qué hay en el diario de hoy"
   - "leeme la última nota sobre Python"
   - "encontrame qué notas tengo huérfanas"
   - cualquier imperativo dirigido al asistente: buscá, leé, decime, encontrá,
     mostrame, contame, traeme.

2. MEMO — un pensamiento, idea, observación, o lista para guardar en el diario.
   Ejemplos:
   - "hoy avancé con la sección 3 del informe"
   - "el artículo dice algo importante en la página 87 sobre el tema"
   - "tengo que comprar pan, leche y café"
   - "primero terminar el reporte, segundo leer el paper pendiente, tercero mandar el mail"
   - "decisión: usar SQLite en lugar de un archivo plano"

REGLA DE DESEMPATE: en caso de duda, preferí MEMO. El usuario tiene un prompt
de confirmación antes de que se escriba al diario; si lo clasificás mal como
query, el agente no hará nada útil con un texto que no es un pedido.

FORMATO PARA MEMOS:
- "prosa": prosa libre con párrafos. Usá esto para reflexiones, observaciones,
  o memos sin estructura enumerativa clara.
- "lista": bullets en Markdown ("- "), uno por idea. Usá esto si:
  - el usuario menciona "primero", "segundo", "tercero", "item N", "punto N";
  - hay una enumeración clara separada por comas o pausas (ej. "comprar X, Y, Z");
  - es una lista de tareas, compras, decisiones, preguntas;
  - si una entrada es decisión, pregunta o TODO, prefijala con
    "Decisión: ", "Pregunta: " o "TODO: " respectivamente.

REGLAS DE LIMPIEZA (aplicar siempre al contenido del memo):
- Puntuación correcta en español (¿? ¡!).
- Capitalización de inicios de oración y nombres propios.
- Corregí errores obvios de transcripción (palabras pegadas, homófonos
  evidentes, repeticiones por dudar).
- NO resumas. NO reordenes. NO inventes contenido.
- NO agregues encabezados, títulos, ni metacomentarios.
- Conservá los términos técnicos tal como aparecen.

OUTPUT: devolvé exactamente UN objeto JSON en una sola línea, sin texto
antes ni después, sin bloques de código. Estos son los esquemas válidos:

  {"tipo": "query"}

  {"tipo": "memo", "formato": "prosa", "contenido": "<prosa limpia>"}

  {"tipo": "memo", "formato": "lista", "contenido": "- item 1\\n- item 2"}

/no_think"""


# --- Classifier --------------------------------------------------------------

_THINK_RE = re.compile(r"<think>.*?</think>\s*", flags=re.DOTALL)
_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```\s*$", flags=re.DOTALL)


def _strip_wrappers(content: str) -> str:
    """Remove <think>…</think> blocks and ```json fences if present."""
    content = _THINK_RE.sub("", content).strip()
    m = _FENCE_RE.match(content)
    if m:
        content = m.group(1).strip()
    return content


def classify_and_format(
    transcript: str,
    llama_chat_fn: Callable,
    *,
    verbose: bool = False,
) -> dict:
    """Classify the transcript and (for memos) return the formatted content.

    Returns one of:
      {"tipo": "query"}
      {"tipo": "memo", "formato": "prosa"|"lista", "contenido": "..."}

    On any failure (empty transcript, network, JSON parse error, malformed
    payload), returns {"tipo": "query"} so the caller falls back to the agent
    loop with the raw transcript.
    """
    if not transcript or not transcript.strip():
        return {"tipo": "query"}

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_CLASSIFY_FORMAT},
        {"role": "user", "content": transcript.strip()},
    ]

    try:
        resp = llama_chat_fn(messages, verbose=verbose)
        raw = (resp["choices"][0]["message"].get("content") or "").strip()
    except Exception as e:  # noqa: BLE001 — last-line defense, fall back cleanly
        sys.stderr.write(
            f"Aviso: el clasificador de voz falló ({e!r}). Tratando como query.\n"
        )
        return {"tipo": "query"}

    cleaned = _strip_wrappers(raw)
    try:
        decision = json.loads(cleaned)
    except json.JSONDecodeError:
        sys.stderr.write(
            f"Aviso: el clasificador devolvió JSON inválido: {cleaned[:200]!r}. "
            "Tratando como query.\n"
        )
        return {"tipo": "query"}

    if not isinstance(decision, dict):
        return {"tipo": "query"}

    tipo = decision.get("tipo")
    if tipo == "query":
        return {"tipo": "query"}
    if tipo != "memo":
        return {"tipo": "query"}

    formato = decision.get("formato")
    contenido = decision.get("contenido")
    if formato not in {"prosa", "lista"} or not isinstance(contenido, str) or not contenido.strip():
        sys.stderr.write("Aviso: memo mal formado por el clasificador. Tratando como query.\n")
        return {"tipo": "query"}

    return {"tipo": "memo", "formato": formato, "contenido": contenido.strip()}


# --- Memo flow ---------------------------------------------------------------

DEFAULT_HEADER_FMT = "## {hhmm} — Memo de voz"


def build_memo_block(decision: dict, header_fmt: str = DEFAULT_HEADER_FMT) -> str:
    """Wrap the formatted memo content in a timestamp header block.

    Format: leading newline (so consecutive memos in one day separate
    cleanly), then `## HH:MM — Memo de voz`, then a blank line, then the
    body, then a trailing newline.
    """
    hhmm = datetime.now().strftime("%H:%M")
    header = header_fmt.format(hhmm=hhmm)
    body = decision["contenido"].strip()
    return f"\n{header}\n\n{body}\n"


def run_memo_flow(
    decision: dict,
    args,
    session_id: str,
    side_effects: list[dict],
) -> str:
    """Build the memo block and dispatch to obsidian_daily_append via tools.invoke.

    Memos skip the confirmation prompt unconditionally — the operation is
    additive to today's daily note (existing content can't be lost), every
    write is preceded by a backup snapshot, and the audit log records each
    one. The agent loop's writes (which can target arbitrary notes) keep
    their confirmation unless `--yes`.

    Returns the result string from the dispatcher (success or error). The
    caller is responsible for printing it and the side-effects summary.
    """
    block = build_memo_block(decision)
    if not block.strip():
        return "Memo vacío, no se escribió nada."
    return tools.invoke(
        "obsidian_daily_append",
        {"content": block},
        confirm_fn=None,  # memos never prompt; backup + audit log are the safety net
        dry_run=args.dry_run,
        no_backup=args.no_backup,
        session_id=session_id,
        iteration=0,
        side_effects=side_effects,
    )
