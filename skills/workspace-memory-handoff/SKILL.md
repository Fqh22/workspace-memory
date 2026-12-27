---
name: workspace-memory-handoff
description: Manage cross-client AI coding handoffs and path-scoped decision memory using Workspace Memory (HANDOFF.md + MCP). Use when starting or resuming a coding session, switching agents, compacting context, recording durable file-specific pitfalls or decisions, or wrapping up verified progress.
license: MIT
compatibility: Requires the workspace-memory MCP server (uvx workspace-memory).
---

# Workspace Memory Handoff

Use `workspace-memory` strictly for **active cross-client handoff state** and **path-bound decisions**. Keep static repository rules in `AGENTS.md` / `CLAUDE.md` and personal preferences in client-native memory.

## Start / Resume
1. Call `handoff_pack(project, worktree)` (or invoke the MCP prompt `resume` / attach resource `workspace-memory://projects/{project}/pack` or read `SessionStart` context).
2. Confirm the project name, active claims, and `expected_revision`.
3. If freshness is stale or unknown, verify `git status` / `git diff` before trusting prior claims.
4. If a path-bound decision carries `[verify: ...]`, inspect the current file before applying it.

## While Working
- Optionally call `work_claim(project, actor, focus, files, worktree)` before editing shared modules so concurrent agents avoid collisions.
- Prefer the current request and verified checkout. Treat earlier proposals and `next` as context only. A recorded stage never authorizes action.
- Before saving, check `recall(project, query, record_usage=false)`. Skip routine progress and facts easily recovered from Git or code. Preserve the evidence behind a non-obvious choice and when it should change. Keep hypotheses in open questions.
- Reserve `priority="guardrail"` for explicit constraints. For long records optionally give a short `summary` retaining the caveats and a `revisit_when` condition. Do not infer user approval.
- Record a path-bound decision only for non-obvious constraints or gotchas that another agent would otherwise re-hit:
  `remember(project, kind="decision"|"pitfall", title, content, paths=["src/foo.py"], supersedes_id?, expires_at?)`
- Optionally set `expires_at` (`YYYY-MM-DD` or ISO-8601) on time-sensitive decisions (or inside `checkpoint_put.pin_decisions`) so `handoff_pack` and `doctor` surface review reminders before they drift.
- Use `memory_update(id, feedback="helpful"|"stale")` to boost useful hits or demote outdated memories during recall and cleanup review.
- When a new decision replaces an older one, pass `supersedes_id` so obsolete guidance stops surfacing.
- To rebind paths on an identical existing record, pass the full replacement `paths` list with `replace_paths=true`.

## Before Switching Clients or `/compact`
- Publish the verified state with `checkpoint_put(project, goal, stage, done, next, validation, expected_revision, worktree, actor, claim_id?)` (or use the MCP prompt `handoff`).
- Pair the current goal with its stage (discussion, decided, authorized within a confirmed scope, or completed). Note blockers and a proposed next step. Avoid repeating the work log.
- Report whether `HANDOFF.md` synced cleanly.
- On revision conflict, re-read `handoff_pack`, preserve the peer agent's `done` / `validation` items, and retry with the latest `expected_revision`.
