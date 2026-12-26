# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-fqh22-workspace-memory-18bfc052/badge.svg)](https://www.tensorblock.co/mcp/servers/github-fqh22-workspace-memory-18bfc052)


**English** · [中文](https://github.com/Fqh22/workspace-memory/blob/main/README_ZH.md)

**Switch agents. Keep the decisions behind your code.**

Works across Codex, Antigravity, Claude Code, Cursor, VS Code, Gemini CLI, OpenCode, and any stdio or Streamable HTTP MCP client. Save a verified handoff in one session, resume the exact next step in another, and surface file-specific rules only when editing matching paths.

With [uv](https://docs.astral.sh/uv/) installed, try a 20-second simulated Codex → Antigravity handoff in a disposable repository (runs the real MCP server and hooks, needs no API key, leaves your repo untouched):

```sh
uvx workspace-memory demo
```

For an MCP client, configure `uvx workspace-memory` (the bare command waits for JSON-RPC on stdin).

![20-second demo of Codex handing off a retry fix to Antigravity, a repeated edit staying quiet and a later code change triggering a freshness warning](https://raw.githubusercontent.com/Fqh22/workspace-memory/main/docs/demo.gif)

<details>
<summary>See real <code>uvx workspace-memory resume --path src/pay.py</code> output</summary>

```text
shop
Handoff freshness: 🟢 fresh (master@c4eb2e8)

### Goal
Avoid duplicate charges

### Next
- Add a timeout retry test

### Recent Commits (reference only)
- Git c4eb2e8  Initial shop

### Key Files
- `README.md` — Shop

### Open Questions
- Who sets the timeout?

src/pay.py · 1 matching decision(s) · local preview
- Retry payments: Reuse the idempotency key on every retry.
  src/pay*.py
```

</details>

## How it compares

| | Markdown files | Background model memory | Workspace Memory (defaults) |
|---|---|---|---|
| Dependencies | Text editor | Model runtime or API, sometimes a vector index | Python 3.10+ with SQLite and 5 lightweight packages (no external server or vector DB) |
| Token use | Loaded sections count toward the prompt | Summarization and retrieved context | No background model calls. A bounded handoff and up to 3 deduplicated rules per edit or turn |
| Privacy | Files follow repository access | Depends on where the model and index run | Local SQLite and `HANDOFF.md`. Returned text follows your client's model settings |
| Concurrent agents | Manual or Git merge | Depends on the backend | Revision checks and three-way merges for compatible checkpoint edits. Optional work claims leave source files unlocked |

## Connect a client

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

Run one setup command at the root of a trusted repository. Append `--dry-run` to inspect the changes first.

| Client | Command | When you see context |
|---|---|---|
| Antigravity | `uvx workspace-memory setup antigravity` | Handoff on `SessionStart`. Editing a matching file queues a reminder for the **next model call** (`PreInvocation`). See [scope & duplicate notes](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md#antigravity) |
| Codex | `uvx workspace-memory setup codex` | Handoff on `SessionStart` and rules before `apply_patch` (`PreToolUse` context support varies by version) |
| Claude Code | `uvx workspace-memory setup claude` | Handoff on `SessionStart` and rules before `Edit`, `Write` or `MultiEdit` |
| Cursor / VS Code | `uvx workspace-memory setup cursor` / `setup vscode` | MCP tools (`.cursor/mcp.json` or `.vscode/mcp.json`) plus on-demand Prompts & Resources. Pair with the [Agent Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| Gemini CLI / OpenCode | `uvx workspace-memory setup gemini` / `setup opencode` | MCP tools (`.gemini/settings.json` or `opencode.json`) plus on-demand Prompts & Resources |
| Other MCP clients | `uvx workspace-memory` over stdio | Claude Desktop, Windsurf, Cline/Roo Code, Zed, or any stdio/HTTP client. See the [client guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/clients.md) |

Hookless clients (Cursor, VS Code, Gemini CLI, OpenCode, etc.) do not auto-inject on file edits; instead, the server exposes built-in MCP **Prompts** (`resume`, `handoff`, `remember-rule`) and **Resources** (`workspace-memory://projects/{project}/handoff`, `.../pack`, `.../decisions`) you can trigger on demand. Pair with the standard Agent Skill (`npx skills add Fqh22/workspace-memory`). See the [client matrix](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/clients.md) for per-client verification status.

**Daily workflow**
1. **Start**: Hooked clients inject `handoff_pack` on `SessionStart`; hookless clients run the MCP prompt `resume` (or attach `workspace-memory://projects/{project}/pack`).
2. **Edit**: Matching file edits surface up to 3 deduplicated rules via hooks (or query `recall(path=...)` / save new gotchas with `remember`).
3. **Switch / wrap up**: Publish verified progress with `checkpoint_put` (or MCP prompt `handoff`), preserving peer items and passing `expected_revision`.

`setup both` connects Codex and Claude Code. Managed MCP servers default to the clean 13-tool `core` profile (with MCP `annotations`). Use `uvx workspace-memory --lite` for 5 tools or `WORKSPACE_MEMORY_TOOL_PROFILE=full` for all 19 tools.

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

The preview shows the retry rule without marking it seen. In a hook-enabled client (Claude Code, Codex, or Antigravity), ask what test comes next, then edit `src/pay.py` twice in one session—the rule surfaces once (Antigravity delivers it on the next model turn) and stays quiet on repeat edits. In hookless clients, invoke the `resume` prompt or call `recall(path="src/pay.py")`. A later edit to the checkout triggers a freshness review.

For the next handoff, give your agent this prompt.

> Read `handoff_pack` for this worktree. Confirm the project, then use `checkpoint_put` with the revision you just read. Preserve existing work, add the verified results and leave one concrete next step. Report whether `HANDOFF.md` synced and explain any conflict.

## Troubleshooting and privacy

- **Offline hook failed after a cache reset?** Run `uvx --refresh workspace-memory --help` once, restart the client and run `uvx workspace-memory doctor --plain`.
- **Sharing a local server?** From the project root, run `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`. Configure clients for `http://127.0.0.1:8765/mcp` and check their store IDs with `doctor --plain`. If the server is disabled in client config or unreachable, hooks skip injection and leave edits unblocked.
- **Upgrading from 1.3 (or 1.2)?** From `1.4`, output defaults to English (`WORKSPACE_MEMORY_LANG=zh` restores Chinese), stdio defaults to the 13-tool `core` profile, vectors stay `off` with OpenAI-compatible `/embeddings` as the sole opt-in format, and managed MCP configs omit `--offline` (legacy configs remain compatible). Upgrading from `1.2`? `recall` now scopes to the current stdio project (HTTP callers pass `project` or `all_projects=true`), and single `*` stays within one path component—use `**` for nested directories ([examples](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/tools.md)).
- **Keeping `HANDOFF.md` local?** Pass `--git-exclude` to `uvx workspace-memory init` to add `HANDOFF.md` to `.git/info/exclude` without touching `.gitignore`. Set `WORKSPACE_MEMORY_LANG=zh` for Chinese cards and freshness output (default is English).
- **What stays local?** The installed CLI keeps memory, hook state and setup receipts under `~/.workspace-memory/<hash>/` (grouped by a hash of the repository's parent directory; linked Git worktrees automatically share the main repository's store). Project cards and client configuration live in the repository. Vectors are off by default, with zero external embedding requests. For optional semantic recall, only OpenAI-compatible `/embeddings` endpoints are supported (enable with `WORKSPACE_MEMORY_EMBED=openai`; see [install guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md)). A client can send returned context to its model provider. The optional `last_pack.txt` debug copy requires `WORKSPACE_MEMORY_SAVE_LAST_PACK=1` (or legacy `DSH_RAG_SAVE_LAST_PACK=1`) in the installed server.
- **Keyword + path vs. hybrid vectors?** Default `EMBED=off` uses local SQLite FTS5 + deterministic path matching (offline, exact, clean empty results on unrelated queries). Optional `EMBED=openai` fuses OpenAI-compatible embeddings with FTS5 via RRF (`k=60`) to handle paraphrased `recall` / `pages_search` queries, while hooks and `path=`/`ids=` lookups remain identical. See the [full comparison](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/design.md#retrieval-modes-keyword-vs-vector).
- **DeepSeek Harness (DSH)?** Use `WORKSPACE_MEMORY_TOOL_PROFILE=full` for DSH tools; see the [installation guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md) and [optional panel](https://github.com/Fqh22/workspace-memory/blob/main/plugin/README.md).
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
