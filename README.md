# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-fqh22-workspace-memory-18bfc052/badge.svg)](https://www.tensorblock.co/mcp/servers/github-fqh22-workspace-memory-18bfc052)


**English** · [中文](https://github.com/Fqh22/workspace-memory/blob/main/README_ZH.md)

**Switch agents without losing the next step or the reason behind it.**

You fixed a checkout timeout in Codex. Tomorrow you open Antigravity. What test is still missing? Which payment rule must survive the edit?

Workspace Memory keeps a readable `HANDOFF.md` in your project and decisions in local SQLite. A new session can pick up the retry test. In a client with edit hooks, a change to `src/pay.py` triggers a reminder to reuse the idempotency key. If the code has changed since the handoff, check the diff first.

[Try it in your repo](#start-with-your-own-repository) · [Connect a client](#connect-a-client) · [How retrieval works](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/pack-format.md)

## Try the handoff

With Git and [uv](https://docs.astral.sh/uv/) installed, run this from any directory. The demo creates a temporary repository and runs real MCP calls and hooks with simulated clients. It needs no API key or client setup.

```sh
uvx workspace-memory demo
```

![Seven steps from a checkout handoff to a protected manual edit](https://raw.githubusercontent.com/Fqh22/workspace-memory/main/docs/demo-en.gif)

Illustration of the seven CLI demo steps. Expand for the actual terminal output.

<details>
<summary>See real <code>uvx workspace-memory demo</code> output (7 steps)</summary>

```text
shop  /  simulated clients · real MCP + hooks
1  Codex saved a handoff and a rule for src/pay*.py.
2  Antigravity picked up the next step: Test checkout retries after a timeout.
   Open question: Who confirms the retry timeout threshold?
3  Edit src/pay.py → next model turn: Reuse the idempotency key on every retry.
4  Repeat edit: duplicate suppressed. 0 extra context bytes.
5  New session: review src/pay.py. It changed after the handoff.
6  Concurrent update: Claude sent validation on the old revision → 3-way auto-merge kept both agents' updates.
7  Manual edit to HANDOFF.md: stale partial agent write blocked; human edit preserved.

Try your own project: uvx workspace-memory setup --dry-run
```

</details>

## What the next agent receives

| Moment | What to expect |
| --- | --- |
| Starting a session | The handoff, open questions and Git freshness. The default pack targets 1,000 estimated tokens. With a verified worktree and an existing board, `auto` prioritizes eligible guardrails and at most one other short decision or pitfall. |
| Changing a file | Supported hooks surface up to three matching rules and suppress repeats within the session. Preview them yourself with `uvx workspace-memory resume --path src/pay.py`. |
| Asking why | Request relevant history with `handoff_pack(query=...)`. Use `recall` with an identifier, path or ID for the full record. A verified fix can retire a pitfall with evidence. |
| Sharing a handoff | Compatible checkpoint updates merge. A manual edit to a managed board blocks partial updates until you reconcile the file. |

The core uses SQLite FTS5 and four Python dependencies. It runs without a background model or vector service. Your MCP client may send returned context to its model provider.

## Connect a client

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

Run one setup command at the root of a trusted repository. Append `--dry-run` to inspect the changes first.

| Client | Command | When you see context |
|---|---|---|
| Antigravity | `uvx workspace-memory setup antigravity` | Handoff on `SessionStart`. Editing a matching file queues a reminder for the **next model call** (`PreInvocation`). See [scope & duplicate notes](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md#antigravity) |
| Codex | `uvx workspace-memory setup codex` | Handoff on `SessionStart` and rules before `apply_patch` (`PreToolUse` context support varies by version) |
| Claude Code | `uvx workspace-memory setup claude` | Handoff on `SessionStart` and rules before `Edit`, `Write` or `MultiEdit` |
| Cursor / VS Code | `uvx workspace-memory setup cursor` / `uvx workspace-memory setup vscode` | MCP tools (`.cursor/mcp.json` or `.vscode/mcp.json`) plus on-demand Prompts & Resources. Pair with the [Agent Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| Gemini CLI / OpenCode | `uvx workspace-memory setup gemini` / `uvx workspace-memory setup opencode` | MCP tools (`.gemini/settings.json` or `opencode.json`) plus on-demand Prompts & Resources |
| Other MCP clients | `uvx workspace-memory` over stdio | The bare command waits for JSON-RPC on stdin. See the [client guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/clients.md) for HTTP and client verification details. |

With the Cursor, VS Code, Gemini CLI and OpenCode setups above, ask the agent to call `handoff_pack` at the start and `recall(path="src/pay.py")` before editing. These setups provide MCP tools without automatic edit reminders. Use the [handoff skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) for a reusable checklist.

Use `uvx workspace-memory setup both` for Codex and Claude Code together. The default profile exposes 13 tools. See [tool profiles](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/tools.md) for the five-tool and full profiles.

### Start with your own repository

`init` previews or creates a first `HANDOFF.md` from local document headings, manifests and up to five recent commit subjects. It preserves existing handoffs. Review the preview before writing or sharing a card.

```sh
uvx workspace-memory init --dry-run
uvx workspace-memory init
uvx workspace-memory resume
uvx workspace-memory doctor --plain
```

Restart the client, review its project and hook permissions, then open a new session. `doctor --plain` distinguishes installed hooks from observed events. Use `status --stats --plain` for seven days of MCP handoff outcomes and cumulative hook counts.

### Try a file reminder

In a **practice repository named `shop`**, run this example before creating your first card. Substitute your project name and a real decision when adapting it.

```sh
uvx workspace-memory init --goal "Avoid duplicate charges" --next "Add a timeout retry test" --question "Who sets the timeout?"
uvx workspace-memory remember --project shop --kind decision --title "Retry payments" --content "Reuse the idempotency key on every retry." --path "src/pay*.py"
uvx workspace-memory resume --path src/pay.py
```

The final lines show which rule matched and why. Previewing a rule leaves it available for the next edit.

```text
src/pay.py · 1 matching decision(s) · local preview
- Retry payments: Reuse the idempotency key on every retry.
  src/pay*.py
```

Now look up the decision by keyword in the same repository. In Bash or PowerShell, `$PWD` supplies the absolute worktree path.

```sh
uvx workspace-memory pack --project shop --worktree "$PWD" --query "idempotency"
```

Look for the decision about reusing the key. Search is lexical. If a paraphrase misses, try the original identifier or a file path. A query can add up to two excerpts within the pack budget.

**When you finish, give the agent this instruction.**

> Read `handoff_pack` for the current worktree. Check the project and Git diff. Use the returned `expected_revision` with `checkpoint_put`. Preserve other contributors’ changes, record the verified result and leave one next step. Tell me whether `HANDOFF.md` synced and explain any conflict.

## Troubleshooting and privacy

- **Offline hook failed after a cache reset?** Run `uvx --refresh workspace-memory --help` once, restart the client and run `uvx workspace-memory doctor --plain`.
- **Sharing a local server?** From the project root, run `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`. Configure clients for `http://127.0.0.1:8765/mcp` and check their store IDs with `doctor --plain`. If the server is disabled in client config or unreachable, hooks skip injection and leave edits unblocked.
- **Using an existing database with 1.5.2?** New writes support CamelCase component search. For older records or an index warning, follow the [optional index maintenance steps](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/ops.md#existing-databases-and-search-indexes).
- **Moving from 1.2 or 1.3?** See [installation and compatibility](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md) and [project scope and glob rules](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/tools.md).
- **Keeping `HANDOFF.md` local?** Pass `--git-exclude` to `uvx workspace-memory init` to add `HANDOFF.md` to `.git/info/exclude` without touching `.gitignore`. Set `WORKSPACE_MEMORY_LANG=zh` for Chinese cards and freshness output (default is English).
- **What stays local?** The installed CLI keeps memory, hook state and setup receipts under `~/.workspace-memory/<hash>/` (grouped by a hash of the repository's parent directory; linked Git worktrees automatically share the main repository's store). Project cards and client configuration live in the repository. Retrieval is purely local (SQLite FTS5 + deterministic path/glob matching) with zero external embedding requests. A client can send returned context to its model provider. The optional `last_pack.txt` debug copy requires `WORKSPACE_MEMORY_SAVE_LAST_PACK=1` (or legacy `DSH_RAG_SAVE_LAST_PACK=1`) in the installed server.
- **Leaving a project?** Preview `uvx workspace-memory uninstall --dry-run`, then run `uvx workspace-memory uninstall` to remove managed integration entries. Your handoff and memory remain. One data directory may serve several projects. Review [backup and cleanup](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/ops.md) before deleting data.

## Documentation

- [Installation, Clients, Hooks & Privacy](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md)
- [Client Compatibility, One-Click Install & Prompts/Resources](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/clients.md)
- [Agent Skill (`skills/workspace-memory-handoff/SKILL.md`)](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md)
- [MCP Tools, Merge Rules & Offline Publish](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/tools.md)
- [Architecture & Data Model](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/design.md)
- [Operations, Backup, Cleanup & Upgrade](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/ops.md)
- [Context Pack Format](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/pack-format.md)
- [Roadmap & Release Policy](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/roadmap.md)
- [Development & Testing](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/dev.md)
- [Security](https://github.com/Fqh22/workspace-memory/blob/main/SECURITY.md) · [Contributing](https://github.com/Fqh22/workspace-memory/blob/main/CONTRIBUTING.md) · [Changelog](https://github.com/Fqh22/workspace-memory/blob/main/CHANGELOG.md)

Licensed under the [MIT License](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE).

<!-- mcp-name: io.github.Fqh22/workspace-memory -->
