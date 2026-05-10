"""Obsidian CLI wrappers, schemas, and the safety dispatcher for obsidian-agent.

Reads run freely. Writes go through whitelist + path sandbox + size cap +
backup-before-write + confirmation + audit log. Subcommands in
FORBIDDEN_SUBCOMMANDS cannot be invoked even by internal code paths.

The single entry point used by obsidian_agent.py is `invoke()`.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable

# --- Paths and constants -----------------------------------------------------

OBSIDIAN_BIN = Path(os.environ.get(
    "OBSIDIAN_AGENT_OBSIDIAN_BIN",
    r"C:\Program Files\Obsidian\obsidian.com",
))

APP_DATA = Path(
    os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
) / "obsidian-agent"
LOG_FILE = APP_DATA / "log.jsonl"
BACKUP_ROOT = APP_DATA / "backups"

MAX_TOOL_RESULT_CHARS = 6000
MAX_WRITE_CHARS = 10_000
SUBPROCESS_TIMEOUT_S = 60  # search on a 3k-file vault can take ~40s

# Subcommands that must never be invoked, even internally. The dispatcher and
# `_run_obsidian` both check this set.
FORBIDDEN_SUBCOMMANDS = frozenset({
    "delete", "move", "rename", "create", "command", "eval",
    "property:set", "property:remove",
    "task",
    "template:insert",
    "history:restore", "sync:restore",
    "plugin:install", "plugin:uninstall",
    "plugin:enable", "plugin:disable", "plugin:reload",
    "theme:install", "theme:uninstall", "theme:set",
    "snippet:enable", "snippet:disable",
    "restart", "reload",
    "sync",
    "plugins:restrict",
    "devtools",
})

# Top-level vault folders that write tools refuse to touch.
FORBIDDEN_WRITE_PREFIXES = (".obsidian/", ".trash/", "_attachments/", "_templates/")


# --- Helpers -----------------------------------------------------------------

class ToolArgError(ValueError):
    """The LLM produced malformed tool arguments. Reported back as a tool error."""


def _escape_for_obsidian(content: str) -> str:
    """Encode \\n as the two characters \\ + n for the Obsidian CLI's content= parser."""
    return content.replace("\\", "\\\\").replace("\n", "\\n")


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...truncated, original {len(text)} chars"


def _require(
    args: dict,
    allowed: set[str],
    *,
    required: set[str] = frozenset(),
    one_of: list[set[str]] | None = None,
) -> None:
    extras = set(args) - allowed
    if extras:
        raise ToolArgError(f"argumentos no reconocidos: {sorted(extras)}")
    missing = required - set(args)
    if missing:
        raise ToolArgError(f"faltan argumentos: {sorted(missing)}")
    for group in one_of or ():
        if not (group & set(args)):
            raise ToolArgError(f"falta uno de: {sorted(group)}")


def _safe_path(value: str, *, for_write: bool = False) -> str:
    """Validate a vault-relative path. Returns the normalized form."""
    if not isinstance(value, str) or not value.strip():
        raise ToolArgError("path vacío")
    v = value.strip().replace("\\", "/")
    if v.startswith("/") or (len(v) >= 2 and v[1] == ":"):
        raise ToolArgError(f"ruta absoluta no permitida: {value!r}")
    parts = [p for p in v.split("/") if p]
    if any(p == ".." for p in parts):
        raise ToolArgError(f"`..` no permitido en la ruta: {value!r}")
    normalized = "/".join(parts)
    if for_write:
        low = normalized.lower()
        for bad in FORBIDDEN_WRITE_PREFIXES:
            if low.startswith(bad):
                raise ToolArgError(
                    f"escritura bloqueada en `{bad}` (carpeta protegida)"
                )
    return normalized


def _safe_file_name(value: str) -> str:
    """Validate a file-as-name selector — must not contain path separators."""
    if not isinstance(value, str) or not value.strip():
        raise ToolArgError("file vacío")
    v = value.strip()
    if "/" in v or "\\" in v or ".." in v:
        raise ToolArgError(f"file debe ser un nombre simple, no una ruta: {value!r}")
    return v


def _selector(args: dict, *, for_write: bool) -> str:
    """Build the path=/file= argument from args, with appropriate validation."""
    if "path" in args:
        return "path=" + _safe_path(args["path"], for_write=for_write)
    return "file=" + _safe_file_name(args["file"])


def _check_content_size(content: str) -> None:
    if not isinstance(content, str):
        raise ToolArgError("content debe ser string")
    if len(content) > MAX_WRITE_CHARS:
        raise ToolArgError(
            f"content excede el tope de {MAX_WRITE_CHARS} chars "
            f"({len(content)}). Acortá o partilo en varias llamadas."
        )


# --- Subprocess + audit ------------------------------------------------------

def _run_obsidian(argv: list[str], *, timeout: int = SUBPROCESS_TIMEOUT_S) -> tuple[int, str, str]:
    """Single subprocess entry to the Obsidian CLI. Final guard against forbidden subcommands."""
    if not argv:
        raise RuntimeError("argv vacío")
    sub = argv[0]
    if sub in FORBIDDEN_SUBCOMMANDS or sub.split(":", 1)[0] == "dev":
        raise RuntimeError(f"subcomando bloqueado: {sub!r}")
    proc = subprocess.run(
        [str(OBSIDIAN_BIN), *argv],
        stdin=subprocess.DEVNULL,  # don't let the child slurp our stdin (REPL pipes)
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _ensure_dirs() -> None:
    APP_DATA.mkdir(parents=True, exist_ok=True)
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)


def _audit(record: dict) -> None:
    _ensure_dirs()
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), **record}
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass  # never let logging break the agent


def _backup_target(label: str, payload_for_hash: str) -> Path:
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    hhmmss = now.strftime("%H%M%S")
    h = hashlib.sha256((label + "|" + payload_for_hash).encode("utf-8")).hexdigest()[:8]
    folder = BACKUP_ROOT / today
    return folder / f"{hhmmss}-{h}.md"


def _do_backup(backup_argv: list[str], target: Path) -> Path | None:
    """Read the current content of the target via the CLI and stash it.

    Returns the backup path on success, or None if the target is unreadable
    (commonly: the file does not exist yet).
    """
    rc, out, _ = _run_obsidian(backup_argv)
    if rc != 0:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(out, encoding="utf-8")
    return target


# --- Tier 1: read tool implementations --------------------------------------

def _tool_search(args: dict) -> str:
    _require(args, allowed={"query", "path", "limit", "case"}, required={"query"})
    argv = ["search", f"query={args['query']}", "format=json"]
    if "path" in args:
        argv.append("path=" + _safe_path(args["path"]))
    if "limit" in args:
        argv.append(f"limit={int(args['limit'])}")
    if args.get("case"):
        argv.append("case")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: search falló: {err.strip() or 'sin stderr'}"


def _tool_search_context(args: dict) -> str:
    _require(args, allowed={"query", "path", "limit", "case"}, required={"query"})
    argv = ["search:context", f"query={args['query']}", "format=json"]
    if "path" in args:
        argv.append("path=" + _safe_path(args["path"]))
    if "limit" in args:
        argv.append(f"limit={int(args['limit'])}")
    if args.get("case"):
        argv.append("case")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: search:context falló: {err.strip() or 'sin stderr'}"


def _tool_read(args: dict) -> str:
    _require(args, allowed={"file", "path"}, one_of=[{"file", "path"}])
    argv = ["read", _selector(args, for_write=False)]
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: read falló: {err.strip() or 'sin stderr'}"


def _tool_daily_read(args: dict) -> str:
    _require(args, allowed=set())
    rc, out, err = _run_obsidian(["daily:read"])
    return out if rc == 0 else f"ERROR: daily:read falló: {err.strip() or 'sin stderr'}"


def _tool_files(args: dict) -> str:
    _require(args, allowed={"folder", "ext", "total"})
    argv = ["files"]
    if "folder" in args:
        argv.append("folder=" + _safe_path(args["folder"]))
    if "ext" in args:
        argv.append(f"ext={args['ext']}")
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: files falló: {err.strip() or 'sin stderr'}"


def _tool_folders(args: dict) -> str:
    _require(args, allowed={"folder", "total"})
    argv = ["folders"]
    if "folder" in args:
        argv.append("folder=" + _safe_path(args["folder"]))
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: folders falló: {err.strip() or 'sin stderr'}"


def _tool_backlinks(args: dict) -> str:
    _require(args, allowed={"file", "path", "counts", "total"}, one_of=[{"file", "path"}])
    argv = ["backlinks", _selector(args, for_write=False), "format=json"]
    if args.get("counts"):
        argv.append("counts")
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: backlinks falló: {err.strip() or 'sin stderr'}"


def _tool_links(args: dict) -> str:
    _require(args, allowed={"file", "path", "total"}, one_of=[{"file", "path"}])
    argv = ["links", _selector(args, for_write=False)]
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: links falló: {err.strip() or 'sin stderr'}"


def _tool_tags(args: dict) -> str:
    _require(args, allowed={"file", "path", "counts", "total"})
    argv = ["tags", "format=json"]
    if "path" in args:
        argv.append("path=" + _safe_path(args["path"]))
    elif "file" in args:
        argv.append("file=" + _safe_file_name(args["file"]))
    if args.get("counts"):
        argv.append("counts")
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: tags falló: {err.strip() or 'sin stderr'}"


def _tool_aliases(args: dict) -> str:
    _require(args, allowed={"file", "path"})
    argv = ["aliases", "verbose"]
    if "path" in args:
        argv.append("path=" + _safe_path(args["path"]))
    elif "file" in args:
        argv.append("file=" + _safe_file_name(args["file"]))
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: aliases falló: {err.strip() or 'sin stderr'}"


def _tool_orphans(args: dict) -> str:
    _require(args, allowed={"all", "total"})
    argv = ["orphans"]
    if args.get("all"):
        argv.append("all")
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: orphans falló: {err.strip() or 'sin stderr'}"


def _tool_recents(args: dict) -> str:
    _require(args, allowed={"total"})
    argv = ["recents"]
    if args.get("total"):
        argv.append("total")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: recents falló: {err.strip() or 'sin stderr'}"


def _tool_outline(args: dict) -> str:
    _require(args, allowed={"file", "path"}, one_of=[{"file", "path"}])
    argv = ["outline", _selector(args, for_write=False), "format=md"]
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: outline falló: {err.strip() or 'sin stderr'}"


def _tool_tasks(args: dict) -> str:
    _require(args, allowed={"file", "path", "done", "todo"})
    argv = ["tasks", "format=json"]
    if "path" in args:
        argv.append("path=" + _safe_path(args["path"]))
    elif "file" in args:
        argv.append("file=" + _safe_file_name(args["file"]))
    if args.get("done"):
        argv.append("done")
    if args.get("todo"):
        argv.append("todo")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: tasks falló: {err.strip() or 'sin stderr'}"


def _tool_vault_info(args: dict) -> str:
    _require(args, allowed={"info"})
    argv = ["vault"]
    if "info" in args:
        argv.append(f"info={args['info']}")
    rc, out, err = _run_obsidian(argv)
    return out if rc == 0 else f"ERROR: vault falló: {err.strip() or 'sin stderr'}"


READ_TOOLS: dict[str, Callable[[dict], str]] = {
    "obsidian_search":         _tool_search,
    "obsidian_search_context": _tool_search_context,
    "obsidian_read":           _tool_read,
    "obsidian_daily_read":     _tool_daily_read,
    "obsidian_files":          _tool_files,
    "obsidian_folders":        _tool_folders,
    "obsidian_backlinks":      _tool_backlinks,
    "obsidian_links":          _tool_links,
    "obsidian_tags":           _tool_tags,
    "obsidian_aliases":        _tool_aliases,
    "obsidian_orphans":        _tool_orphans,
    "obsidian_recents":        _tool_recents,
    "obsidian_outline":        _tool_outline,
    "obsidian_tasks":          _tool_tasks,
    "obsidian_vault_info":     _tool_vault_info,
}


# --- Tier 2: write tool plans -----------------------------------------------
# A "plan" is the validated, sandboxed set of argv pieces a write tool needs.
# The dispatcher runs the plan with confirmation + backup + audit.

def _plan_append(args: dict) -> dict:
    _require(args, allowed={"file", "path", "content"},
             required={"content"}, one_of=[{"file", "path"}])
    _check_content_size(args["content"])
    selector = _selector(args, for_write=True)
    return {
        "label":        f"obsidian_append → {selector}",
        "payload":      args["content"],
        "backup_argv":  ["read", selector],
        "execute_argv": ["append", selector,
                         "content=" + _escape_for_obsidian(args["content"])],
    }


def _plan_prepend(args: dict) -> dict:
    _require(args, allowed={"file", "path", "content"},
             required={"content"}, one_of=[{"file", "path"}])
    _check_content_size(args["content"])
    selector = _selector(args, for_write=True)
    return {
        "label":        f"obsidian_prepend → {selector}",
        "payload":      args["content"],
        "backup_argv":  ["read", selector],
        "execute_argv": ["prepend", selector,
                         "content=" + _escape_for_obsidian(args["content"])],
    }


def _plan_daily_append(args: dict) -> dict:
    _require(args, allowed={"content"}, required={"content"})
    _check_content_size(args["content"])
    return {
        "label":        "obsidian_daily_append → daily note",
        "payload":      args["content"],
        "backup_argv":  ["daily:read"],
        "execute_argv": ["daily:append",
                         "content=" + _escape_for_obsidian(args["content"])],
    }


def _plan_daily_prepend(args: dict) -> dict:
    _require(args, allowed={"content"}, required={"content"})
    _check_content_size(args["content"])
    return {
        "label":        "obsidian_daily_prepend → daily note",
        "payload":      args["content"],
        "backup_argv":  ["daily:read"],
        "execute_argv": ["daily:prepend",
                         "content=" + _escape_for_obsidian(args["content"])],
    }


def _plan_bookmark(args: dict) -> dict:
    _require(args, allowed={"path", "title"}, required={"path", "title"})
    p = _safe_path(args["path"])
    title = args["title"]
    if not isinstance(title, str) or not title.strip():
        raise ToolArgError("title vacío")
    return {
        "label":        f"obsidian_bookmark → {p}",
        "payload":      title,
        "backup_argv":  None,  # bookmarks don't touch note content
        "execute_argv": ["bookmark", f"file={p}", f"title={title}"],
    }


WRITE_PLANNERS: dict[str, Callable[[dict], dict]] = {
    "obsidian_append":         _plan_append,
    "obsidian_prepend":        _plan_prepend,
    "obsidian_daily_append":   _plan_daily_append,
    "obsidian_daily_prepend":  _plan_daily_prepend,
    "obsidian_bookmark":       _plan_bookmark,
}

WRITE_TOOLS = frozenset(WRITE_PLANNERS)
ALL_TOOLS = frozenset(READ_TOOLS) | WRITE_TOOLS


# --- OpenAI-format schemas (Spanish descriptions) ---------------------------

TOOLS_SCHEMA: list[dict] = [
    {"type": "function", "function": {
        "name": "obsidian_search",
        "description": (
            "Búsqueda full-text en el vault. Devuelve una lista JSON de archivos "
            "que contienen el texto. Usá `obsidian_search_context` si querés ver "
            "las líneas con contexto en lugar de solo nombres."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Texto a buscar."},
                "path":  {"type": "string", "description": "Carpeta para limitar la búsqueda (relativa al vault)."},
                "limit": {"type": "integer", "description": "Máximo de archivos a devolver."},
            },
            "required": ["query"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_search_context",
        "description": (
            "Igual que `obsidian_search` pero devuelve las líneas que matchean con "
            "contexto. Preferí esta cuando quieras leer pasajes, no solo identificar archivos."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Texto a buscar."},
                "path":  {"type": "string", "description": "Carpeta para limitar la búsqueda."},
                "limit": {"type": "integer", "description": "Máximo de archivos a devolver."},
            },
            "required": ["query"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_read",
        "description": (
            "Leé el contenido completo de una nota. Usá `path=` para una ruta exacta "
            "(ej. `tesis/seccion-3.md`) o `file=` para resolver por nombre tipo wikilink."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Ruta exacta relativa al vault."},
                "file": {"type": "string", "description": "Nombre de archivo (estilo wikilink)."},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_daily_read",
        "description": "Leé la nota diaria de hoy.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "obsidian_files",
        "description": "Listá archivos en el vault, opcionalmente filtrados por carpeta o extensión.",
        "parameters": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Carpeta (relativa al vault)."},
                "ext":    {"type": "string", "description": "Extensión, ej. `md`."},
                "total":  {"type": "boolean", "description": "Devolver solo el total."},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_folders",
        "description": "Listá las carpetas del vault, opcionalmente bajo una carpeta padre.",
        "parameters": {
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Carpeta padre."},
                "total":  {"type": "boolean", "description": "Devolver solo el total."},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_backlinks",
        "description": "Notas que linkean a un archivo dado. JSON con counts.",
        "parameters": {
            "type": "object",
            "properties": {
                "path":   {"type": "string", "description": "Ruta exacta."},
                "file":   {"type": "string", "description": "Nombre tipo wikilink."},
                "counts": {"type": "boolean"},
                "total":  {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_links",
        "description": "Links salientes desde un archivo dado.",
        "parameters": {
            "type": "object",
            "properties": {
                "path":  {"type": "string"},
                "file":  {"type": "string"},
                "total": {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_tags",
        "description": (
            "Listá tags del vault (o de un archivo si pasás `path`/`file`). JSON."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path":   {"type": "string"},
                "file":   {"type": "string"},
                "counts": {"type": "boolean"},
                "total":  {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_aliases",
        "description": "Listá aliases en el vault (o en un archivo).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "file": {"type": "string"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_orphans",
        "description": "Notas sin backlinks. No acepta filtro por carpeta — el output es global.",
        "parameters": {
            "type": "object",
            "properties": {
                "all":   {"type": "boolean", "description": "Incluir no-markdown."},
                "total": {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_recents",
        "description": "Archivos abiertos recientemente, en orden de uso.",
        "parameters": {
            "type": "object",
            "properties": {
                "total": {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_outline",
        "description": (
            "Listá los headings de una nota en formato markdown. Útil antes de leer "
            "una nota larga para saber qué sección pedir."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "file": {"type": "string"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_tasks",
        "description": "Listá tareas en el vault, en JSON. Filtros opcionales por archivo y estado.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "file": {"type": "string"},
                "done": {"type": "boolean"},
                "todo": {"type": "boolean"},
            },
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_vault_info",
        "description": "Info del vault activo.",
        "parameters": {
            "type": "object",
            "properties": {
                "info": {
                    "type": "string",
                    "enum": ["name", "path", "files", "folders", "size"],
                },
            },
        },
    }},
    # --- writes ---
    {"type": "function", "function": {
        "name": "obsidian_append",
        "description": (
            "ESCRITURA: agregá texto al final de una nota existente. El usuario "
            "confirma antes de ejecutar. Pasá `path` (preferido) o `file`, y `content`."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path":    {"type": "string"},
                "file":    {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["content"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_prepend",
        "description": (
            "ESCRITURA: agregá texto al principio de una nota existente. Confirmación previa."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path":    {"type": "string"},
                "file":    {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["content"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_daily_append",
        "description": "ESCRITURA: agregá texto al final de la nota diaria de hoy. Confirmación previa.",
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
            },
            "required": ["content"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_daily_prepend",
        "description": "ESCRITURA: agregá texto al principio de la nota diaria de hoy. Confirmación previa.",
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
            },
            "required": ["content"],
        },
    }},
    {"type": "function", "function": {
        "name": "obsidian_bookmark",
        "description": "ESCRITURA (no destructiva): agregá un bookmark a una nota existente.",
        "parameters": {
            "type": "object",
            "properties": {
                "path":  {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["path", "title"],
        },
    }},
]


# --- Dispatcher --------------------------------------------------------------

ConfirmFn = Callable[[str, str, str, "str | None"], bool]


def invoke(
    name: str,
    args: dict,
    *,
    confirm_fn: ConfirmFn | None,
    dry_run: bool,
    no_backup: bool,
    session_id: str,
    iteration: int,
    side_effects: list[dict],
) -> str:
    """Single dispatch entry. Returns the (truncated) tool result for the LLM."""
    audit: dict = {
        "session": session_id,
        "iteration": iteration,
        "tool": name,
        "args": args,
    }

    if name not in ALL_TOOLS:
        audit["error"] = "unknown_tool"
        _audit(audit)
        return _truncate("ERROR: herramienta desconocida. No la repitas.", MAX_TOOL_RESULT_CHARS)

    try:
        if name in READ_TOOLS:
            result = READ_TOOLS[name](args)
            audit["rc"] = 0 if not result.startswith("ERROR:") else 1
            audit["bytes"] = len(result)
        else:
            result = _execute_write(
                name=name,
                args=args,
                confirm_fn=confirm_fn,
                dry_run=dry_run,
                no_backup=no_backup,
                side_effects=side_effects,
                audit=audit,
            )
    except ToolArgError as e:
        result = f"ERROR: {e}"
        audit["error"] = str(e)
    except subprocess.TimeoutExpired:
        result = "ERROR: la operación excedió el timeout."
        audit["error"] = "timeout"
    except Exception as e:  # noqa: BLE001 — last-line defense
        result = f"ERROR interno: {type(e).__name__}: {e}"
        audit["error"] = repr(e)

    _audit(audit)
    return _truncate(result, MAX_TOOL_RESULT_CHARS)


def _execute_write(
    *,
    name: str,
    args: dict,
    confirm_fn: ConfirmFn | None,
    dry_run: bool,
    no_backup: bool,
    side_effects: list[dict],
    audit: dict,
) -> str:
    plan = WRITE_PLANNERS[name](args)  # may raise ToolArgError
    label = plan["label"]
    payload = plan["payload"]
    backup_argv = plan["backup_argv"]
    execute_argv = plan["execute_argv"]

    planned_backup: Path | None = None
    if backup_argv is not None and not no_backup:
        planned_backup = _backup_target(label=label, payload_for_hash=payload)

    if dry_run:
        side_effects.append({
            "tool": name, "label": label,
            "content_chars": len(payload),
            "backup": str(planned_backup) if planned_backup else None,
            "dry_run": True,
        })
        audit["dry_run"] = True
        audit["rc"] = 0
        audit["backup"] = str(planned_backup) if planned_backup else None
        return "OK (dry-run): operación registrada pero no ejecutada."

    if confirm_fn is not None:
        ok = confirm_fn(name, label, payload,
                        str(planned_backup) if planned_backup else None)
        if not ok:
            audit["rejected"] = True
            audit["rc"] = -1
            return "ERROR: el usuario rechazó la operación. No la repitas."

    actual_backup: Path | None = None
    if planned_backup is not None:
        actual_backup = _do_backup(backup_argv, planned_backup)
    audit["backup"] = str(actual_backup) if actual_backup else None

    rc, out, err = _run_obsidian(execute_argv)
    audit["rc"] = rc
    if rc != 0:
        return f"ERROR: {name} falló (rc={rc}): {err.strip() or 'sin stderr'}"

    side_effects.append({
        "tool": name, "label": label,
        "content_chars": len(payload),
        "backup": str(actual_backup) if actual_backup else None,
    })
    return f"OK: {name} ejecutado."


# --- __main__ smoke harness --------------------------------------------------

if __name__ == "__main__":
    import sys
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                pass

    print("=== smoke test (read-only) ===")
    smoke = [
        ("obsidian_vault_info", {"info": "name"}),
        ("obsidian_vault_info", {"info": "path"}),
        ("obsidian_folders",    {"total": True}),
        ("obsidian_files",      {"total": True}),
        ("obsidian_orphans",    {"total": True}),
        ("obsidian_recents",    {"total": True}),
        ("obsidian_search",     {"query": "todo", "limit": 3}),
    ]
    side_effects: list = []
    for tname, targs in smoke:
        result = invoke(
            tname, targs,
            confirm_fn=None,
            dry_run=False,
            no_backup=True,
            session_id="smoke",
            iteration=0,
            side_effects=side_effects,
        )
        print(f"\n--- {tname} {targs} ---")
        print(_truncate(result, 400))
