# HANDOFF · Workspace Memory

> Current release: `v1.5.0` (2026-12-25)
> Purpose: **Switch agents. Keep the decisions behind your code.** Active cross-client handoffs live in `HANDOFF.md`; file-specific constraints surface deterministically by path.

## Current State

- **`v1.5.0`**: Manual `HANDOFF.md` claim release/snapshots, sliding-window 3-way merge + conflict diffs, derived `checkpoint#*` vector exclusion, subproject-scoped freshness (up to 500 stat-tracked dirty files), `work_claim` renewal/overlap/`expired` persistence, `checkpoint_put` `pin_decisions` (with `expires_at`), `project merge`/`register` CLI commands, lightweight runtime stack (`filelock`, `httpx`, `loguru` rotating `mcp.log`/`errors.log`, `Starlette + uvicorn` ASGI), Schema v8 engine invariants (`uniq_mem_active_singleton` + cleanup triggers + `temp_store=MEMORY`), background async embedding queue (`WORKSPACE_MEMORY_ASYNC_EMBED=1`), `expires_at`/`review_by` reminders, retrieval feedback loop (`helpful`/`stale`), and portable project `export`/`import` bundles (`src/bundle.py`).

- **Entry points**: `uvx workspace-memory` (installed CLI / stdio MCP), `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`, or `python src/cli.py` / `python src/server.py` from source.
- **Defaults**:
  - English output across MCP schemas, tool responses, errors, `HANDOFF.md`, freshness, `cleanup`, `pages`, `embed`, and `doctor` (`WORKSPACE_MEMORY_LANG=zh` retains full Chinese output and legacy `<!-- dsh-rag: ... -->` card compatibility).
  - Clean 13-tool `core` profile on both stdio and HTTP with MCP `2025-06-18` `annotations`; `--lite` exposes 5 tools and `WORKSPACE_MEMORY_TOOL_PROFILE=full` exposes all 19 including DSH tools.
  - Vectors default to `off` (local SQLite FTS5 + deterministic path matching, zero external requests). Optional semantic recall supports only OpenAI-compatible `/embeddings` (`WORKSPACE_MEMORY_EMBED=openai`; `WORKSPACE_MEMORY_EMBED_API_KEY` wins over `OPENAI_API_KEY`; loopback endpoints may omit the key). See `docs/en/design.md` for keyword+path vs. hybrid vector trade-offs.
- **Ecosystem & clients**:
  - `setup` / `uninstall` / `doctor --plain` support Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, and OpenCode.
  - Built-in MCP **Prompts** (`resume`, `handoff`, `remember-rule`) and **Resources** (`workspace-memory://projects/{project}/handoff|pack|decisions`) over stdio and Streamable HTTP `2025-06-18`.
  - Standard `agentskills.io` skill at `skills/workspace-memory-handoff/SKILL.md` (`npx skills add Fqh22/workspace-memory`), client guides (`docs/en/clients.md`, `docs/clients.md`), one-click VS Code & Cursor install badges, `server.json` (official MCP Registry), `glama.json`, GitHub templates, and Dependabot.
- **Verification**: Cross-platform CI (`ubuntu-latest` Python 3.10/3.12, `macos-latest` Python 3.12, `windows-latest` Python 3.12), `ruff check src`, `pytest tests/ -v` (22 tests incl. real-data snapshots, fault injection, Hypothesis, 4-process stress, 8-thread uvicorn, and PowerShell watchdog), `scripts/rehearse_prod_db.py`, wheel acceptance (`scripts/selftest_wheel.py`), and Node plugin static check (`scripts/selftest_plugin.mjs`).
- **Environment variables**: Prefer `WORKSPACE_MEMORY_*`; legacy `DSH_RAG_*` names remain supported.

## Next

1. Stages 1–4 implemented locally on `1.5.x` (version frozen at `1.5.0` per [docs/product-charter.md](docs/product-charter.md); no self-initiated version bumps or tags). Verify in real daily usage across Claude Code, Codex, and Antigravity before considering any release bump.
2. Optionally wire `cli.py backup` into `_services/workspace-memory/health-watch.ps1` so `memory.db`, `project-registry.json`, and `project-aliases.json` are backed up periodically.
3. Observe real-world hit rates of workspace-scoped rules (`scope=workspace`, `priority=guardrail`), expiry markers, interruption clues, and HTTP `Stop` auto-drafts.

## Non-Goals (Do Not Re-propose)

- Background LLM rewriting of memory
- Heavyweight external servers, vector databases, or cloud sync
- Treating `recall` similarity scores as ground truth
- Claiming "hook returned text" equals "model adopted it"

## Historical Research (2026-11)

The project originated as `dsh-rag`. Early census work established durable guardrails: do not guess project identity from conversation prose, do not rebuild a session replayer, and do not push zero-consumption pitfalls blindly. A 2026-11 recall evaluation with embeddings enabled showed 100% top-3 for literal matches but only 33% top-1 on paraphrases, with unrelated queries still returning forced top-1 hits—supporting `EMBED=off` as the default (now documented in `docs/en/design.md`).
