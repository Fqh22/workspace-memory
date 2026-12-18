# Workspace Memory

> **Language**: **English** | [中文](README_ZH.md)

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**A local-first, zero-dependency MCP server for cross-client AI coding handoffs, multi-agent collision prevention, and path-scoped decision memory.**

Built for developers who juggle multiple coding agents and clients (**Claude Code, Codex, Antigravity, Grok Build, Cursor, Windsurf, DeepSeek Harness**, etc.) across sessions and Git worktrees:
- Hand off active project state cleanly across tools and models via a single structured `HANDOFF.md` + MCP pack;
- Prevent multi-agent collisions with real-time Git freshness traffic lights, TTL work claims, and server-side **3-way field-level auto-merge**;
- Run 100% locally on **Python 3.10+ stdlib alone** — no vector DB, no cloud account, no mandatory API keys.

---

## Key Features (v1.0.0)

- **Zero Mandatory Dependencies**: Core handoffs, MCP transports (stdio + stateless Streamable HTTP), and SQLite FTS5 search run purely on Python's standard library. Standard `pyproject.toml` packaging (`workspace-memory` / `workspace-memory-server`), with `numpy` and `zstandard` as optional accelerators.
- **Server-Side 3-Way Field-Level Auto-Merge**: When two agents holding the same `expected_revision` concurrently update non-overlapping fields (e.g. Agent A appends `done`, Agent B appends `validation`), the server automatically 3-way merges using the ancestor snapshot and publishes cleanly — eliminating wasted conflict-retry LLM turns. Only genuine same-field scalar or destructive list conflicts are rejected.
- **Path-Scoped Decision Memory (Zero-Vector Recall)**: Bind decisions or pitfalls to code paths/globs with `remember(..., paths=["src/store*.py", "app_core/memory"])`, and retrieve them deterministically via `recall(..., path="src/store_search.py")` without embeddings or API calls.
- **3-State Workspace Freshness Traffic Light**: Anchors Git/filesystem fingerprints on every `synced` handoff (excluding `HANDOFF.md` itself). Reading `handoff_pack` or running `cli.py status` reports 🟢 fresh / 🔴 stale (with changed-file summary) / ⚪ unknown (diverged worktrees never get a false green light).
- **Multi-Agent Work Claims & Anti-Drift Guardrails**: `work_claim` / `work_release` let agents declare active modules (2h default TTL, auto-released on `checkpoint_put`); warns gently on unregistered project names; HTTP mode defaults to a lean `core` tool profile (13 tools) to save prompt tokens.
- **Clean Modular Architecture**: Protocol dispatch, declarative schemas, handlers, HTTP transport, 3-way merge, and search/handoff/collab stores are cleanly decoupled and CI-guarded for zero circular imports.

---

## Quick Start

Requires Git and Python 3.10+.

### Option 1: Stateless HTTP MCP (Recommended, Zero Dependencies)

```bash
git clone https://github.com/Fqh22/workspace-memory.git
cd workspace-memory

# Point to your projects parent directory if cloned standalone
# export DSH_RAG_PROJECTS_ROOT=/path/to/your/projects

python src/server.py --http 127.0.0.1:8765
```

Or install as a standard editable CLI package:

```bash
pip install -e .          # zero third-party dependencies
# pip install -e ".[all]" # optional: numpy vector acceleration + zstandard
workspace-memory-server --http 127.0.0.1:8765
```

Point any Streamable HTTP MCP client to `http://127.0.0.1:8765/mcp` (health check: `GET http://127.0.0.1:8765/healthz`).

> **Defaults & Scope Notes**
> - **Projects Root**: Defaults to the **parent directory** of this repository (treating sibling folders as projects). If cloned standalone (e.g. under `~/Downloads`), set `DSH_RAG_PROJECTS_ROOT=/path/to/your/code`.
> - **Offline & Keyless**: `DSH_RAG_EMBED` defaults to `zhipu`, gracefully falling back to local FTS5 + path-scoped recall when no API key is configured. Set `DSH_RAG_EMBED=off` for silent offline mode.
> - **No DSH Required**: Originally named `dsh-rag`, environment variables keep the `DSH_RAG_*` prefix for backward compatibility. HTTP mode hides all DSH-specific tools by default and works with any MCP client.
> - **Scope**: Designed for **single-developer local multi-agent workflows** (`127.0.0.1` loopback). HTTP rejects non-loopback `Host` values and cross-site writes; set `DSH_RAG_TOKEN` to require a Bearer token. No cloud sync.

### Option 2: DeepSeek Harness (DSH) Integration

Open your target DSH profile once, then run the platform installer (`scripts/install.ps1` on Windows or `scripts/install.sh` on macOS/Linux). See [Installation & Setup](docs/install.md).

---

## Core Workflow

### 1. Multi-Agent Handoff & Collision Prevention

1. **Read on start**: Call `handoff_pack({"project": "my-project", "worktree": "/abs/path"})` to get the cache-friendly layered pack, freshness traffic light, active claims, and `expected_revision` (`project` can be auto-detected from `worktree`).
2. **Claim active work (optional)**: Call `work_claim({"project": "my-project", "actor": "codex", "focus": "refactor store", "files": ["src/store.py"]})`.
3. **Publish on finish**: Call `checkpoint_put` with `expected_revision` (plus `append: true` and `claim_id` when collaborating):

```json
{
  "project": "my-project",
  "expected_revision": "<revision-from-handoff_pack>",
  "goal": "Complete import pipeline",
  "done": ["Verified sample CSV import"],
  "next": ["Test empty-file error handling"],
  "validation": ["All import unit tests pass"],
  "files": [{"path": "tests/fixtures/import.csv", "why": "Verified input fixture"}],
  "append": true,
  "actor": "codex",
  "claim_id": "clm_xxxxxxxxxx"
}
```

### 2. Path-Scoped Decision Memory

```json
// Bind a decision to file/directory globs
remember({
  "project": "my-project",
  "kind": "decision",
  "title": "Keep core storage free of mandatory numpy imports",
  "content": "Fall back to stdlib array/math when numpy is not installed.",
  "paths": ["src/store*.py"]
})

// Deterministically recall before editing matching files (zero vectors required)
recall({"query": "", "project": "my-project", "path": "src/store_search.py"})
```

### 3. Lightweight Hooks (Deterministic Status Check)

```bash
# 1-line freshness traffic light + active claims for SessionStart hooks or terminal
python -B src/cli.py status --worktree /path/to/repo --plain

# Optional non-blocking Git post-commit hook helper
python scripts/hooks/git-post-commit.py
```

---

## Documentation

Detailed guides (currently in Chinese):
- [Installation, Clients & Hooks](docs/install.md)
- [MCP Tools, 3-Way Merge & Offline Publish](docs/tools.md)
- [Architecture & SQLite Data Model](docs/design.md)
- [Operations, Backup & Doctor](docs/ops.md)
- [Context Pack Format](docs/pack-format.md)
- [Development & Testing](docs/dev.md)

Licensed under the [MIT License](LICENSE).
