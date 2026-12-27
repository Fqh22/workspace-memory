# HANDOFF · Workspace Memory

> Current release: `v1.5.1` (2026-12-27)
> Purpose: **Switch agents. Keep the decisions behind your work.** Active cross-client handoffs live in `HANDOFF.md`; file-specific constraints surface deterministically by path when working in code repositories.

## Current State

- **[completed] Local changes on 1.5.1** · Two stages implemented for real project handoffs. Keep durable evidence separate from progress. A recorded decision or next step grants no permission to execute. Check the current request and checkout first.
- **Opening context** · Default 1000 estimated tokens. Verified auto packs with a board keep eligible guardrails and at most one recent ordinary decision or pitfall. Pass a question for relevant history or use recall for full evidence.

- **`v1.5.1` (2026-12-27)**:
  - **Stateless Streamable HTTP default**: `initialize` no longer requires sticky `Mcp-Session-Id` state, and `POST`/`DELETE /mcp` never return `404 Session not found` after server restarts (opt-in strict sessions via `WORKSPACE_MEMORY_HTTP_STRICT_SESSION=1`).
  - **Runtime & codebase slimming**: kept 4 lightweight runtime dependencies (`filelock`, `loguru`, `starlette`, `uvicorn`). Removed the DSH plugin (`plugin/`), `src/engine/`, `src/adapters/`, optional vector embeddings (`embed.py`, `store_embed.py`, `numpy`, `httpx`), `bundle.py`, `ledger.py`, `pages.py`, `changelog.py`, `archive.py`, `insight.py`, `handbook_search.py`, and the duplicate stdlib HTTP fallback (`transport_http/stdlib.py`). Single ASGI transport (`Starlette + uvicorn`). Schema v8 tables remain backward-compatible with existing `memory.db` files.
  - **Pure local retrieval**: SQLite FTS5 (`tokenize_zh` + BM25) + deterministic path/glob matching + `helpful`/`stale` feedback weighting + `resolve`/`reopen` pitfall lifecycle + `expires_at` / `review_by` review reminders.
  - **Tool profiles**: `lite` (5), `core` (13, default on stdio & HTTP), `full` (15, adding `checkpoint_promote` and `cleanup`), all with MCP `2025-06-18` `annotations`.
  - **Docs, CI & demo alignment**: updated `README.md`, `README_ZH.md` (with verified test-backed scenarios), `docs/`, `AGENTS.md`, `server.json`, `.gitignore` (`pytest-of-*/`), and `.github/workflows/ci.yml` (replaced removed `plugin` job with `ruff` + `check_imports.py` `lint` job). Upgraded `demo()` to 7 steps covering concurrent 3-way auto-merge and manual-edit `disk_drifted` protection.
- **2026-12-27 earlier baseline**:
  - Pack read performance improved (local HTTP pack median 285 → 152 ms across 20 warm requests).
  - Manual board authority hardened (`disk_drifted` blocks stale partial writes; `auto` worktree verification required for verified project facts/pitfalls; oversized facts skipped whole).
  - Resolved pitfalls (`memory_update` / `cli.py pitfall resolve|reopen`) preserve history and drop out of active recall/path rules.
- **Entry points**: `uvx workspace-memory` (installed CLI / stdio MCP), `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`, or `python src/cli.py` / `python src/server.py` from source.
- **Ecosystem & clients**: `setup` / `uninstall` / `doctor --plain` support Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, and OpenCode. Standard MCP **Prompts** (`resume`, `handoff`, `remember-rule`), **Resources** (`workspace-memory://projects/{project}/handoff|pack|decisions`), and `agentskills.io` skill (`skills/workspace-memory-handoff/SKILL.md`).
- **Verification baseline**: `ruff check src`, `python -B scripts/check_imports.py`, `python -B -m pytest tests/ -v`, `python -B scripts/run_selftests.py`, `python -B scripts/rehearse_prod_db.py`, and `python -B scripts/selftest_wheel.py`.
- **Environment variables**: Prefer `WORKSPACE_MEMORY_*`; legacy `DSH_RAG_*` aliases remain supported where applicable. Default output language is `en` (`WORKSPACE_MEMORY_LANG=zh` retains full Chinese output and legacy `<!-- dsh-rag: ... -->` card compatibility).

## Trust Guardrails (Core Invariants)

These protect trust without locking down future shapes of the project:

1. **User-owned, transparent data**: Humans and non-MCP tools can read, edit, or delete memory directly (whether `HANDOFF.md`, notes, or future formats).
2. **Honest state, never silently write when uncertain**: Surface staleness, drift, and ambiguity clearly; never overwrite manual edits or guess ownership silently.
3. **Default isolation, explicit cross-boundary sharing**: Prevent cross-project/topic pollution by default, without tying isolation permanently to Git directories alone.
4. **Opt-in, cleanly removable extensions**: Keep the core small and let vertical domains (such as art, learning, or exploratory workflows) grow as external DLCs/skills/tools that can be enabled or removed without leaving core baggage.

## Retrieval history

- 旧检索评测（2026-11，向量开启，来源 2d0e0dc 的 HANDOFF.md）：原词 100% top-3，改说法 33% top-1。无关问题也会强制返回第一名，不能直接采信最高分。这不是当前 FTS5 的成绩。
- Explicit `handoff_pack(query=..., worktree=...)` supplements truncated boards with relevant lines and active project decisions/pitfalls. 上轮记忆注入实验比较三组（无记忆、默认包、按需补读），观察首步正确率和重复解释次数。

## Current Deferrals (Re-evaluate When Conditions Change)

These are current-stage trade-offs, not permanent bans:

- **Cloud sync** — re-evaluate if multi-device workflows become a real daily need.
- **Background LLM rewriting** — re-evaluate if explicit, reviewable, opt-in synthesis proves worth the token/trust cost.
- **Web management UI** — re-evaluate if CLI/editor/MCP views stop being sufficient for daily work (especially visual domains like art or learning).
- **Semantic/vector retrieval** — re-evaluate if local FTS5 + path/glob matching measurably falls short on real queries in daily use.

## Next

1. Review handoff quality in daily work. Check whether first actions match the current request and count repeated explanations. Keep version changes and releases subject to maintainer approval.
2. Leave new project types and automatic rewriting of old records out of scope.
