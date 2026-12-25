# MCP Tools, CLI & Page Layer

## MCP Tools

All 19 tool definitions ship with concise English descriptions and MCP `2025-06-18` `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) so compatible clients can distinguish read-only calls from state changes.

| Category | Tools | Annotations | Notes |
| --- | --- | --- | --- |
| Read handoff & state | `handoff_pack`, `handoff_get`, `checkpoint_get` | `readOnlyHint: true` | `handoff_pack` returns layered context, freshness status, 7-day expiring review reminders, active claims, and `expected_revision` |
| Write handoff & state | `checkpoint_put`, `handoff_put`, `checkpoint_promote` | `readOnlyHint: false` | Revision-checked publishing with three-way merge for non-overlapping checkpoint fields; `pin_decisions` accepts optional `expires_at` |
| Multi-agent claims | `work_claim`, `work_release` | `readOnlyHint: false` | Declare modules/files being edited (default 120m TTL) without locking source files |
| Recall & read memory | `recall`, `memory_recent`, `memory_stats` | `readOnlyHint: true` | Local FTS5 + path-scoped recall (+ optional OpenAI-compatible vectors & feedback multiplier); `ids` supports O(k) batch verification; `memory_stats` shows pending async embedding queue count |
| Save & edit memory | `remember`, `memory_update` | `readOnlyHint: false` | Deduplicates identical writes; `supersedes_id` replaces prior decisions; optional `expires_at` review date (`""` clears on update) and `feedback` (`helpful`/`stale`); `memory_update` refuses structured handoff/checkpoint/baseline records |
| Diagnostics & maintenance | `doctor`, `cache_stats` | `readOnlyHint: true` | Health checks (incl. v8 singletons, stale vectors, snapshot coverage, expiring memories) and DSH cache hit statistics |
| Cleanup & archive | `cleanup`, `archive_sessions` | `readOnlyHint: false` | Dry-run-by-default soft archival (incl. `neverUsedOld.items` and `staleFeedback`) and optional DSH session summarization |
| Long-doc page layer | `pages_search`, `pages_index` | `readOnlyHint: true` | Paragraph-level doc search and index summaries |

### Tool Profiles (`WORKSPACE_MEMORY_TOOL_PROFILE`)

- **`core` (default for both stdio and HTTP, 13 tools)**: `handoff_pack`, `handoff_get`, `handoff_put`, `checkpoint_get`, `checkpoint_put`, `work_claim`, `work_release`, `recall`, `remember`, `memory_update`, `memory_recent`, `memory_stats`, `doctor`.
- **`lite` (5 tools)**: `uvx workspace-memory --lite` exposes `handoff_pack`, `checkpoint_put`, `remember`, `recall`, and `doctor`.
- **`full` (19 tools)**: Set `WORKSPACE_MEMORY_TOOL_PROFILE=full` to enable DSH tools (`archive_sessions`, `cache_stats`), `checkpoint_promote`, `cleanup`, and the page layer (`pages_index`, `pages_search`).

### Project Scoping & Path Matching

- **`recall` scope**: Under stdio, omitting `project` scopes to the current working directory project. Under HTTP (or when no project matches), pass `project` explicitly or set `all_projects=true` (`project` and `all_projects=true` are mutually exclusive).
- **Glob rules**: Matching is case-insensitive. Single `*` and `?` stay inside one path component (`src/pay*.py` matches `src/pay_retry.py`, not `src/payroll/book.py`). Use `**` to match across directories (`src/**/*.py`). Exact file rules outrank globs and directories.
- **Rebinding paths**: Re-call `remember` with the same `project`, `kind`, `title`, and `content`, plus `replace_paths=true` and the complete new `paths` list (1–12 entries). CLI uses `--replace-paths` with repeated `--path`.
- **Freshness boundary**: Git parsing uses `git status --porcelain=v1 -z -uall` (handles spaces, renames, and non-ASCII paths). Snapshots hash up to 25 dirty files; larger dirty trees explicitly report `unknown` instead of a false green status.

### Keyword + Path (`off`) vs. Hybrid Vector (`openai`)

- **Default (`EMBED=off`)**: `recall` runs local SQLite FTS5 (CJK bigrams + ASCII tokens) plus deterministic path/ID matching—zero network calls, clean empty results on unrelated queries, and identical Hook behavior.
- **Optional (`EMBED=openai`)**: Adds OpenAI-compatible `/embeddings` cosine search fused via `RRF` (`k=60`) with FTS5 and path scoring. Helps paraphrased `recall(query=...)` and `pages_search`, at the cost of endpoint RTT, data egress (unless using loopback Ollama/vLLM), and occasional weak top-1 matches on unrelated queries. Hooks and `path=`/`ids=` lookups never depend on vectors. See [design.md](design.md#retrieval-modes-keyword-vs-vector) for the full trade-off table.

### Revision Checks & Publication Status

`expected_revision` is the SHA-256 hex digest of `HANDOFF.md` bytes (pass `missing` on first publish).

| `publication.status` | Meaning |
| --- | --- |
| `synced` | Written successfully (including automatic three-way merges of disjoint fields) |
| `manual` | Stored in SQLite; existing unmanaged `HANDOFF.md` was preserved untouched |
| `conflict` | Overlapping concurrent edit; re-read latest `HANDOFF.md`, merge, and retry with the new revision |
| `failed` | File write failed; published file and draft are preserved for retry |

### Common CLI Commands

```sh
uvx workspace-memory --version
uvx workspace-memory demo
uvx workspace-memory init --dry-run
uvx workspace-memory init --git-exclude
uvx workspace-memory resume
uvx workspace-memory resume --path src/pay.py
uvx workspace-memory resume --full
uvx workspace-memory recall --path src/pay.py
uvx workspace-memory doctor --plain
uvx workspace-memory status --stats --plain

# v1.5 feedback, low-frequency review & portable bundles
python src/cli.py feedback --id 123 --rating helpful   # or stale
python src/cli.py cleanup --stale-feedback             # dry-run; add --apply to soft-archive
python src/cli.py export --project my-project --output my-project.bundle.json
python src/cli.py import --file my-project.bundle.json --dry-run
python src/cli.py import --file my-project.bundle.json --write-handoff
```

`export` redacts home directory paths and `Bearer`/`sk-`/`gh*_`/`AIza` token patterns by default (`--no-redact` disables scrubbing; `--include-superseded` includes superseded items). `import` is idempotent and supports `--project` renaming.

### Offline Publishing

When MCP is unavailable, publish a reviewed UTF-8 markdown file via CLI:

```sh
uvx workspace-memory handoff_publish --project my-project --file summary.md --expected-revision <sha256>
```

### Page Layer

```sh
uvx workspace-memory pages --project my-project --dir path/to/docs
uvx workspace-memory pages --project my-project --limit 20
uvx workspace-memory pages --project my-project --query "what to verify before release"
```

## MCP Prompts & Resources

Both stdio and Streamable HTTP expose standard MCP `prompts` and `resources` capabilities so hookless clients can trigger handoff workflows natively:

- **Prompts** (`prompts/list`, `prompts/get`):
  - `resume` (optional args: `project`, `budget_tokens`) — injects the live `handoff_pack` when resolvable, instructs freshness verification, and asks the agent to continue from `next`.
  - `handoff` (optional args: `project`, `actor`) — embeds the detected `expected_revision` and guides a safe `checkpoint_put` with conflict preservation.
  - `remember-rule` (optional args: `project`, `path`, `topic`) — guides saving a durable path-scoped decision or pitfall via `remember`.
- **Resources** (`resources/list`, `resources/templates/list`, `resources/read`):
  - `workspace-memory://projects/{project}/handoff` — published `HANDOFF.md` markdown.
  - `workspace-memory://projects/{project}/pack` — layered context pack with Git freshness status and active claims.
  - `workspace-memory://projects/{project}/decisions` — active path-scoped decisions and pitfalls.
