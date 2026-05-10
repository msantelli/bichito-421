# obsidian-agent

*[Read in English](README.en.md)*

> Repo compañero de **«¿Es posible la privacidad con los LLMs?»** en [421.news](https://421.news) *(link directo a la nota: pendiente)*.
>
> *«Si incluso mi placa de video sirve para hacer algo, seguro muchos de ustedes también pueden.»*

Construido en una **Radeon RX 6700 XT** (12 GB) con Windows 11, sin ROCm. Si te corre a vos, vamos bien.

Agente conversacional sobre el vault de Obsidian. Recibe pedidos en español, decide qué subcomandos del CLI de Obsidian invocar (búsqueda, lectura, escritura aditiva), los ejecuta contra una instancia corriendo de Obsidian, y devuelve una respuesta sintetizada en español rioplatense.

Todo local. Stack: `llama-server` con Qwen3-8B GGUF de [unsloth](https://huggingface.co/unsloth/Qwen3-8B-GGUF) (default: `Qwen3-8B-UD-Q5_K_XL.gguf`) hablando OpenAI-compatible, opcionalmente `whisper.cpp` para input de voz.

## Pipeline

```
query es ──► llama-server (tool calling) ──► obsidian.com ──► resultado
                  ▲                              │
                  └──────────────────────────────┘
                       loop hasta respuesta final
```

## Diseño

- **Solo escrituras aditivas en v1.** El agente puede usar `append`, `prepend`, `daily:append`, `daily:prepend` y `bookmark`. **No** puede crear, renombrar, mover, borrar, ni editar frontmatter. Una llamada errada del LLM puede agregar ruido al final de una nota, pero no puede mutar ni perder contenido existente.
- **Backup-before-write por defecto.** Cada `append`/`prepend` lee la nota actual y guarda un snapshot en `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md` antes de escribir. La ruta del backup aparece en el resumen de side effects.
- **Subcomandos prohibidos hardcoded.** `delete`, `move`, `rename`, `create`, `command`, `eval`, `property:set`, `property:remove`, `task`, `template:insert`, `history:restore`, `sync:restore`, todo `dev:*`, etc. están en una blocklist en `tools.py` que ni el dispatcher ni el subprocess pueden saltear.
- **Sandbox de paths.** Cualquier `path=` o `file=` del LLM pasa por validación: nada absoluto, nada con `..`, nada en `.obsidian/`, `.trash/`, `_attachments/` ni `_templates/` para escrituras.
- **Tope de payload por escritura: 10 000 chars.**
- **Confirmación asimétrica.** Los memos de voz (auto-clasificados como pensamientos/listas) se agregan al diario sin pedir confirmación — son aditivos, tienen backup pre-escritura y quedan en el audit log. Las escrituras del agente a notas específicas (`append`/`prepend` a archivos arbitrarios, `bookmark`) **sí** piden confirmación salvo `--yes`. Los backups corren siempre.
- **Audit log** en `%LOCALAPPDATA%\obsidian-agent\log.jsonl`: una línea JSONL por llamada (lectura o escritura) con timestamp, tool, args, exit code, backup path, sesión.
- **Stateless por invocación**: cada corrida arranca con conversación nueva. Sin memoria entre sesiones.
- **Tope de iteraciones del loop: 10**, configurable. Si el agente repite la misma llamada con los mismos argumentos 3 veces seguidas → aborto.

## Prerequisitos

| Tool | Dónde | Notas |
|---|---|---|
| **llama-server** | corriendo en `127.0.0.1:8080` con `--jinja` | Modelo: [`unsloth/Qwen3-8B-GGUF`](https://huggingface.co/unsloth/Qwen3-8B-GGUF), archivo `Qwen3-8B-UD-Q5_K_XL.gguf`. Binarios prebuilt en [llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases) (CUDA / Vulkan / CPU). Wrapper de arranque: [`scripts/start-llama.ps1`](scripts/start-llama.ps1). |
| **Obsidian abierto** | con el vault activo | El CLI conversa con la instancia corriendo; sin Obsidian abierto no funciona |
| **Obsidian CLI** | `C:\Program Files\Obsidian\obsidian.com` | Viene con Obsidian en Windows |
| **Python 3.11+** | en PATH | Solo stdlib, sin dependencias |

Opcional, solo para `--from-voice`:

| Tool | Dónde | Notas |
|---|---|---|
| **ffmpeg** | en PATH | `winget install Gyan.FFmpeg`. Captura del mic vía dshow. |
| **whisper.cpp** | `whisper-cli.exe` + un modelo GGML | Transcripción local. Binarios prebuilt en [whisper.cpp releases](https://github.com/ggml-org/whisper.cpp/releases); para acelerar con GPU compilá con tu backend (CUDA / Vulkan / Metal). |

### Variables de entorno

Todas las rutas y URLs hardcoded tienen escape hatch por env var; los defaults siguen siendo los de Windows. Útil para mover el llama-server a otro host, apuntar a un Obsidian instalado en otra unidad, o probar un modelo de whisper distinto sin tocar el código.

| Variable | Default | Qué controla |
|---|---|---|
| `OBSIDIAN_AGENT_LLAMA_URL` | `http://127.0.0.1:8080` | Base URL del llama-server (`/health` y `/v1/chat/completions` se derivan). |
| `OBSIDIAN_AGENT_OBSIDIAN_BIN` | `C:\Program Files\Obsidian\obsidian.com` | Path al CLI de Obsidian. |
| `OBSIDIAN_AGENT_WHISPER_DIR` | `C:\whisper.cpp-vulkan` | Carpeta base de whisper.cpp. Solo se usa si no están seteadas las dos siguientes. |
| `OBSIDIAN_AGENT_WHISPER_BIN` | `<WHISPER_DIR>\whisper-cli.exe` | Path al binario de whisper-cli. |
| `OBSIDIAN_AGENT_WHISPER_MODEL` | `<WHISPER_DIR>\models\ggml-large-v3-turbo.bin` | Path al modelo GGML de whisper. |
| `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE` | (vacío → prompt genérico) | Path a un archivo de texto/markdown con un system prompt personalizado para el agente. Útil para inyectar contexto sobre tu vault, dominio, idioma, o convenciones. |
| `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE` | (vacío) | Path a un archivo de texto con vocabulario para sesgar a whisper-cli (nombres propios, jerga, acrónimos). Equivale a pasarle `--initial-prompt` con ese contenido. |
| `OBSIDIAN_AGENT_MIC` | (sin default) | Nombre del micrófono dshow para `--from-voice`. La CLI `--mic` tiene prioridad. Si no se setea ninguna de las dos, el agente lista los disponibles y sale. |
| `LOCALAPPDATA` | (estándar de Windows) | Raíz del audit log + backups. Si no existe, se cae a `~/AppData/Local`. |

### Setup de la nota diaria

Los memos de voz aterrizan en la nota diaria de hoy (`obsidian daily:append`). Para que vivan en una carpeta específica, configurá Obsidian: **Settings → Daily notes → New file location** (ej. `_personal/diario/`). El plugin de Daily notes viene activado por defecto y crea la nota de hoy automáticamente la primera vez que se le hace append.

## Instalación

```powershell
git clone https://github.com/<tu-usuario>/obsidian-agent.git
cd obsidian-agent
pip install -e .
```

A partir de ahí `obsidian-agent` funciona desde cualquier directorio.

## Quick start

```powershell
# Pregunta simple
obsidian-agent "qué hay en mi nota de hoy?"

# Búsqueda + síntesis
obsidian-agent "buscá menciones de <tema> y leeme la nota más reciente"

# Escritura con confirmación previa (default)
obsidian-agent "agregá al diario que probé el agente"

# Sin confirmación
obsidian-agent --yes "agregá al diario que probé el agente"

# Simular escrituras sin tocar el vault
obsidian-agent --dry-run "agregá al diario..."

# Listar herramientas disponibles
obsidian-agent --list-tools

# Verbose: ver cada round-trip al LLM
obsidian-agent -v "..."

# Voz — la primera vez configurá el mic.
obsidian-agent --list-mics                 # ver mics dshow disponibles
$env:OBSIDIAN_AGENT_MIC = "Nombre del Mic" # (o pasarlo cada vez con --mic)

# Voz: grabar del mic, transcribir, y AUTO-CLASIFICAR como memo o query.
# Si es memo: limpia + formatea (prosa o lista) + `daily:append` directo (sin prompt).
# Si es query: pasa al loop del agente como cualquier pedido (escrituras del agente sí piden confirmación).
obsidian-agent --from-voice
obsidian-agent -V                          # alias corto
obsidian-agent --from-voice --seconds 10   # duración fija en vez de Enter-para-parar

# REPL con voz: cada turno auto-clasifica. Memos se escriben sin gastar contexto.
obsidian-agent --repl -V
```

### Auto-clasificación de voz

Cada transcripción pasa por un clasificador (una llamada al LLM, ~1-2s) que decide:

- **Memo** (un pensamiento, idea, o lista para guardar) → se formatea automáticamente como prosa o bullets, se prefijan `Decisión:` / `Pregunta:` / `TODO:` cuando corresponde, y se hace `obsidian_daily_append` **sin pedir confirmación**. La operación es aditiva (no puede mutar contenido existente), se hace backup pre-escritura, y queda registrada en el audit log — esa es la red de seguridad para los memos.
- **Query** (pedido al asistente: "buscame", "leeme", "decime") → va al loop del agente normal, donde las escrituras a notas específicas (append/prepend a archivos arbitrarios) **sí piden confirmación** salvo `--yes`.

En empate, prefiere memo. Si el clasificador o llama-server fallan, cae a tratar el input como query.

## CLI reference

| Flag | Default | Propósito |
|---|---|---|
| `query` (positional) | — | Pregunta o instrucción en español. Se concatenan los argumentos posicionales; un `ask` inicial se ignora. |
| `--from-stdin` | off | Leer la query de stdin. |
| `--from-voice`, `-V` | off | Grabar la query del mic (ffmpeg dshow) y transcribir con whisper.cpp. Mutuamente excluyente con `query` y `--from-stdin`. |
| `--mic NAME` | (sin default; ver `OBSIDIAN_AGENT_MIC`) | Micrófono dshow para `--from-voice`. Match por substring + case-insensitive. |
| `--seconds N` | interactivo | Grabar N segundos exactos en vez de Enter-para-parar. |
| `--list-mics` | off | Listar micrófonos dshow disponibles y salir. |
| `--initial-prompt TEXT` | vocabulario académico | Sesgo pasado a `whisper-cli --prompt` para nombres propios. |
| `--yes`, `-y` | off | Saltar la confirmación interactiva en escrituras. |
| `--max-iterations N` | `10` | Tope de iteraciones del loop. |
| `--list-tools` | off | Imprimir las herramientas disponibles y salir. |
| `--dry-run` | off | Simular escrituras: registra la operación pero no llama al CLI. Las lecturas se ejecutan normal. |
| `--no-backup` | off | (NO recomendado) Saltar el backup pre-escritura. |
| `--verbose`, `-v` | off | Mostrar cada round-trip al LLM y cada tool result. |

## Catálogo de herramientas

### Tier 1 — lectura (sin confirmación)

`obsidian_search`, `obsidian_search_context`, `obsidian_read`, `obsidian_daily_read`, `obsidian_files`, `obsidian_folders`, `obsidian_backlinks`, `obsidian_links`, `obsidian_tags`, `obsidian_aliases`, `obsidian_orphans`, `obsidian_recents`, `obsidian_outline`, `obsidian_tasks`, `obsidian_vault_info`.

### Tier 2 — escritura (confirmación previa por defecto)

`obsidian_append`, `obsidian_prepend`, `obsidian_daily_append`, `obsidian_daily_prepend`, `obsidian_bookmark`.

### Tier 3 — bloqueado

Subcomandos destructivos del CLI (`delete`, `move`, `rename`, `create` con overwrite, `command`, `eval`, etc.) están en `FORBIDDEN_SUBCOMMANDS` y no se pueden invocar ni siquiera desde el código interno.

## Salida

Por defecto el agente imprime:

1. La respuesta sintetizada en español, con citas tipo `[[wikilink]]` a las notas que usó.
2. Un bloque `--- Side effects ---` listando cada escritura ejecutada (o simulada con `--dry-run`), con el path del backup.

## Auditoría y recuperación

- **Audit log**: `%LOCALAPPDATA%\obsidian-agent\log.jsonl`. Una línea JSONL por llamada. Útil con `Get-Content -Tail` o `jq`.
- **Backups**: `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md`. Cada uno es la versión exacta del archivo target **justo antes** de la escritura. Para revertir un append, abrí el backup y comparalo con la nota actual; copiá el contenido faltante a mano.
- **Sesión**: cada corrida tiene un `session_id` (timestamp + 4 hex chars) que aparece en el audit log.

## Troubleshooting

- **`llama-server no responde en http://127.0.0.1:8080`** — arrancalo con uno de los scripts (`& $env:USERPROFILE\start-llama.ps1` en PowerShell, o `bash ~/start-llama.sh` en Git Bash). Equivalente directo: `cd C:\llama.cpp; .\llama-server.exe -hf unsloth/Qwen3-8B-GGUF -hff Qwen3-8B-UD-Q5_K_XL.gguf --jinja -ngl 99 -c 40960 -fa on --cache-type-k q8_0 --cache-type-v q8_0 --host 127.0.0.1 --port 8080`. Si arranca pero el output sale con caracteres rotos o se cuelga, sacá `-fa on --cache-type-*` (Vulkan + AMD a veces falla con flash attention).
- **`Obsidian no responde a través del CLI`** — abrí Obsidian y verificá que el vault correcto esté activo.
- **`El agente repitió X 3 veces seguidas`** — el LLM se atascó en un loop. Probá refrasear la query o subir `--max-iterations` no ayuda en este caso (es la guarda anti-loop, no el tope general).
- **`El agente excedió N iteraciones`** — query demasiado abierta o el modelo está confundido. Reformulalo más concretamente o reducí el alcance.

## Exit codes

| Código | Significado |
|---|---|
| 0 | Éxito (incluye `--list-tools` y `--list-mics`) |
| 1 | Error genérico de Python (fallback de `die()`; en uso normal no debería ocurrir) |
| 2 | Falla de preflight: CLI de Obsidian ausente, Obsidian no corriendo, args inválidos, query vacía, `--from-voice` combinado con texto |
| 3 | llama-server no responde, `/health` no devuelve `ok`, o error en `/v1/chat/completions` |
| 4 | Falla de grabación: ffmpeg, dshow, mic ausente o muteado, audio por debajo del umbral de silencio |
| 5 | Falla de transcripción: `whisper-cli` no devuelve texto o falla la invocación |
| 6 | El CLI de Obsidian devolvió código no-cero durante una escritura |
| 7 | Guard del agent loop: misma `(name, args)` repetida 3× seguidas, o se alcanzó `--max-iterations` |
| 130 | Ctrl-C (interrupción del usuario) |

## Documentación adicional

- [`docs/setup-windows.md`](docs/setup-windows.md) — guía paso a paso de instalación + atajo de teclado para `--from-voice` con PowerToys o `.lnk` nativo.
- [`docs/architecture.es.md`](docs/architecture.es.md) — módulos, modelo de seguridad de tres capas, cómo agregar una herramienta.
- [`docs/roadmap.es.md`](docs/roadmap.es.md) — trabajo planificado.
- [`docs/cross-platform.es.md`](docs/cross-platform.es.md) — qué haría falta para portar a Linux y macOS.
- [`scripts/`](scripts/) — wrappers de PowerShell (`start-obsidian-agent.ps1`, `start-llama.ps1`) listos para copiar al home y atar a un hotkey.

