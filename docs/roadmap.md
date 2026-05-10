# Roadmap

*[Leer en español](roadmap.es.md)*

Planned work, in rough priority order. Issues and PRs welcome on any of these.

## Configurability

- `--config FILE` (TOML) merging with env vars and built-in defaults. Same precedence as the existing env vars (CLI flag > env var > config file > default).
- More env-var overrides: `OBSIDIAN_AGENT_MODEL_NAME`, `OBSIDIAN_AGENT_LLAMA_TIMEOUT_S`, `OBSIDIAN_AGENT_SUBPROCESS_TIMEOUT_S`.
- Platform-aware `LLAMA_START_HINT`: detect `sys.platform` and surface the right launcher (`start-llama.ps1` on Windows, `start-llama.sh` elsewhere).

## Voice path

- `--whisper-model PATH` flag (env-overridable today; flag is more discoverable for one-off swaps).
- `--mic-index N` flag bypassing the substring matcher in `voice.resolve_mic` — useful when mic names contain non-ASCII characters or duplicates.
- Auto-detect whisper thread count: `min(os.cpu_count() or 4, 12)` instead of a hardcoded value.
- Lazy import of `voice` (currently lazy for `memo` only — `voice` stays at module top because of argparse defaults).

## Operations

- Backup retention/rotation. Today the `%LOCALAPPDATA%\obsidian-agent\backups\` tree grows unbounded; sweep on preflight or via a separate `--gc` flag.
- Pre-create AppData dirs in `preflight()` so a broken AppData fails early, not mid-write.
- Structured logging channel separate from the JSONL audit log (today errors go to stderr in mixed Spanish prose).

## Quality

- Integration tests with a fake Obsidian binary on PATH (`OBSIDIAN_AGENT_OBSIDIAN_BIN` already supports this).
- Concurrency lock so two agent invocations don't race on the same Obsidian instance.
- Backup-aware `obsidian_undo` read tool that lists recent backups for a note.

## Cross-platform

See [`cross-platform.md`](cross-platform.md). Phase 1 (env-var escape hatches) is in. Phases 2–4 are scoped there.
