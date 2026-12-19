# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Language**: **English** | [中文](README_ZH.md)

**Switch coding agents without re-explaining your repository.** Workspace Memory keeps your active handoff in `HANDOFF.md` and surfaces path-bound decisions when Claude Code, Codex, or Antigravity edits matching files — using only the Python 3.10+ standard library and local SQLite.

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

---

## Try It in 30 Seconds (Zero Side Effects)

Run `demo` from anywhere with [uv](https://docs.astral.sh/uv/). It spins up a disposable checkout repo, simulates `SessionStart` + `PreToolUse` path matching + duplicate suppression, and cleans up automatically:

```sh
uvx workspace-memory demo
```

*(Upgrading from an older cached version? Run `uvx --refresh workspace-memory demo` once to refresh your uv cache.)*

---

## Set Up in a Trusted Project (1 Minute)

Run from your project root. Every setup step supports `--dry-run` and can be cleanly reversed with `uninstall` without touching your `HANDOFF.md` or memory database.

```sh
# 1. Configure MCP + native hooks (choose: claude, codex, antigravity, or both for claude+codex)
uvx workspace-memory setup both --dry-run
uvx workspace-memory setup both
# For Antigravity: uvx workspace-memory setup antigravity

# 2. Seed an initial HANDOFF.md from local docs & recent commits (preserves any existing file)
uvx workspace-memory init --dry-run
uvx workspace-memory init

# 3. Verify routes, hooks, and database consistency
uvx workspace-memory doctor --plain
```

Restart your client and approve project/hook trust when prompted. To undo integration at any time:

```sh
uvx workspace-memory uninstall --dry-run
uvx workspace-memory uninstall
```

Want your agents to follow a clean handoff routine automatically? Drop [docs/SKILL.md](docs/SKILL.md) into your client's skills folder.

---

## Why Workspace Memory?

- **Zero Mandatory Dependencies, Zero Background LLM Calls**: Core handoffs, MCP transports (stdio + stateless Streamable HTTP), and SQLite FTS5 search run purely on Python 3.10+ stdlib. No background summarization daemons, no hidden Git branches, no silent rewriting of your notes.
- **Deterministic Path-Scoped Decisions + Git Stale Checks**: Bind gotchas to files or globs (`remember(..., paths=["src/pay*.py"])`) and surface them automatically when editing matching files — with zero embeddings required, per-session deduplication, and `git diff` staleness hints (`[verify: path changed since <sha>]`) when the code moves underneath an old decision.
- **3-State Freshness Traffic Light + 3-Way Auto-Merge**: Every published `HANDOFF.md` anchors a Git/filesystem fingerprint (🟢 fresh / 🔴 stale / ⚪ unknown). When two agents concurrently update non-overlapping fields (`done` vs `validation`), the server 3-way merges cleanly instead of wasting LLM turns on false conflicts.
- **Multi-Client Single-Store Consistency**: Share one local loopback HTTP MCP server (`http://127.0.0.1:8765/mcp`) across Antigravity, Codex, and other clients; `doctor --plain` checks routes and `store_id` to warn you before clients silently split across two databases.

---

## Where It Fits

| Dimension | `AGENTS.md` / `CLAUDE.md` | Client Native Memory | Background-LLM Memory | **Workspace Memory** |
|---|---|---|---|---|
| Best for | Static repo rules & style | Personal chat preferences | Fuzzy long-term recall | **Active handoffs + path-bound decisions** |
| Dependencies | Text editor | Built into one client | External LLM + vector DB | **Python 3.10+ stdlib + local SQLite** |
| Token cost | Loaded every turn | Managed by client | Unpredictable retrieval bloat | **Budgeted pack, max 3 path matches, session dedup** |
| Stale-fact guard | Manual edits | Minimal | High risk of confident drift | **Git freshness traffic light + `[verify]` hints + `supersedes_id`** |
| Multi-agent safety | Manual merge | Single-client silo | Varies | **Work claims, revision locks, 3-way field auto-merge** |

---

## Boundaries & Known Limits

We prefer stating limits upfront rather than hiding them:

- **Single-developer local workflows only**: HTTP listens on `127.0.0.1` loopback, rejects non-loopback `Host` and cross-site requests (optional `DSH_RAG_TOKEN`), and has **no cloud sync** or multi-user hosting.
- **No automatic LLM summaries**: `init` and `Stop` drafts only record deterministic local facts (headings, commits, changed files). Writing the actual goal, validation, and decisions stays with the active agent or human.
- **Antigravity (`agy 1.5.25`) specifics**:
  - `agy` currently loads MCP servers from global `~/.gemini/config/mcp_config.json` or enabled plugins (not project `.agents/mcp_config.json`). Register globally with `agy mcp add` or reuse the local HTTP service.
  - Antigravity's native `PreToolUse` does not guarantee model visibility for allow `reason`, so Workspace Memory queues matched IDs (no raw text persisted), re-verifies they are still active, and injects them via `PreInvocation` `injectSteps` on the next model step. This is a **next-step reminder, not a pre-edit hard blocker**.
- **`Stop` candidate drafts**: Currently generated in local stdio mode only (skipped in HTTP mode); never overwrites manual/archive drafts or published `HANDOFF.md`.
- **Fail-open by design**: Hook errors or offline HTTP servers never block file edits or silently fall back to a different local database.

---

## Shared HTTP Server & Core Workflow

To share one persistent store across multiple clients on the same machine:

```sh
workspace-memory-server --http 127.0.0.1:8765
# Point Streamable HTTP MCP clients to http://127.0.0.1:8765/mcp
# Health check (includes stable store_id): GET http://127.0.0.1:8765/healthz
```

Basic MCP loop (5 tools in `DSH_RAG_TOOL_PROFILE=lite`, 13 in HTTP default `core`, 19 in stdio `full`):
1. **Start**: `handoff_pack(project, worktree)` → layered context, freshness light, active claims, `expected_revision`.
2. **Record decisions**: `remember(project, kind="decision", title, content, paths=["src/pay*.py"], supersedes_id?)`.
3. **Publish**: `checkpoint_put(project, goal, done, next, validation, expected_revision, worktree, actor)`.

---

## Documentation

- [Installation, Clients, Hooks & Privacy](docs/install.md) (includes Antigravity, Codex, Claude Code, DSH, and `DSH_RAG_*` env vars)
- [Handoff Skill Template (`SKILL.md`)](docs/SKILL.md)
- [Roadmap & Acceptance Criteria](docs/roadmap.md)
- [MCP Tools, 3-Way Merge & Offline Publish](docs/tools.md)
- [Architecture & SQLite Schema](docs/design.md)
- [Operations, Backup, Cleanup & Doctor](docs/ops.md)
- [Context Pack Format](docs/pack-format.md)
- [Development & Testing](docs/dev.md)

Licensed under the [MIT License](LICENSE).
