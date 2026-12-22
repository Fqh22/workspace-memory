# Changelog

All notable changes to Workspace Memory are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.4.1] - 2026-12-22

### Added
- Optional `pin_decisions` parameter on `checkpoint_put` to persist path-scoped decisions/pitfalls alongside handoff updates in one call.
- Offline `project merge <old> <new>` and `project register <name> <path>` CLI commands, plus unregistered subproject `HANDOFF.md` hints.
- Regression suite `scripts/selftest_v141.py` covering `v1.4.1` reliability, 3-way merge, freshness, storage, and HTTP fixes.

### Changed
- Freshness checks now scope to subproject subdirectories inside parent Git repositories, extend stat-fingerprinted tracking up to 500 dirty files, and cap stored `dirty_files` lists to prevent snapshot bloat.
- `mcp.log` and `watch_archive.py` now rotate automatically, silence noisy `GET /mcp` 405 and `GET /.well-known/*` 404 probes (enable with `WORKSPACE_MEMORY_HTTP_DEBUG=1`), and log compact body-free `call tool=... project=... status=... ms=...` summaries.
- HTTP server now runs periodic passive WAL checkpoints, prunes old `superseded` handoffs per project, validates `Mcp-Session-Id`, supports `Transfer-Encoding: chunked`, enforces a 4 MB request body limit with 60s socket timeout, and suppresses harmless client disconnect tracebacks.
- `work_claim` now renews existing active claims for the same `(project, actor, worktree)`, reports overlapping path claims, and persists expired claims as `expired`.

### Fixed
- Release `claim_id`, capture freshness snapshots, and report explicit status when `checkpoint_put` targets a manual `HANDOFF.md` instead of silently skipping cleanup.
- Recognize sliding-window head eviction in 3-way auto-merge (`_is_pure_append`), prevent concurrent deletions from being silently resurrected, guard manual boards from auto-merge, and attach per-field conflict diffs to `HandoffConflict`.
- Exclude derived `checkpoint#*` mirror `handoff` rows from `missing_vectors()`, `stats()`, and `scripts/reembed.py`.
- Resolve real registered subdirectory paths in `sync_projects()` via `project_dir()` and ignore temporary directory prefixes.
- Avoid mid-word/mid-path truncation in `_shrink_card()` and point the `authority=off` hint to `recall(project=...)` instead of `HANDOFF.md`.
- Write `HANDOFF.md` before committing SQLite in `put_handoff()` / `checkpoint_put()` so disk write failures cannot leave SQLite diverged; save publish snapshots inside the handoff lock in `promote_draft()` and CLI publish paths.
- Guard `embed.py` cache with a lock, invalidate cross-process `_vec_cache` via SQLite `PRAGMA data_version`, keep FTS symmetric on `cleanup` / `restore_memory` / `revive`, clean up snapshots/claims/projects in `delete_project()` even with 0 memories, fix `resources/read(decisions)` filtering with `recent_by_kinds()`, forward `expected_revision` in `plugin/index.js`, and prefer checkout `pyproject.toml` in `SERVER_VERSION` so stale `*.egg-info` cannot shadow source versions.

## [1.4.0] - 2026-12-21

### Added
- MCP `prompts` (`resume`, `handoff`, `remember-rule`) and `resources` (`workspace-memory://projects/{project}/handoff`, `.../pack`, `.../decisions`) over both stdio and Streamable HTTP.
- Project-local `setup` / `uninstall` / `doctor --plain` support for Gemini CLI (`.gemini/settings.json`) and OpenCode (`opencode.json`).
- Standard `agentskills.io` skill at `skills/workspace-memory-handoff/SKILL.md` (compatible with `npx skills add Fqh22/workspace-memory`; mirrored at `docs/SKILL.md`).
- Full client compatibility guides (`docs/en/clients.md`, `docs/clients.md`) with one-click VS Code and Cursor install badges, copy-paste configs for Claude Desktop, Windsurf, Cline/Roo Code, and Zed, and an honest per-client verification status matrix.
- GitHub Issue templates (bug report, client compatibility/adoption report, feature request), PR template, Dependabot config, and cross-platform CI matrix (`ubuntu`, `macos`, `windows`).
- `scripts/selftest_ecosystem.py` validating MCP Prompts/Resources, Gemini CLI/OpenCode setup, Skill frontmatter, registry manifests, install badge payloads, community templates, English defaults, and doc anchor consistency.
- Dedicated **Keyword vs. Vector** retrieval comparison docs in `docs/en/design.md`, `docs/design.md`, `docs/en/tools.md`, `docs/tools.md`, `README.md`, and `README_ZH.md` (covering FTS5, RRF `k=60`, paraphrase recall, unrelated-query false positives, latency/privacy, maintenance, and `numpy` acceleration).
- Storefront polish in `README.md` / `README_ZH.md` with a real collapsible `resume --path src/pay.py` output preview, clear hook vs. hookless wording, daily workflow summary, and refreshed English repository `HANDOFF.md`, `AGENTS.md`, and `requirements.txt`.
- Remaining English defaults polish across `embed.py`, `cleanup.py`, `pages.py`, `store_handoff.py`, `cli.py`, `wm_onboard.py`, and `server.py` (with full `WORKSPACE_MEMORY_LANG=zh` compatibility).
- Updated GitHub Actions workflows to `checkout@v7`, `setup-python@v7`, `setup-node@v7`, `upload-artifact@v7`, and `download-artifact@v8`.
- Official MCP Registry manifest (`server.json`, schema `2025-12-11`) and PyPI ownership marker in `README.md`.
- Full English default output across MCP tool responses, JSON-RPC errors, conflict merge hints, `doctor`, and `memory_stats` (`WORKSPACE_MEMORY_LANG=zh` retains full Chinese output).
- Streamable HTTP `2025-06-18` header/negotiation support: `MCP-Protocol-Version` response header, bounded optional `Mcp-Session-Id` tracking with `DELETE /mcp` cleanup, and single-event SSE responses when `Accept` explicitly requests `text/event-stream` without `application/json`.
- Full English documentation under `docs/en/` (`install.md`, `tools.md`, `design.md`, `ops.md`, `pack-format.md`, `roadmap.md`, `dev.md`).
- English MCP tool descriptions, `SERVER_INSTRUCTIONS`, and MCP 2025-06-18 `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) on all 19 tools.
- Language setting `WORKSPACE_MEMORY_LANG` (`en` default, `zh` supported) for rendered `HANDOFF.md`, context packs, freshness status, and active claims.
- `cursor` (`.cursor/mcp.json`) and `vscode` (`.vscode/mcp.json`) support in `setup`, `uninstall`, and `doctor --plain`.
- `init --git-exclude` flag to add `HANDOFF.md` idempotently to `.git/info/exclude` for local-only use.
- Standard community files: `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and expanded PyPI metadata in `pyproject.toml`.
- `scripts/selftest_mainstream.py` and `scripts/selftest_defaults.py` covering defaults, annotations, bilingual compatibility, symlinks, worktrees, and OpenAI-compatible embeddings.

### Changed
- **Vectors default to `off`** across both installed CLI and source runs. When enabled (`WORKSPACE_MEMORY_EMBED=openai`), OpenAI-compatible `/embeddings` is the only supported vector format (with dedicated `WORKSPACE_MEMORY_EMBED_API_KEY` winning over `OPENAI_API_KEY`, optional `EMBED_DIM` without fake `@1536` tags, and loopback no-key support).
- **Default stdio tool profile changed to `core`** (13 general tools, aligned with HTTP); use `--lite` for 5 tools or `WORKSPACE_MEMORY_TOOL_PROFILE=full` for all 19 including DSH tools.
- New managed `HANDOFF.md` cards use `<!-- workspace-memory: ... -->` markers and clean titles while remaining 100% compatible with legacy `<!-- dsh-rag: ... -->` Chinese cards.
- Managed MCP server registrations omit `--offline` (`["workspace-memory"]`) to avoid failing on fresh team clones or cleared caches; legacy `["--offline", "workspace-memory"]` entries remain accepted for upgrade/uninstall. High-frequency hooks keep `uvx --offline`.
- Adaptive token estimation in `src/card.py` (~1.6 chars/token for CJK, ~4.0 chars/token for Latin/code) replaces the fixed CJK-only ratio.
- `WORKSPACE_MEMORY_*` environment variable aliases work alongside legacy `DSH_RAG_*` names (new prefix wins, without overwriting legacy values).
- Linked git worktrees in different parent directories now share the main repository's default data directory anchor.
- `SERVER_VERSION` now reads package metadata dynamically via `importlib.metadata.version`.

### Fixed
- Avoid blocking reverse-DNS lookups (`socket.getfqdn()`) on HTTP server startup (fixes 5s+ loopback bind stalls on macOS 15+).
- Allow symlinked ancestor directories (common on macOS `/var -> /private/var` and Linux data mounts) in `wm_clients.py` and `wm_onboard.py` while still refusing symlinks inside the repository root.
- Guard `store_search.py` against mixed-dimension vectors in the NumPy path.
- Remove unused legacy `src/platform_info.py`.

### Removed
- Hardcoded Zhipu and local `fastembed` embedding backends (replaced by unified OpenAI-compatible `/embeddings`).

## [1.3.0] - 2026-12-20

- Scoped `recall` to the current project by default (explicit `all_projects=true` / `--all-projects` for cross-project search).
- Added `--lite` five-tool stdio mode, `init --goal/--next/--question`, `resume --path/--full`, and `demo`.
- Improved freshness verification for non-ASCII/renamed Git files and large dirty trees (25-file hash cap with `unknown` fallback).
- Added batched Antigravity `PreInvocation` reminder delivery and duplicate/conflict registration diagnostics.
- Disabled `last_pack.txt` debug copy by default in installed mode.

## [1.2.1] - 2026-12-19

- Unified HTTP routing, decision `source_commit` tracking, `supersedes_id` reactivation, and safe `Stop` drafts.

## [1.2.0] - 2026-12-19

- Added reversible `setup` / `uninstall` for Claude Code, Codex, and Antigravity plus session-aware hooks and `status --stats`.

## [1.1.0] - 2026-12-19

- Added PyPI distribution (`uvx workspace-memory`), loopback HTTP DNS-rebinding/CSRF guards, and offline wheel acceptance tests.

## [1.0.0] - 2026-12-18

- First standalone release of Workspace Memory with revision-checked `HANDOFF.md` publishing, three-way checkpoint merges, freshness checks, and work claims.
