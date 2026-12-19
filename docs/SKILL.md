---
name: workspace-memory-handoff
description: Cross-client handoff and path-scoped decision discipline for Workspace Memory (HANDOFF.md + MCP).
---

# Workspace Memory Handoff

Use `workspace-memory` strictly for **active cross-client handoff state** and **path-bound decisions**. Keep static repo rules in `AGENTS.md` / `CLAUDE.md` and personal preferences in client-native memory.

## Start / Resume
1. Call `handoff_pack(project, worktree)` (or read SessionStart context).
2. If freshness is 🔴 stale or ⚪ unknown, verify `git status` / `git diff` before trusting old claims.
3. If a path-bound decision carries `[verify: ...]`, check the current file before applying it.

## While Working
- Record a path-bound decision only for non-obvious gotchas or constraints that another client would otherwise re-hit:
  `remember(project, kind="decision"|"pitfall", title, content, paths=["src/foo.py"], supersedes_id?)`
- When a new decision replaces an older one, pass `supersedes_id` so obsolete guidance stops surfacing.

## Before Switching Clients or `/compact`
- Publish the verified state with `checkpoint_put(project, goal, done, next, validation, expected_revision, worktree, actor)`.
- On revision conflict, re-read `handoff_pack`, preserve the peer's `done` / `validation` items, and retry.
