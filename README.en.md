# obsidian-agent

*[Leer en español](README.md)*

> Companion repo to **«¿Es posible la privacidad con los LLMs?»** on [421.news](https://421.news) *(Spanish; direct link to the article: pending)*.
>
> *«Si incluso mi placa de video sirve para hacer algo, seguro muchos de ustedes también pueden.»*

Built on an **AMD Radeon RX 6700 XT** (12 GB), Windows 11, no ROCm. If it runs on yours, you're in the clear.

Conversational agent on top of an Obsidian vault. Takes natural-language requests in Spanish, decides which Obsidian CLI subcommands to invoke (search, read, additive write), executes them against a running Obsidian instance, and returns a synthesized answer in rioplatense Spanish.

> **Note on language.** The agent is Spanish-first by design: the system prompt, error messages, tool descriptions, and assistant output are all in rioplatense Spanish. The repo is documented in both English and Spanish, but the program itself only speaks Spanish.

All local. Stack: `llama-server` running [unsloth's Qwen3-8B GGUF](https://huggingface.co/unsloth/Qwen3-8B-GGUF) (default file: `Qwen3-8B-UD-Q5_K_XL.gguf`) over an OpenAI-compatible endpoint, optionally `whisper.cpp` for voice input.

## Pipeline

```
Spanish query ──► llama-server (tool calling) ──► obsidian.com ──► result
                       ▲                              │
                       └──────────────────────────────┘
                            loop until final answer
```

## Design

- **Additive writes only in v1.** The agent can use `append`, `prepend`, `daily:append`, `daily:prepend`, and `bookmark`. It **cannot** create, rename, move, delete, or edit frontmatter. A bad LLM call may add noise at the end of a note, but cannot mutate or lose existing content.
- **Backup-before-write by default.** Every `append`/`prepend` reads the current note and writes a snapshot to `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md` before the modification. The backup path appears in the side-effects summary.
- **Hardcoded forbidden subcommands.** `delete`, `move`, `rename`, `create`, `command`, `eval`, `property:set`, `property:remove`, `task`, `template:insert`, `history:restore`, `sync:restore`, all `dev:*`, etc. are on a blocklist in `tools.py` that neither the dispatcher nor the subprocess gate can bypass.
- **Path sandbox.** Every `path=` or `file=` from the LLM is validated: no absolute paths, no `..`, nothing under `.obsidian/`, `.trash/`, `_attachments/`, or `_templates/` for writes.
- **Per-write payload cap: 10,000 chars.**
- **Asymmetric confirmation.** Voice memos (auto-classified as thoughts/lists) are appended to the daily note without confirmation — they're additive, have a pre-write backup, and end up in the audit log. Agent writes to specific notes (`append`/`prepend` to arbitrary files, `bookmark`) **do** require confirmation unless `--yes` is passed. Backups always run.
- **Audit log** at `%LOCALAPPDATA%\obsidian-agent\log.jsonl`: one JSONL line per call (read or write) with timestamp, tool, args, exit code, backup path, and session id.
- **Stateless per invocation.** Each run starts a fresh conversation. No memory across sessions.
- **Loop iteration cap: 10**, configurable. If the agent calls the same tool with the same args three times in a row → abort.

## Prerequisites

| Tool | Where | Notes |
|---|---|---|
| **llama-server** | running on `127.0.0.1:8080` with `--jinja` | Model: [`unsloth/Qwen3-8B-GGUF`](https://huggingface.co/unsloth/Qwen3-8B-GGUF), file `Qwen3-8B-UD-Q5_K_XL.gguf`. Prebuilt binaries at [llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases) (CUDA / Vulkan / CPU). Launcher script: [`scripts/start-llama.ps1`](scripts/start-llama.ps1). |
| **Obsidian open** | with the active vault | The CLI talks to a running instance; without Obsidian open it doesn't work. |
| **Obsidian CLI** | `C:\Program Files\Obsidian\obsidian.com` | Ships with Obsidian on Windows. |
| **Python 3.11+** | on PATH | Stdlib only, no dependencies. |

Optional, only for `--from-voice`:

| Tool | Where | Notes |
|---|---|---|
| **ffmpeg** | on PATH | `winget install Gyan.FFmpeg`. Captures the mic via dshow. |
| **whisper.cpp** | `whisper-cli.exe` + a GGML model | Local transcription. Prebuilt binaries at [whisper.cpp releases](https://github.com/ggml-org/whisper.cpp/releases); for GPU acceleration build with your backend (CUDA / Vulkan / Metal). |

### Environment variables

Every hardcoded path and URL has an env-var escape hatch; defaults stay Windows-flavoured. Useful for moving llama-server to another host, pointing at an Obsidian install on a different drive, or trying a different whisper model without editing source.

| Variable | Default | What it controls |
|---|---|---|
| `OBSIDIAN_AGENT_LLAMA_URL` | `http://127.0.0.1:8080` | Base URL for llama-server (`/health` and `/v1/chat/completions` are derived). |
| `OBSIDIAN_AGENT_OBSIDIAN_BIN` | `C:\Program Files\Obsidian\obsidian.com` | Path to the Obsidian CLI. |
| `OBSIDIAN_AGENT_WHISPER_DIR` | `C:\whisper.cpp-vulkan` | Base folder for whisper.cpp. Only used if the next two aren't set. |
| `OBSIDIAN_AGENT_WHISPER_BIN` | `<WHISPER_DIR>\whisper-cli.exe` | Path to the whisper-cli binary. |
| `OBSIDIAN_AGENT_WHISPER_MODEL` | `<WHISPER_DIR>\models\ggml-large-v3-turbo.bin` | Path to the whisper GGML model. |
| `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE` | (empty → generic prompt) | Path to a text/markdown file with a custom system prompt for the agent. Useful for injecting context about your vault, domain, language, or conventions. |
| `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE` | (empty) | Path to a text file with vocabulary to bias whisper-cli (proper nouns, jargon, acronyms). Equivalent to passing `--initial-prompt` with that content. |
| `OBSIDIAN_AGENT_MIC` | (no default) | Name of the dshow mic for `--from-voice`. The CLI flag `--mic` wins over this. If neither is set, the agent lists available mics and exits. |
| `LOCALAPPDATA` | (Windows standard) | Root of the audit log + backups. Falls back to `~/AppData/Local` if unset. |

### Daily-note setup

Voice memos land in today's daily note (`obsidian daily:append`). To put them under a specific folder, configure Obsidian: **Settings → Daily notes → New file location** (e.g. `journal/`). The Daily notes plugin is enabled by default and creates today's note automatically the first time something appends to it.

## Installation

```powershell
git clone https://github.com/<your-user>/obsidian-agent.git
cd obsidian-agent
pip install -e .
```

After that, `obsidian-agent` works from any directory.

## Quick start

Queries are in Spanish (the agent's system prompt is Spanish-tuned).

```powershell
# Simple question
obsidian-agent "qué hay en mi nota de hoy?"
# (= what's in my daily note?)

# Search + synthesis
obsidian-agent "buscá menciones de <topic> y leeme la nota más reciente"
# (= find mentions of <topic> and read me the most recent note)

# Write with confirmation prompt (default)
obsidian-agent "agregá al diario que probé el agente"
# (= append to my journal that I tried the agent)

# Skip confirmation
obsidian-agent --yes "agregá al diario que probé el agente"

# Simulate writes without touching the vault
obsidian-agent --dry-run "agregá al diario..."

# List available tools
obsidian-agent --list-tools

# Verbose: print every LLM round-trip
obsidian-agent -v "..."

# Voice — first-time setup: pick a mic.
obsidian-agent --list-mics                 # see available dshow mics
$env:OBSIDIAN_AGENT_MIC = "Mic Name"       # (or pass --mic NAME every run)

# Voice: record from mic, transcribe, then AUTO-CLASSIFY as memo or query.
# Memo: clean + format (prose or list) + `daily:append` directly (no prompt).
# Query: feed to the agent loop like any other request (specific-note writes do prompt).
obsidian-agent --from-voice
obsidian-agent -V                          # short alias
obsidian-agent --from-voice --seconds 10   # fixed duration instead of Enter-to-stop

# Voice REPL: each turn auto-classifies. Memos are written without consuming context.
obsidian-agent --repl -V
```

### Voice auto-classification

Each transcript goes through a classifier (one LLM call, ~1-2s) that decides:

- **Memo** (a thought, idea, or list to save) → automatically formatted as prose or bullets, prefixed with `Decisión:` / `Pregunta:` / `TODO:` where appropriate, then `obsidian_daily_append` runs **without a confirmation prompt**. The operation is additive (can't mutate existing content), gets a pre-write backup, and is recorded in the audit log — that's the safety net for memos.
- **Query** (a request to the assistant: "buscame", "leeme", "decime") → goes to the regular agent loop, where writes to specific notes (append/prepend to arbitrary files) **do** require confirmation unless `--yes` is set.

In a tie, prefer memo. If the classifier or llama-server fails, fall through to treating the input as a query.

## CLI reference

| Flag | Default | Purpose |
|---|---|---|
| `query` (positional) | — | Question or instruction in Spanish. Positional args are joined; a leading `ask` is ignored. |
| `--from-stdin` | off | Read the query from stdin. |
| `--from-voice`, `-V` | off | Record the query from the mic (ffmpeg dshow) and transcribe with whisper.cpp. Mutually exclusive with `query` and `--from-stdin`. |
| `--mic NAME` | (no default; see `OBSIDIAN_AGENT_MIC`) | dshow mic for `--from-voice`. Substring + case-insensitive match. |
| `--seconds N` | interactive | Record N seconds exactly instead of Enter-to-stop. |
| `--list-mics` | off | List available dshow mics and exit. |
| `--initial-prompt TEXT` | empty (or env-var file) | Bias passed to `whisper-cli --prompt` for proper nouns. |
| `--yes`, `-y` | off | Skip the interactive confirmation on writes. |
| `--max-iterations N` | `10` | Loop iteration cap. |
| `--list-tools` | off | Print available tools and exit. |
| `--dry-run` | off | Simulate writes: log the operation but don't call the CLI. Reads execute normally. |
| `--no-backup` | off | (NOT recommended) Skip the pre-write backup. |
| `--verbose`, `-v` | off | Show every LLM round-trip and every tool result. |

## Tool catalog

### Tier 1 — read (no confirmation)

`obsidian_search`, `obsidian_search_context`, `obsidian_read`, `obsidian_daily_read`, `obsidian_files`, `obsidian_folders`, `obsidian_backlinks`, `obsidian_links`, `obsidian_tags`, `obsidian_aliases`, `obsidian_orphans`, `obsidian_recents`, `obsidian_outline`, `obsidian_tasks`, `obsidian_vault_info`.

### Tier 2 — write (confirmation prompt by default)

`obsidian_append`, `obsidian_prepend`, `obsidian_daily_append`, `obsidian_daily_prepend`, `obsidian_bookmark`.

### Tier 3 — blocked

Destructive CLI subcommands (`delete`, `move`, `rename`, `create` with overwrite, `command`, `eval`, etc.) are in `FORBIDDEN_SUBCOMMANDS` and can't be invoked even from internal code paths.

## Output

By default the agent prints:

1. The synthesized answer in Spanish, with `[[wikilink]]` citations to the notes it used.
2. A `--- Side effects ---` block listing each write that ran (or was simulated under `--dry-run`), including the backup path.

## Auditing and recovery

- **Audit log**: `%LOCALAPPDATA%\obsidian-agent\log.jsonl`. One JSONL line per call. Useful with `Get-Content -Tail` or `jq`.
- **Backups**: `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md`. Each is the exact version of the target file *just before* the write. To revert an append: open the backup, diff against the current note, copy the missing content back manually.
- **Session**: every run has a `session_id` (timestamp + 4 hex chars) that appears in the audit log.

## Troubleshooting

- **`llama-server no responde en http://127.0.0.1:8080`** — start it with one of the scripts (`& $env:USERPROFILE\start-llama.ps1` in PowerShell, or `bash ~/start-llama.sh` in Git Bash). Direct equivalent: `cd C:\llama.cpp; .\llama-server.exe -hf unsloth/Qwen3-8B-GGUF -hff Qwen3-8B-UD-Q5_K_XL.gguf --jinja -ngl 99 -c 40960 -fa on --cache-type-k q8_0 --cache-type-v q8_0 --host 127.0.0.1 --port 8080`. If it starts but output comes out garbled or hangs, drop `-fa on --cache-type-*` (Vulkan + AMD sometimes fails with flash attention).
- **`Obsidian no responde a través del CLI`** — open Obsidian and verify the right vault is active.
- **`El agente repitió X 3 veces seguidas`** — the LLM got stuck in a loop. Try rephrasing the query; raising `--max-iterations` doesn't help (this is the anti-loop guard, not the iteration cap).
- **`El agente excedió N iteraciones`** — query too open-ended, or the model is confused. Reformulate more concretely or narrow the scope.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success (includes `--list-tools` and `--list-mics`) |
| 1 | Generic Python error (`die()` fallback; shouldn't happen in normal use) |
| 2 | Preflight failure: missing Obsidian CLI, Obsidian not running, invalid args, empty query, `--from-voice` combined with text input |
| 3 | llama-server unreachable, `/health` doesn't return `ok`, or error from `/v1/chat/completions` |
| 4 | Recording failure: ffmpeg, dshow, missing or muted mic, audio below the silence threshold |
| 5 | Transcription failure: `whisper-cli` returns no text or the invocation fails |
| 6 | The Obsidian CLI returned a non-zero exit during a write |
| 7 | Agent-loop guard: same `(name, args)` three times in a row, or `--max-iterations` reached |
| 130 | Ctrl-C (user interruption) |

## More documentation

- [`docs/setup-windows.en.md`](docs/setup-windows.en.md) — step-by-step install + keyboard-shortcut walkthrough for `--from-voice` with PowerToys or a native `.lnk`.
- [`docs/architecture.md`](docs/architecture.md) — modules, three-tier safety model, how to add a tool.
- [`docs/roadmap.md`](docs/roadmap.md) — planned work.
- [`docs/cross-platform.md`](docs/cross-platform.md) — what porting to Linux and macOS would take.
- [`scripts/`](scripts/) — PowerShell wrappers (`start-obsidian-agent.ps1`, `start-llama.ps1`) ready to copy to your home folder and bind to a hotkey.
