# Roadmap

*[Read in English](roadmap.md)*

Trabajo planificado, en orden aproximado de prioridad. Issues y PRs bienvenidos en cualquiera de estos.

## Configurabilidad

- `--config FILE` (TOML) que se mergee con env vars y defaults built-in. Misma precedencia que las env vars actuales (CLI flag > env var > config file > default).
- Más overrides por env var: `OBSIDIAN_AGENT_MODEL_NAME`, `OBSIDIAN_AGENT_LLAMA_TIMEOUT_S`, `OBSIDIAN_AGENT_SUBPROCESS_TIMEOUT_S`.
- `LLAMA_START_HINT` por plataforma: detectar `sys.platform` y mostrar el launcher correcto (`start-llama.ps1` en Windows, `start-llama.sh` en otro lado).

## Camino de voz

- Flag `--whisper-model PATH` (hoy es env-overridable; un flag es más descubrible para swaps puntuales).
- Flag `--mic-index N` que saltee el matcher por substring de `voice.resolve_mic` — útil cuando los nombres de mic tienen caracteres no-ASCII o duplicados.
- Auto-detect del thread count para whisper: `min(os.cpu_count() or 4, 12)` en lugar de un valor hardcoded.
- Lazy import de `voice` (hoy lazy solo para `memo` — `voice` queda al tope del módulo por los defaults de argparse).

## Operaciones

- Retención/rotación de backups. Hoy el árbol `%LOCALAPPDATA%\obsidian-agent\backups\` crece sin tope; barrer en preflight o vía un flag `--gc` aparte.
- Pre-crear los dirs de AppData en `preflight()` para que un AppData roto falle temprano, no en medio de una escritura.
- Canal de logging estructurado, separado del audit log JSONL (hoy los errores van a stderr en prosa española mezclada).

## Calidad

- Tests de integración con un binario falso de Obsidian en PATH (`OBSIDIAN_AGENT_OBSIDIAN_BIN` ya soporta esto).
- Lock de concurrencia para que dos invocaciones del agente no se peleen por la misma instancia de Obsidian.
- Herramienta de lectura `obsidian_undo` consciente de backups, que liste los backups recientes de una nota.

## Cross-platform

Ver [`cross-platform.es.md`](cross-platform.es.md). La Phase 1 (escape hatches por env var) está hecha. Las phases 2–4 están scopeadas allá.
