# Architecture & Data Model

## Module Layers

Core modules maintain zero circular imports (enforced by `scripts/check_imports.py`, allowing only `envcfg` as a shared internal import inside the core set), with 4 lightweight runtime packages (`filelock`, `loguru`, `starlette`, `uvicorn`):

| Module(s) | Responsibility |
| --- | --- |
| `src/envcfg.py`, `src/paths.py` | Dual-prefix environment lookup (`WORKSPACE_MEMORY_*` with legacy `DSH_RAG_*` fallback), `lang()` switch (`en` / `zh`), and storage paths |
| `src/server.py`, `src/mcp_schemas.py`, `src/mcp_tools.py`, `src/mcp_handoff_tools.py`, `src/mcp_protocol.py`, `src/transport_http/` | MCP JSON-RPC dispatch, English tool schemas (`lite`=5 / `core`=13 default / `full`=15), Prompts/Resources, `loguru` rotating logs (`mcp.log` + `WARNING+` `errors.log`), and single stateless Streamable HTTP (`2025-06-18`) transport via `Starlette + uvicorn` ASGI |
| `src/wm_onboard.py`, `src/wm_clients.py`, `src/wm_hooks.py`, `src/wm_hook_state.py`, `src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`, reversible client configs (Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, OpenCode), symlink-safe checks, hook deduplication, and deferred queue |
| `src/cli.py`, `src/cli_parser.py`, `src/cli_ops.py`, `scripts/hooks/git-post-commit.py` | CLI entry point, offline publisher, `backup`/`backup-restore`/`sync-from-file`/`snapshot`/`pitfall`/`feedback`/`status` |
| `src/store.py`, `src/store_search.py`, `src/store_handoff.py`, `src/store_pack.py`, `src/store_collab.py`, `src/store_admin.py`, `src/schema.py` | SQLite persistence, local FTS5 + deterministic path/glob search, feedback reranking, handoff publishing, work claims, and Schema v8 migrations |
| `src/merge.py` | Field-level three-way merge engine (zero internal dependencies) |
| `src/projects.py`, `src/handoff_io.py` | Project resolution, registry mapping, revision hashing, marker compatibility (`workspace-memory` and legacy `dsh-rag`), `filelock` cross-process lock, and Windows retry atomic replace |
| `src/freshness.py` | Git/filesystem snapshot capture and three-state freshness evaluation (`fresh` / `stale` / `unknown`) |
| `src/card.py` | Bilingual deterministic card rendering, adaptive CJK/Latin token estimation, bloat guards, and context pack assembly |
| `src/backup_ops.py`, `src/cleanup.py`, `src/doctor.py` | Verified backup/mirror/restore, dry-run-by-default cleanup, and health diagnostics |

## Read/Write & Concurrency Model

- **Single published truth**: When a project directory exists, `<repo>/HANDOFF.md` is the cross-client published state. `handoff_get` and `handoff_pack` read it first; missing project directories fall back to SQLite and export to `WORKSPACE_MEMORY_HANDOFFS_ROOT`.
- **Stateless Streamable HTTP**: `initialize` omits `Mcp-Session-Id` by default and stale/unknown `Mcp-Session-Id` headers are ignored so server restarts never break long-lived MCP clients (set `WORKSPACE_MEMORY_HTTP_STRICT_SESSION=1` to opt into stateful session enforcement).
- **Atomic writes & locking**: `checkpoint_put`, `checkpoint_promote`, and local `Stop` drafts share the path-derived `handoff_lock` and in-process `_lock`, verifying SHA-256 revisions and performing disjoint-field three-way merges. Unmanaged `HANDOFF.md` files are always left untouched.

## Hook Isolation

- **Content-free diagnostics (`*.hooks.sqlite3`)**: Stored separately from `memory.db`, holding only hashed session keys, decision fingerprints (`seen`, 7-day TTL), aggregate counters (`activity`), and Antigravity pending integer memory IDs (`pending_refs`, 10-minute TTL bound to `store_key`).
- **Fail-open retry**: Antigravity `PreInvocation` re-validates queued IDs as `active` and runs `git diff --quiet <source_commit> -- <path>` before marking them `seen`; transient disconnects preserve the queue and never block edits.

## SQLite Schema (v8)

Schema v8 enforces engine-level consistency: partial unique index `uniq_mem_active_singleton` (at most one `active` `handoff`/`checkpoint` per project), triggers `trg_memories_inactive_del_vec` and `trg_memories_del_cleanup`. Connections enable `PRAGMA temp_store=MEMORY` and `PRAGMA foreign_keys=ON`. Existing `vectors`, `sessions`, `pages`, and `chunks` tables remain untouched for backward compatibility with existing v8 databases.

| Table | Contents |
| --- | --- |
| `meta` | `schema_version` and stable `store_id` |
| `projects` | Project names, directory records, and archive flags |
| `memories` | Handoffs, checkpoints, decisions, pitfalls, facts, todos, session summaries (`active` / `superseded` / `draft` / `archived`) |
| `memories_fts` | FTS5 full-text index (CJK bigram + ASCII tokenization) |
| `handoff_snapshots` | Published revision fingerprints (`project + revision`) |
| `work_claims` | Multi-agent active work declarations with TTL |

## Local Retrieval

Retrieval is purely local with zero external API calls: SQLite FTS5 (`tokenize_zh`: CJK bigrams + ASCII/identifier tokens, BM25) plus deterministic exact/glob path scoring (`exact > glob/dir`), expiry/noise de-weighting, and retrieval feedback multipliers (`helpful`/`stale`, `0.45x`–`1.30x`). Unrelated queries cleanly return empty results.

Context pack ordering and budget trimming are documented in [pack-format.md](pack-format.md).
