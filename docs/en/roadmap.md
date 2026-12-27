# Roadmap

Workspace Memory focuses on one core loop: **switch agents and continue the next step accurately**, using a published `HANDOFF.md` and path-scoped deterministic decisions.

## Guardrails & Current Deferrals

- **Trust guardrails (invariants, not rigid ceilings)**:
  1. User-owned, transparent data (humans can read, edit, or delete directly).
  2. Honest state (surface staleness, drift, and ambiguity; never silently overwrite manual edits or claim "hook returned text" equals "model adopted it").
  3. Default isolation with explicit cross-boundary sharing (prevent cross-context pollution without tying isolation permanently to Git directories alone; path binding enhances code workflows rather than capping all continuous work).
  4. Opt-in, cleanly removable extensions (domain packs/DLCs for art, learning, or exploratory work can live outside the core).
- **Division with clients**: Static repo conventions usually live in `AGENTS.md` / `CLAUDE.md`; user preferences in client memory; full transcripts in client search. Workspace Memory focuses on active cross-client handoffs (`HANDOFF.md`) and reusable decisions/pitfalls.
- **Current deferrals (re-evaluated when conditions change, not permanent bans)**: Background LLM rewriting, heavyweight external servers/vector databases, hidden Git branches/worktrees, cloud sync, web UI, and semantic/vector retrieval.
- **Local retrieval default**: Retrieval is purely local (SQLite FTS5 + deterministic path/glob matching, zero external requests). Re-evaluate optional retrieval extensions only if real queries measurably outgrow local search.

## Delivered in v1.4.0

- Project-scoped `recall` by default (`all_projects=true` / `--all-projects` for cross-project search).
- Five-tool `--lite` mode and clean 13-tool `core` default for both stdio and HTTP.
- English-first MCP schemas with `2025-06-18` annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), English default cards/freshness (`WORKSPACE_MEMORY_LANG=zh` for Chinese), and legacy `dsh-rag` marker compatibility.
- Client setup for Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, and OpenCode, plus `init --git-exclude`, ancestor-symlink support, cross-directory linked worktree store sharing, and adaptive CJK/Latin token budgets.
- Standard MCP Prompts (`resume`, `handoff`, `remember-rule`), MCP Resources (`workspace-memory://projects/{project}/handoff|pack|decisions`), and `agentskills.io` skill (`skills/workspace-memory-handoff/SKILL.md`).
- Streamable HTTP `2025-06-18` headers/session/SSE support, official MCP Registry manifest (`server.json`), dynamic `CHANGELOG.md` release notes in `release.yml`, and GitHub community templates/Dependabot.
- Complete English documentation under `docs/en/`, `SECURITY.md`, `CONTRIBUTING.md`, and `CHANGELOG.md`.

## Delivered in v1.4.1 & v1.5.0

- **Schema v8 engine invariants**: partial unique index `uniq_mem_active_singleton`, cleanup triggers (`trg_memories_inactive_del_vec`, `trg_memories_del_cleanup`), `PRAGMA temp_store=MEMORY`, `PRAGMA foreign_keys=ON`, per-row FTS5 deletion, chunked SQL batches, and cross-platform transient `PermissionError` retries.
- **Lightweight runtime stack**: `filelock`, `httpx`, `loguru` (split rotating `mcp.log` + `WARNING+` `errors.log`), and `Starlette + uvicorn` ASGI Streamable HTTP (keeping `LocalThreadingHTTPServer` fallback).
- **v1.5.0 features**: background async embedding queue (`WORKSPACE_MEMORY_ASYNC_EMBED=1`), `expires_at` / `review_by` review reminders (surfaced in `handoff_pack` and `doctor`), retrieval feedback loop (`helpful`/`stale` reranking and `cleanup --stale-feedback`), `neverUsedOld.items` low-frequency review list, and portable redacted project bundles (`src/bundle.py`, `cli.py export/import`).
- **Verification**: added `ruff`, `pytest`, `hypothesis` stateful fuzzing, 4-process stress, 8-thread `uvicorn` concurrency, fault-injection, and read-only production DB rehearsal (`scripts/rehearse_prod_db.py`).

## Delivered in v1.5.1

- **Slimming**: Removed the DSH plugin (`plugin/`), `src/adapters/`, `src/engine/`, optional vector embeddings (`embed.py` / `store_embed.py` / `httpx` / `numpy` / `zstandard`), `bundle.py`, `ledger.py`, `pages.py`, `changelog.py`, `archive.py`, `insight.py`, `handbook_search.py`, and the duplicate stdlib HTTP fallback. Runtime now uses 4 lightweight deps (`filelock`, `loguru`, `starlette`, `uvicorn`); `full` profile exposes 15 tools.
- **Hardening**: Streamable HTTP defaults to stateless mode so server restarts never strand clients on `404 Session not found` (`WORKSPACE_MEMORY_HTTP_STRICT_SESSION=1` opts into strict sessions); added pitfall `resolve`/`reopen` lifecycle and `disk_drifted` manual-edit protection; upgraded `demo` to 7 steps covering 3-way auto-merge and manual-edit protection.

## Next Verification Goals

1. Record real-session adoption metrics across Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, and OpenCode (separating config written, event observed, and model acted on the handoff).
2. Compare `lite` vs `core` vs `full` tool-selection accuracy and prompt overhead on identical tasks.
3. Measure hook startup, Git check, and local FTS5 latency on large monorepos and multi-file patches.
