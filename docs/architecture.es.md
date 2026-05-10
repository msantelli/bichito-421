# Arquitectura

*[Read in English](architecture.md)*

Qué hay dónde, cómo funciona la frontera de seguridad, y qué hace falta para agregar una herramienta. Para el setup como nuevo usuario, andá a [`setup-windows.md`](setup-windows.md); para el trabajo planificado, andá a [`roadmap.es.md`](roadmap.es.md).

## Módulos

Cuatro archivos Python en la raíz del repo. Solo stdlib, Python ≥3.11.

| Archivo | Rol |
|---|---|
| `obsidian_agent.py` | Entry point del CLI, argparse, preflight, el agent loop, REPL, orquestación de voz |
| `tools.py` | Wrappers del CLI de Obsidian, JSON schemas, el dispatcher de seguridad |
| `voice.py` | Pipeline de voz opcional (`ffmpeg dshow` → `whisper.cpp`); se importa solo cuando corre `--from-voice` / `--list-mics` |
| `memo.py` | Clasificador de transcripciones de voz (memo vs query); lazy-imported en el camino de voz |

El agent loop es el patrón clásico de tool calling: POST `messages + tools` a `/v1/chat/completions`, dispatch de cada `tool_calls`, append de los resultados como mensajes `role: tool`, repetir hasta que el assistant devuelva content plano. Guardas del loop: tope de iteraciones (default 10, `--max-iterations`) y aborto si la misma `(name, args)` se repite tres veces seguidas. Ambas hard-failean con exit code 7.

## Modelo de seguridad

Tres niveles, todos enforced dentro de `tools.py`:

- **Tier 1 — lecturas** (`READ_TOOLS`): corren libres. Sin confirmación, sin backup, sin fricción de auditoría. Truncadas a `MAX_TOOL_RESULT_CHARS` (6000) antes de volver al LLM.
- **Tier 2 — escrituras** (`WRITE_PLANNERS`): todas *aditivas* — `append`, `prepend`, `daily:append`, `daily:prepend`, `bookmark`. Cada una pasa por:
  1. Validación de argumentos (`_safe_path`, `_safe_file_name`, `MAX_WRITE_CHARS = 10_000`)
  2. Confirmación del usuario (saltada con `--yes`)
  3. Backup-before-write — el contenido actual de la nota se snapshotea a `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md`
  4. Ejecución del subprocess
  5. Append al audit log en `%LOCALAPPDATA%\obsidian-agent\log.jsonl`
- **Tier 3 — prohibidos** (`FORBIDDEN_SUBCOMMANDS`): subcomandos destructivos o stateful (`delete`, `move`, `rename`, `create` con overwrite, `command`, `eval`, `property:set`, `template:insert`, todo `dev:*`, etc.). Chequeado dentro de `_run_obsidian()` — el *único* gate de subprocess — así que ni siquiera código interno puede saltearlo.

Dos invariantes estructurales que hacen difícil romper esto:

1. **`_run_obsidian()` es el único lugar que llama a `subprocess.run` con el binario de Obsidian.** Cualquier feature nueva que necesite hablar con Obsidian pasa por este gate, así que la lista de prohibidos aplica automáticamente.
2. **Las escrituras se factorizan como plans.** Las funciones `_plan_*` validan args y devuelven un `dict` con `label`, `payload`, `backup_argv`, `execute_argv`. El dispatcher `_execute_write` es lo único que ejecuta plans, así que confirmación/backup/audit no se pueden saltear agregando una herramienta de escritura nueva — solo varía la lógica de validación.

## Sandbox de paths

Dos helpers en `tools.py`:

- `_safe_path(value, for_write)` — rechaza paths absolutos, letras de drive, y segmentos `..`. Para escrituras además rechaza cualquier cosa bajo `.obsidian/`, `.trash/`, `_attachments/` o `_templates/` (`FORBIDDEN_WRITE_PREFIXES`).
- `_safe_file_name(value)` — rechaza cualquier cosa que contenga `/`, `\` o `..`. Se usa para el selector tipo wikilink `file=`.

Ambos levantan `ToolArgError`; el dispatcher lo captura y se lo manda al LLM como tool result, así puede adaptarse sin romper el loop.

## Persistencia

Vive afuera del repo, bajo `%LOCALAPPDATA%\obsidian-agent\` (la raíz se cambia con la env var `LOCALAPPDATA`):

- `log.jsonl` — un record JSONL por invocación de tool (timestamp, session id, tool, args, return code, backup path, flag de dry-run). El audit log es best-effort: que falle la escritura nunca rompe al agente.
- `backups\YYYY-MM-DD\HHMMSS-<8charhash>.md` — snapshot pre-escritura de cada nota modificada. Para revertir un append, diff entre el backup y el archivo actual y borrás el contenido agregado a mano. No hay restore automático.

## Cómo agregar una herramienta

1. Implementá la función en `tools.py`. Convención: `_tool_*` para lecturas, `_plan_*` para escrituras.
2. Registrala: `READ_TOOLS["nombre"] = _tool_nombre` o `WRITE_PLANNERS["nombre"] = _plan_nombre`.
3. Agregá el schema OpenAI function-tool a `TOOLS_SCHEMA`. **Descripción en español** — el LLM elige herramientas en parte por match de descripción contra la query.
4. Para escrituras: confirmá que el subcomando de Obsidian no está en `FORBIDDEN_SUBCOMMANDS`; verificá que la operación sea genuinamente aditiva (no muta in-place, no overwrite); decidí si tiene sentido un backup (`backup_argv = None` solo para cosas como `bookmark` que no tocan el cuerpo de la nota).
5. Agregá una fila al harness de smoke en `tools.py:__main__` y corré `python tools.py` para ejercitarla.

## Convenciones

- **Solo stdlib de Python 3.11+.** Ni `requests`, ni `httpx`, ni `pydantic`. HTTP es `urllib.request`. JSON es `json`. Si necesitás una dependencia, push back primero.
- **Código en inglés, strings de cara al usuario en español rioplatense** (vos, querés, andá, fijate). Sin emojis. Sin formalidad de más.
- **UTF-8 stdio reconfigure** al tope de los scripts ejecutables (`obsidian_agent.py:30-43`). Los defaults de Windows rompen con caracteres no-ASCII.
- **Hard exits via `die(msg, exit_code)`**. Nunca `raise SystemExit()` directo. La taxonomía de exit codes está en el [README](../README.md#exit-codes).
- **Subprocess timeout = 60s.** El `search` sobre un vault de 3k archivos tarda ~40s; no lo bajes sin chequear.
- **`MAX_TOOL_RESULT_CHARS = 6000`** trunca el output de las tools antes de devolverlo al LLM. **`MAX_WRITE_CHARS = 10_000`** topea el payload en escrituras.
- **Customización sin forkear**: el system prompt y el vocabulario de bias para whisper se cargan desde archivos vía `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE` / `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE`. No metas datos personales en el código.
- **`_escape_for_obsidian()`** existe porque el parser de `content=` del CLI de Obsidian interpreta `\n` como un newline literal — el contenido tiene que escaparse antes de pasarlo como `content=...`.
