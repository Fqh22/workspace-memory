# Architecture & Data Model

## Module Layers

Core modules maintain zero circular imports (enforced by `scripts/check_imports.py`, allowing only `envcfg` as a shared internal import inside the core set), with 5 lightweight runtime packages (`filelock`, `httpx`, `loguru`, `starlette`, `uvicorn`):

| Module(s) | Responsibility |
| --- | --- |
| `src/envcfg.py` | Dual-prefix environment lookup (`WORKSPACE_MEMORY_*` with legacy `DSH_RAG_*` fallback) and `lang()` switch (`en` / `zh`) |
| `src/server.py`, `src/mcp_schemas.py`, `src/mcp_tools.py`, `src/transport_http.py` | MCP JSON-RPC dispatch, English tool schemas with `annotations`, Prompts/Resources, `loguru` rotating logs (`mcp.log` + `WARNING+` `errors.log`), and Streamable HTTP (`2025-06-18`) transport via `Starlette + uvicorn` ASGI (`LocalThreadingHTTPServer` fallback) |
| `src/wm_onboard.py`, `src/wm_clients.py`, `src/wm_hooks.py`, `src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`, reversible client configs (Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, OpenCode), symlink-safe checks, hook deduplication, and deferred queue |
| `src/cli.py`, `scripts/hooks/git-post-commit.py` | CLI entry point, offline publisher, `export`/`import`/`feedback`, `status` helper, and optional post-commit hook |
| `src/store.py`, `src/store_search.py`, `src/store_handoff.py`, `src/store_collab.py`, `src/schema.py` | SQLite persistence, background async embedding queue (`WORKSPACE_MEMORY_ASYNC_EMBED=1`), FTS5/path/ID/vector search, feedback reranking, handoff publishing, work claims, and Schema v8 migrations |
| `src/bundle.py` | Portable project export/import bundle (`workspace-memory-bundle/v1` JSON with default path/secret redaction and idempotent import) |
| `src/merge.py` | Field-level three-way merge engine (zero internal dependencies) |
| `src/projects.py` | Project resolution, registry mapping, revision hashing, marker compatibility (`workspace-memory` and legacy `dsh-rag`), `filelock` cross-process lock, and Windows retry atomic replace |
| `src/freshness.py` | Git/filesystem snapshot capture and three-state freshness evaluation (`fresh` / `stale` / `unknown`) |
| `src/card.py` | Bilingual deterministic card rendering, adaptive CJK/Latin token estimation, bloat guards, and context pack assembly |
| `src/embed.py` | Optional OpenAI-compatible `/embeddings` client (`httpx` pooled client, defaults to `off`) |
| `src/archive.py`, `scripts/watch_archive.py`, `plugin/` | Optional DSH session archiver and web panel |

## Read/Write & Concurrency Model

- **Single published truth**: When a project directory exists, `<repo>/HANDOFF.md` is the cross-client published state. `handoff_get` and `handoff_pack` read it first; missing project directories fall back to SQLite and export to `WORKSPACE_MEMORY_HANDOFFS_ROOT`.
- **Managed markers & compatibility**: New managed cards write `<!-- workspace-memory: ... -->` markers and English headers by default (or Chinese with `WORKSPACE_MEMORY_LANG=zh`). Existing legacy `<!-- dsh-rag: ... -->` Chinese cards continue to parse and upgrade cleanly instead of being misclassified as manual cards.
- **Atomic writes & locking**: `checkpoint_put`, `checkpoint_promote`, and local `Stop` drafts share the path-derived `handoff_lock` and in-process `_lock`, verifying SHA-256 revisions and performing disjoint-field three-way merges. Unmanaged `HANDOFF.md` files are always left untouched.

## Hook Isolation

- **Content-free diagnostics (`*.hooks.sqlite3`)**: Stored separately from `memory.db`, holding only hashed session keys, decision fingerprints (`seen`, 7-day TTL), aggregate counters (`activity`), and Antigravity pending integer memory IDs (`pending_refs`, 10-minute TTL bound to `store_key`).
- **Fail-open retry**: Antigravity `PreInvocation` re-validates queued IDs as `active` and runs `git diff --quiet <source_commit> -- <path>` before marking them `seen`; transient disconnects preserve the queue and never block edits.

## SQLite Schema (v8)

Schema v8 enforces engine-level consistency: partial unique index `uniq_mem_active_singleton` (at most one `active` `handoff`/`checkpoint` per project), triggers `trg_memories_inactive_del_vec` (deletes vectors when status transitions to `superseded`/`archived`) and `trg_memories_del_cleanup` (cleans vectors and nulls session references on delete). Connections enable `PRAGMA temp_store=MEMORY` and `PRAGMA foreign_keys=ON`.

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

## Retrieval Modes: Keyword vs. Vector

Workspace Memory keeps vectors **off by default** (`WORKSPACE_MEMORY_EMBED=off`) and supports OpenAI-compatible `/embeddings` (`WORKSPACE_MEMORY_EMBED=openai`) as the sole optional vector format.

| Dimension | Local Keyword + Path (`EMBED=off`, default) | Hybrid Vector + Keyword + Path (`EMBED=openai`) |
| --- | --- | --- |
| **Mechanism** | SQLite FTS5 (`tokenize_zh`: CJK bigrams + ASCII/identifier tokens, BM25) + deterministic exact/glob path scoring + feedback multiplier (`helpful`/`stale`, `0.45x`–`1.30x`) | SQLite FTS5 + cosine similarity over OpenAI-compatible `/embeddings`, fused with Reciprocal Rank Fusion (`RRF`, `k=60`) + deterministic path scoring + kind reranking (`changelog`/`session` de-weighted) + feedback multiplier (`helpful`/`stale`) |
| **Hooks & `handoff_pack`** | Identical — relies solely on `HANDOFF.md` and deterministic path/glob matching (`exact > glob/dir`) | Identical — hooks and `handoff_pack` never call embeddings |
| **Exact terms, symbols, filenames, error codes** | Fast, exact, and deterministic | Same strengths via FTS5 branch |
| **Paraphrased / synonym `recall(query=...)` & `pages_search`** | Can miss when the query shares no tokens with stored text (e.g. saved *"Reuse idempotency key on retry"* vs. queried *"prevent duplicate billing"*) | Bridges synonyms and paraphrases across natural-language queries |
| **Unanswerable / unrelated queries** | Cleanly returns empty when no token overlaps | Cosine similarity always yields a nearest neighbor, so unrelated queries can return weak top-1 matches unless scoped tightly by `project` |
| **Network, privacy, latency & cost** | Zero external requests, zero extra latency/cost, fully offline | Sends stored/queried text to the configured `/embeddings` endpoint (or loopback Ollama/vLLM with no key required); adds RTT and fails open to FTS5 on errors |
| **Maintenance & acceleration** | Zero maintenance | Vectors are isolated by model tag (`openai/<model>` or `openai/<model>@<dim>`); changing model or dimensions requires `scripts/reembed.py` (use `scripts/backfill_vectors.py` for prior offline rows). Optional `pip install workspace-memory[vectors]` (`numpy`) accelerates cosine scans; otherwise uses pure stdlib `array`/`math` |

**When to choose each**:
- **Stay on `off` (recommended default)** for daily coding handoffs, path-scoped reminders, exact symbol/file/error lookups, and strict offline or privacy-sensitive repositories.
- **Enable `openai`** (preferring a local loopback endpoint like Ollama/vLLM when privacy matters) when maintaining a large cross-session knowledge base and relying heavily on paraphrased natural-language `recall(query=...)` or `pages_search`.

Context pack ordering and budget trimming are documented in [pack-format.md](pack-format.md).
