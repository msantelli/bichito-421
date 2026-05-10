# Architecture

*[Leer en español](architecture.es.md)*

What's where, how the safety boundary works, and what to do to add a tool. For new-user setup go to [`setup-windows.en.md`](setup-windows.en.md); for the planned work go to [`roadmap.md`](roadmap.md).

## Modules

Four Python files at the repo root. Pure stdlib, Python ≥3.11.

| File | Role |
|---|---|
| `obsidian_agent.py` | CLI entry point, argparse, preflight, the agent loop, REPL, voice orchestration |
| `tools.py` | Obsidian CLI wrappers, JSON schemas, the safety dispatcher |
| `voice.py` | Optional voice pipeline (`ffmpeg dshow` → `whisper.cpp`); imported only when `--from-voice` / `--list-mics` runs |
| `memo.py` | Voice-transcript classifier (memo vs query); lazy-imported on the voice path |

The agent loop is the standard tool-calling pattern: post `messages + tools` to `/v1/chat/completions`, dispatch any `tool_calls`, append the tool results as `role: tool` messages, repeat until the assistant returns plain content. Loop guards: max iterations (default 10, `--max-iterations`) and same-`(name, args)`-three-times-in-a-row abort. Both hard-fail with exit code 7.

## Safety model

Three tiers, all enforced inside `tools.py`:

- **Tier 1 — reads** (`READ_TOOLS`): run freely. No confirmation, no backup, no audit-friction. Truncated to `MAX_TOOL_RESULT_CHARS` (6000) before going back to the LLM.
- **Tier 2 — writes** (`WRITE_PLANNERS`): all *additive* — `append`, `prepend`, `daily:append`, `daily:prepend`, `bookmark`. Each goes through:
  1. Argument validation (`_safe_path`, `_safe_file_name`, `MAX_WRITE_CHARS = 10_000`)
  2. User confirmation (suppressed by `--yes`)
  3. Backup-before-write — current note content snapshotted to `%LOCALAPPDATA%\obsidian-agent\backups\YYYY-MM-DD\HHMMSS-<hash>.md`
  4. Subprocess execute
  5. Audit log append to `%LOCALAPPDATA%\obsidian-agent\log.jsonl`
- **Tier 3 — forbidden** (`FORBIDDEN_SUBCOMMANDS`): destructive or stateful subcommands (`delete`, `move`, `rename`, `create` with overwrite, `command`, `eval`, `property:set`, `template:insert`, all `dev:*`, etc.). Checked inside `_run_obsidian()` — the *single* subprocess gate — so even internal code paths can't bypass it.

Two structural invariants that make this hard to break:

1. **`_run_obsidian()` is the only place that calls `subprocess.run` with the Obsidian binary.** Any new feature that needs to talk to Obsidian goes through this gate, so the forbidden list applies automatically.
2. **Writes are factored as plans.** `_plan_*` functions validate args and return a `dict` with `label`, `payload`, `backup_argv`, `execute_argv`. The dispatcher `_execute_write` is the only thing that runs plans, so confirmation/backup/audit can't be skipped by adding a new write tool — only the validation logic varies.

## Path sandbox

Two helpers in `tools.py`:

- `_safe_path(value, for_write)` — rejects absolute paths, drive letters, and `..` segments. For writes, additionally rejects anything under `.obsidian/`, `.trash/`, `_attachments/`, or `_templates/` (`FORBIDDEN_WRITE_PREFIXES`).
- `_safe_file_name(value)` — rejects anything containing `/`, `\`, or `..`. Used for the wikilink-style `file=` selector.

Both raise `ToolArgError`; the dispatcher catches and surfaces the error back to the LLM as a tool result so it can adapt without crashing the loop.

## Persistence

Lives outside the repo, under `%LOCALAPPDATA%\obsidian-agent\` (override the root via `LOCALAPPDATA`):

- `log.jsonl` — one JSONL record per tool invocation (timestamp, session id, tool, args, return code, backup path, dry-run flag). The audit log is best-effort: a failed write to it never breaks the agent.
- `backups\YYYY-MM-DD\HHMMSS-<8charhash>.md` — pre-write snapshot of every modified note. To revert an append, diff the backup against the current file and remove the added content by hand. There is no automatic restore.

## Adding a tool

1. Implement the function in `tools.py`. Convention: `_tool_*` for reads, `_plan_*` for writes.
2. Register it: `READ_TOOLS["name"] = _tool_name` or `WRITE_PLANNERS["name"] = _plan_name`.
3. Add the OpenAI function-tool schema to `TOOLS_SCHEMA`. **Spanish description** — the LLM picks tools partly by description match.
4. For writes: confirm the underlying Obsidian subcommand isn't in `FORBIDDEN_SUBCOMMANDS`; verify the operation is genuinely additive (no in-place mutation, no overwrite); decide whether a backup is meaningful (`backup_argv = None` only for things like `bookmark` that don't touch note bodies).
5. Add a row to the smoke harness in `tools.py:__main__` and run `python tools.py` to exercise it.

## Conventions

- **Python 3.11+ stdlib only.** No `requests`, no `httpx`, no `pydantic`. HTTP is `urllib.request`. JSON is `json`. If you need a dependency, push back first.
- **Code in English, user-facing strings in Spanish rioplatense** (vos, querés, andá, fijate). No emojis. No over-formality.
- **UTF-8 stdio reconfigure** at the top of executable scripts (`obsidian_agent.py:30-43`). Windows defaults break on non-ASCII otherwise.
- **Hard exits via `die(msg, exit_code)`**. Never `raise SystemExit()` directly. Exit-code taxonomy is documented in the [README](../README.md#exit-codes).
- **Subprocess timeout = 60s.** `search` on a 3k-file vault takes ~40s; don't lower without checking.
- **`MAX_TOOL_RESULT_CHARS = 6000`** truncates tool output before it goes back to the LLM. **`MAX_WRITE_CHARS = 10_000`** caps payload size on writes.
- **Customization without forking**: system prompt and whisper bias vocabulary are loaded from files via `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE` / `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE`. Don't bake personalization into the source.
- **`_escape_for_obsidian()`** exists because the Obsidian CLI's `content=` parser interprets `\n` as a literal newline — content must be escaped before being passed as `content=...`.
