# Roadmap

Workspace Memory focuses on one core loop: **switch agents and continue the next step accurately**, using a published `HANDOFF.md` and path-scoped deterministic decisions.

## Scope & Guardrails

- **Stays out of the way**: Static repo conventions belong in `AGENTS.md` / `CLAUDE.md`; user preferences belong in client memory; full session transcripts belong in client search.
- **Non-goals**: No background model rewriting of memory, no mandatory third-party runtime dependencies, no hidden Git branches/worktrees, no cloud sync, and no claiming "hook returned text" equals "model adopted it".
- **Vector defaults**: Retrieval stays local (`WORKSPACE_MEMORY_EMBED=off`) by default. Optional semantic recall supports only OpenAI-compatible `/embeddings` (`WORKSPACE_MEMORY_EMBED=openai`).

## Delivered in v1.3.0 & Unreleased `main`

- Project-scoped `recall` by default (`all_projects=true` / `--all-projects` for cross-project search).
- Five-tool `--lite` mode and clean 13-tool `core` default for both stdio and HTTP.
- English-first MCP schemas with `2025-06-18` annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), English default cards/freshness (`WORKSPACE_MEMORY_LANG=zh` for Chinese), and legacy `dsh-rag` marker compatibility.
- Client setup for Claude Code, Codex, Antigravity, Cursor, and VS Code, plus `init --git-exclude`, ancestor-symlink support, cross-directory linked worktree store sharing, and adaptive CJK/Latin token budgets.
- Complete English documentation under `docs/en/`, `SECURITY.md`, `CONTRIBUTING.md`, and `CHANGELOG.md`.

## Next Verification Goals

1. Record real-session adoption metrics across Claude Code, Codex, Antigravity, Cursor, and VS Code (separating config written, event observed, and model acted on the handoff).
2. Compare `lite` vs `core` vs `full` tool-selection accuracy and prompt overhead on identical tasks.
3. Measure hook startup, Git check, and local FTS5 latency on large monorepos and multi-file patches.
4. Consider dynamic release notes in `release.yml`, full Streamable HTTP session/SSE support, and MCP registry manifests when justified by user demand.
