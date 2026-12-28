# MCP Tools & CLI

## MCP Tools

All 15 tool definitions ship with concise English descriptions and MCP `2025-06-18` `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) so compatible clients can distinguish read-only calls from state changes.

| Category | Tools | Annotations | Notes |
| --- | --- | --- | --- |
| Read handoff & state | `handoff_pack`, `handoff_get`, `checkpoint_get` | `readOnlyHint: true` | `handoff_pack` returns layered context, freshness status, 7-day expiring review reminders, active claims, and `expected_revision` |
| Write handoff & state | `checkpoint_put`, `handoff_put`, `checkpoint_promote` | `readOnlyHint: false` | Revision-checked publishing with three-way merge for non-overlapping checkpoint fields; `pin_decisions` accepts optional `expires_at` |
| Multi-agent claims | `work_claim`, `work_release` | `readOnlyHint: false` | Declare modules/files being edited (default 120m TTL) without locking source files |
| Recall & read memory | `recall`, `memory_recent`, `memory_stats` | `readOnlyHint: true` | Local SQLite FTS5 + path-scoped recall (+ feedback multiplier); `ids` supports O(k) batch verification |
| Save & edit memory | `remember`, `memory_update` | `readOnlyHint: false` | Deduplicates identical writes; `supersedes_id` replaces prior decisions; optional `expires_at` review date (`""` clears on update) and `feedback` (`helpful`/`stale`); `memory_update` refuses structured handoff/checkpoint/baseline records |
| Diagnostics & cleanup | `doctor`, `cleanup` | `readOnlyHint: true` / `false` | Health checks (schema, FTS consistency, active singletons, snapshot coverage, expiring memories) and dry-run-by-default soft archival |

### Tool Profiles (`WORKSPACE_MEMORY_TOOL_PROFILE`)

- **`core` (default for both stdio and HTTP, 13 tools)**: `handoff_pack`, `handoff_get`, `handoff_put`, `checkpoint_get`, `checkpoint_put`, `work_claim`, `work_release`, `recall`, `remember`, `memory_update`, `memory_recent`, `memory_stats`, `doctor`.
- **`lite` (5 tools)**: `uvx workspace-memory --lite` exposes `handoff_pack`, `checkpoint_put`, `remember`, `recall`, and `doctor`.
- **`full` (15 tools)**: Set `WORKSPACE_MEMORY_TOOL_PROFILE=full` to also expose `checkpoint_promote` and `cleanup`.

### Look up a decision

- Start with `handoff_pack(project, worktree)`. Supply an absolute worktree for automatic project facts. A question in `query` requests up to two relevant excerpts within the pack budget.
- Use `recall(project="shop", path="src/pay.py", record_usage=false)` to check a file rule without changing usage counts. Use `ids` for full records. Low-overlap paraphrases may miss. Try an original identifier or path.
- Keep evidence in `content`. A short `summary` and a `revisit_when` condition help the next agent decide when to recheck. Each can hold up to 240 characters. For `checkpoint_put`, pair `stage` with `goal` and inspect `skipped_pins`. A past authorization cannot authorize a new action.
- See [pack budgets](pack-format.md), [feedback and cleanup](ops.md#cleanup--removal) and [index maintenance](ops.md#existing-databases-and-search-indexes).

### Project Scoping & Path Matching

- **`recall` scope**: Under stdio, omitting `project` scopes to the current working directory project. Under HTTP (or when no project matches), pass `project` explicitly or set `all_projects=true` (`project` and `all_projects=true` are mutually exclusive).
- **Glob rules**: Matching is case-insensitive. Single `*` and `?` stay inside one path component (`src/pay*.py` matches `src/pay_retry.py`, not `src/payroll/book.py`). Use `**` to match across directories (`src/**/*.py`). Base scores favor exact paths, then single-level globs, recursive globs and directory prefixes. Freshness and feedback also affect ranking.
- **Rebinding paths**: Re-call `remember` with the same `project`, `kind`, `title`, and `content`, plus `replace_paths=true` and the complete new `paths` list (1–12 entries). CLI uses `--replace-paths` with repeated `--path`.
- **Freshness boundary**: Git parsing uses `git status --porcelain=v1 -z -uall` (handles spaces, renames, and non-ASCII paths). Snapshots hash up to 25 dirty files; larger dirty trees explicitly report `unknown` instead of a false green status.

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

# Verify the exact snapshot directory returned by backup
uvx workspace-memory backup --keep 0
uvx workspace-memory backup-restore --snapshot "SNAPSHOT_PATH" --verify-only
```

### Offline Publishing

When MCP is unavailable, publish a reviewed UTF-8 markdown file via CLI:

```sh
uvx workspace-memory handoff_publish --project my-project --file summary.md --expected-revision "REVISION_SHA256"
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

## Resolved pitfalls

After verification, call `memory_update` with only `project`, integer `id`, `resolution="resolve"` and `evidence`. Only active pitfalls qualify. This preserves the original as superseded with an audit trail and removes it from active search, path reminders and pack facts. Inspect via `recall` with IDs and `include_superseded=true`. Use `resolution="reopen"` with new evidence to reverse. CLI equivalents are `pitfall resolve` and `pitfall reopen` with `--project`, `--id` and `--evidence`. Existing board prose and other records remain unchanged.
