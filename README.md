# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)

> **Language**: **English** | [中文](README_ZH.md)

**Switch coding agents without re-explaining your codebase.**

Today you debug a payment retry gotcha in Claude Code and pin a one-line decision to `src/pay*.py`. Tomorrow you open Codex, Antigravity, or Cursor to edit `src/pay.py` — the new agent immediately sees where work left off, whether the code has moved since then, and the exact constraint not to break.

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

---

## Try It in 30 Seconds

No setup, no API keys, no files left behind. Run with [uv](https://docs.astral.sh/uv/):

```sh
uvx workspace-memory demo
```

*(Already cached an older release? Run `uvx --refresh workspace-memory demo` once.)*

---

## Supported Clients

| Clients | Integration | How to Connect |
|---|---|---|
| **Claude Code, Codex, Antigravity** | **Full native integration** (MCP + lifecycle hooks) | One-command `setup` / `uninstall` below |
| **Cursor, Windsurf, Cline, OpenCode, Grok Build** *(any MCP client)* | **Standard MCP** (shared handoff + path recall) | Connect to local HTTP `http://127.0.0.1:8765/mcp` or stdio `uvx workspace-memory`, optionally add [docs/SKILL.md](docs/SKILL.md) |
| **DeepSeek Harness (DSH)** | **Dedicated bundle** (full MCP + session archive + UI panel) | Run `scripts/install.ps1` / `install.sh` (includes optional [dsh-rag-panel](plugin/README.md)) |

---

## 1-Minute Setup

Run from a trusted project root. Preview any step with `--dry-run`, and reverse cleanly anytime with `uninstall`:

```sh
uvx workspace-memory setup both          # Claude Code + Codex (or: claude / codex / antigravity)
uvx workspace-memory init                # Creates HANDOFF.md if missing; never overwrites existing ones
uvx workspace-memory doctor --plain      # Checks routes, hooks, and cross-client database consistency
```

To remove all project integration later (keeps your `HANDOFF.md` and memory intact):

```sh
uvx workspace-memory uninstall
```

**Peace-of-mind defaults:** 100% local (Python 3.10+ stdlib + SQLite) · No API keys or cloud sync · Never touches Git branches or hand-written `HANDOFF.md` · Data lives in `~/.workspace-memory/` (delete that folder to wipe everything).

---

## Why Not Just Plain `HANDOFF.md` or Vector Memory?

Hand-written notes go stale silently, models forget to check them before editing files, and two agents writing at once overwrite each other. Heavy vector/LLM memory tools add token bloat, background costs, and confident hallucinations from outdated facts.

| Dimension | `AGENTS.md` / `CLAUDE.md` | Client Native Memory | Background-LLM Memory | **Workspace Memory** |
|---|---|---|---|---|
| Best for | Static repo rules & style | Personal chat habits | Fuzzy long-term recall | **Active handoffs + path-bound decisions** |
| Runtime | Plain text | Single client only | External LLM + vector DB | **Python 3.10+ stdlib + local SQLite** |
| Stale-fact guard | Manual | Minimal | High risk of outdated drift | **Git freshness light (🟢/🔴/⚪) + change alerts** |
| Multi-agent edits | Manual merge | Siloed | Varies | **Work claims + automatic field-level merge** |

- **Zero background models**: Deterministic path matching (up to 3 hits, deduplicated per session) with automatic `[verify: path changed]` hints when code changes under an old decision.
- **No silent split-brain**: Multiple clients can share one local HTTP server (`workspace-memory-server --http 127.0.0.1:8765`), and `doctor --plain` warns if two clients point to different databases.

---

## Boundaries & Known Limits

- **Single-developer local use only**: Loopback-only (`127.0.0.1`), no cloud sync, no multi-user hosting.
- **No auto-generated LLM summaries**: `init` and session-end drafts only record verifiable local facts (headings, commits, changed files) — never fabricated progress.
- **Antigravity specifics**: MCP servers must be registered globally (or reuse the local HTTP service), and path reminders arrive on the next model turn rather than acting as a pre-edit blocker. See [Installation Guide](docs/install.md#antigravity).
- **Fail-open by design**: Hook errors or a temporarily offline HTTP server never block file edits or silently fall back to a different database.

---

## Documentation

- [Installation, Clients, Hooks & Privacy](docs/install.md)
- [Handoff Skill Template (`SKILL.md`)](docs/SKILL.md)
- [MCP Tools, Merge Rules & Offline Publish](docs/tools.md)
- [Architecture & Data Model](docs/design.md)
- [Operations, Backup, Cleanup & Upgrade](docs/ops.md)
- [Context Pack Format](docs/pack-format.md)
- [Roadmap & Release Policy](docs/roadmap.md)
- [Development & Testing](docs/dev.md)

Licensed under the [MIT License](LICENSE).
