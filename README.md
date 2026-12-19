# Workspace Memory

> **Language**: **English** | [中文](README_ZH.md)

Resume work in another coding client. Workspace Memory reads the project handoff from `HANDOFF.md` and surfaces decisions when you edit matching files. From your project directory, start the MCP server with [uv](https://docs.astral.sh/uv/).

```sh
uvx workspace-memory
```

The first run installs the package from [PyPI](https://pypi.org/project/workspace-memory/). The server then waits for MCP requests on stdio. Press Ctrl+C to stop it.

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

| Dimension | Plain Markdown | Background model | workspace-memory |
|---|---|---|---|
| Dependencies | Text editor | Model and background job | Python 3.10+ standard library |
| Token cost | Text you load | Summaries and retrieved text | Budgeted pack, up to 3 path matches |
| Privacy | Local file | Depends on model hosting | Local SQLite, hook output enters client context |
| Multi-agent conflicts | Manual coordination | Varies by implementation | Claims, revision checks and compatible merges |

### Try a handoff in Claude Code or Codex (1.2+)

Run `demo` from anywhere. It uses a temporary checkout example and simulated events. Run the remaining commands from a trusted project root. Substitute `claude` or `codex` for `both` to configure just one client.

```sh
uvx workspace-memory demo
uvx workspace-memory setup both --dry-run
uvx workspace-memory setup both
uvx workspace-memory init --dry-run
uvx workspace-memory init
uvx workspace-memory resume
uvx workspace-memory doctor --plain
```

Setup adds project-local MCP and hooks. Restart the client and review its trust prompts. The generated commands use `uvx --offline`, so the client needs the same uv installation and cached package. For a local build before PyPI release, install the wheel with `uv tool install path/to/wheel.whl` first.

`init` uses five recent commit subjects, document headings and manifest filenames. Review the preview before sharing. Existing handoffs are preserved. Use `uvx workspace-memory status --stats --plain` to check hook calls and suppressed duplicates. Undo integration with `uvx workspace-memory uninstall --dry-run`, then `uvx workspace-memory uninstall`. Your handoff and memory remain.

[Setup details](docs/install.md) · [Roadmap and acceptance checks](docs/roadmap.md)

For Antigravity use `uvx workspace-memory setup antigravity --dry-run`, then remove `--dry-run`. Run `setup codex` separately for Codex. The `both` shortcut still means Claude Code and Codex. See [Antigravity setup and limits](docs/install.md#antigravity).

### Manual Claude Code hooks (alternative to setup)

Launch Claude Code in a trusted project root. Merge this into `.claude/settings.json`. SessionStart loads the handoff. PreToolUse looks up decisions by relative path. Hooks add context without blocking edits. The model may see it only on the next turn.

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [{ "type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10 }] }
    ],
    "PreToolUse": [
      { "matcher": "Edit|Write|MultiEdit", "hooks": [{ "type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10 }] }
    ]
  }
}
```

Run the first command once to cache the wheel for offline hooks. In a directory named `shop`, add a `HANDOFF.md` and bind a decision.

```sh
uvx --offline workspace-memory remember --project shop --kind decision --title Payments --content "Reuse the idempotency key on every retry." --path "src/pay*.py"
```

Installed commands use the parent of the current Git repository (or current directory outside Git) as the workspace. Data lives under `~/.workspace-memory/` per workspace. Embeddings default to off. `DSH_RAG_*` keeps the original `dsh-rag` name for compatibility. Set the same `DSH_RAG_PROJECTS_ROOT` and `DSH_RAG_DATA` to share state with a source checkout.

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## Key Features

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

> **Source checkout defaults**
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
