# Architecture & Data Model

## Module Layers

Core modules use only the Python 3.10+ standard library with zero circular imports (enforced by `scripts/check_imports.py`, allowing only `envcfg` as a shared internal import inside the core set):

| Module(s) | Responsibility |
| --- | --- |
| `src/envcfg.py` | Dual-prefix environment lookup (`WORKSPACE_MEMORY_*` with legacy `DSH_RAG_*` fallback) and `lang()` switch (`en` / `zh`) |
| `src/server.py`, `src/mcp_schemas.py`, `src/mcp_tools.py`, `src/transport_http.py` | MCP JSON-RPC dispatch, English tool schemas with `annotations`, handlers, and stateless loopback HTTP transport |
| `src/wm_onboard.py`, `src/wm_clients.py`, `src/wm_hooks.py`, `src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`, reversible client configs (Claude Code, Codex, Antigravity, Cursor, VS Code), symlink-safe checks, hook deduplication, and deferred queue |
| `src/cli.py`, `scripts/hooks/git-post-commit.py` | CLI entry point, offline publisher, `status` helper, and optional post-commit hook |
| `src/store.py`, `src/store_search.py`, `src/store_handoff.py`, `src/store_collab.py`, `src/schema.py` | SQLite persistence, FTS5/path/ID/vector search, handoff publishing, work claims, and schema migrations |
| `src/merge.py` | Field-level three-way merge engine (zero internal dependencies) |
| `src/projects.py` | Project resolution, registry mapping, revision hashing, marker compatibility (`workspace-memory` and legacy `dsh-rag`), and cross-process file lock |
| `src/freshness.py` | Git/filesystem snapshot capture and three-state freshness evaluation (`fresh` / `stale` / `unknown`) |
| `src/card.py` | Bilingual deterministic card rendering, adaptive CJK/Latin token estimation, bloat guards, and context pack assembly |
| `src/embed.py` | Optional OpenAI-compatible `/embeddings` client (defaults to `off`) |
| `src/archive.py`, `scripts/watch_archive.py`, `plugin/` | Optional DSH session archiver and web panel |

## Read/Write & Concurrency Model

- **Single published truth**: When a project directory exists, `<repo>/HANDOFF.md` is the cross-client published state. `handoff_get` and `handoff_pack` read it first; missing project directories fall back to SQLite and export to `WORKSPACE_MEMORY_HANDOFFS_ROOT`.
- **Managed markers & compatibility**: New managed cards write `<!-- workspace-memory: ... -->` markers and English headers by default (or Chinese with `WORKSPACE_MEMORY_LANG=zh`). Existing legacy `<!-- dsh-rag: ... -->` Chinese cards continue to parse and upgrade cleanly instead of being misclassified as manual cards.
- **Atomic writes & locking**: `checkpoint_put`, `checkpoint_promote`, and local `Stop` drafts share the path-derived `handoff_lock` and in-process `_lock`, verifying SHA-256 revisions and performing disjoint-field three-way merges. Unmanaged `HANDOFF.md` files are always left untouched.

## Hook Isolation

- **Content-free diagnostics (`*.hooks.sqlite3`)**: Stored separately from `memory.db`, holding only hashed session keys, decision fingerprints (`seen`, 7-day TTL), aggregate counters (`activity`), and Antigravity pending integer memory IDs (`pending_refs`, 10-minute TTL bound to `store_key`).
- **Fail-open retry**: Antigravity `PreInvocation` re-validates queued IDs as `active` and runs `git diff --quiet <source_commit> -- <path>` before marking them `seen`; transient disconnects preserve the queue and never block edits.

## SQLite Schema (v7)

| Table | Contents |
| --- | --- |
| `meta` | `schema_version` and stable `store_id` |
| `projects` | Project names, directory records, and archive flags |
| `memories` | Handoffs, checkpoints, decisions, pitfalls, facts, todos, session summaries (`active` / `superseded` / `draft` / `archived`) |
| `sessions` | Optional DSH session ledger and compaction metrics |
| `vectors` | Embedding vectors isolated by model string (empty when `EMBED=off`) |
| `memories_fts` | FTS5 full-text index (CJK bigram + ASCII tokenization) |
| `pages`, `chunks` | Long-document page summaries and searchable chunks |
| `handoff_snapshots` | Published revision fingerprints (`project + revision`) |
| `work_claims` | Multi-agent active work declarations with TTL |
