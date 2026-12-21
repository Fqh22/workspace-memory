# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)

**English** · [中文](https://github.com/Fqh22/workspace-memory/blob/main/README_ZH.md)

**Switch agents. Keep the decisions behind your code.**

You found a double-charge bug in Codex. Open Antigravity tomorrow and see the next test to run. When you edit the payment code, get the rule that matters *there* — reuse the same idempotency key on every retry.

With [uv](https://docs.astral.sh/uv/) installed, try the whole handoff in a temporary repository.

```sh
uvx workspace-memory demo
```

The demo simulates client events and runs the actual MCP server and hooks. It needs no model key and leaves your repository alone. For an MCP client, use `uvx workspace-memory`. The bare command waits for JSON-RPC on stdin.

![20-second demo of Codex handing off a retry fix to Antigravity, a repeated edit staying quiet and a later code change triggering a freshness warning](https://raw.githubusercontent.com/Fqh22/workspace-memory/main/docs/demo.gif)

## How it compares

| | Markdown files | Background model memory | Workspace Memory (defaults) |
|---|---|---|---|
| Dependencies | Text editor | Model runtime or API, sometimes a vector index | Python 3.10+ with SQLite, no extra packages |
| Token use | Loaded sections count toward the prompt | Summarization and retrieved context | No background model calls. A bounded handoff and up to 3 deduplicated rules per edit or turn |
| Privacy | Files follow repository access | Depends on where the model and index run | Local SQLite and `HANDOFF.md`. Returned text follows your client's model settings |
| Concurrent agents | Manual or Git merge | Depends on the backend | Revision checks and three-way merges for compatible checkpoint edits. Optional work claims leave source files unlocked |

## Connect a client

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

Run one setup command at the root of a trusted repository. Append `--dry-run` to inspect the changes first.

| Client | Command | When you see context |
|---|---|---|
| Antigravity | `uvx workspace-memory setup antigravity` | Handoff on `SessionStart`. Editing a matching file queues a reminder for the **next model call** (`PreInvocation`) |
| Codex | `uvx workspace-memory setup codex` | Handoff on `SessionStart` and rules before `apply_patch` |
| Claude Code | `uvx workspace-memory setup claude` | Handoff on `SessionStart` and rules before `Edit`, `Write` or `MultiEdit` |
| Cursor / VS Code | `uvx workspace-memory setup cursor` / `setup vscode` | MCP tools (`.cursor/mcp.json` or `.vscode/mcp.json`) plus built-in Prompts & Resources. Pair with the [Agent Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| Gemini CLI / OpenCode | `uvx workspace-memory setup gemini` / `setup opencode` | MCP tools (`.gemini/settings.json` or `opencode.json`) plus built-in Prompts & Resources |
| Other MCP clients | `uvx workspace-memory` over stdio | Claude Desktop, Windsurf, Cline/Roo Code, Zed, or any stdio/HTTP client. See the [client guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/clients.md) |

Hookless clients automatically get built-in MCP **Prompts** (`resume`, `handoff`, `remember-rule`) and **Resources** (`workspace-memory://projects/{project}/handoff`, `.../pack`, `.../decisions`). Install the standard Agent Skill with `npx skills add Fqh22/workspace-memory`.

**Daily workflow**
1. **Start**: Hooked clients inject `handoff_pack` on `SessionStart`; hookless clients run the MCP prompt `resume` (or attach `workspace-memory://projects/{project}/pack`).
2. **Edit**: Matching file edits surface up to 3 deduplicated rules via hooks (or query `recall(path=...)` / save new gotchas with `remember`).
3. **Switch / wrap up**: Publish verified progress with `checkpoint_put` (or MCP prompt `handoff`), preserving peer items and passing `expected_revision`.

`setup both` connects Codex and Claude Code. Managed MCP servers default to the clean 13-tool `core` profile (with MCP `annotations`). Use `uvx workspace-memory --lite` for 5 tools or `WORKSPACE_MEMORY_TOOL_PROFILE=full` for all 19 including DSH tools. For DeepSeek Harness, see the [installation guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md) and [optional panel](https://github.com/Fqh22/workspace-memory/blob/main/plugin/README.md).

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

The preview shows the retry rule without marking it seen. Ask another client what test comes next, then edit `src/pay.py` twice in one session. The same decision should appear once. Antigravity returns it on the next model call. A later change to the checkout prompts a review.

For the next handoff, give your agent this prompt.

> Read `handoff_pack` for this worktree. Confirm the project, then use `checkpoint_put` with the revision you just read. Preserve existing work, add the verified results and leave one concrete next step. Report whether `HANDOFF.md` synced and explain any conflict.

## Antigravity setup

`setup antigravity` writes project hooks and adds a project MCP entry when no global registration exists. In our `agy 1.5.25` check, `agy mcp list` could omit a project-only entry. Verify the tools inside the workspace. The [setup guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md#antigravity) includes the optional global registration.

If two registrations match the managed stdio command, hooks keep working. Preview `setup antigravity --dry-run` before removing a duplicate. Setup only removes a project entry it installed and can verify as unchanged. Conflicting targets produce a warning and empty hook output.

## Troubleshooting and privacy

- **Offline hook failed after a cache reset?** Run `uvx --refresh workspace-memory --help` once, restart the client and run `uvx workspace-memory doctor --plain`.
- **Sharing a local server?** From the project root, run `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`. Configure clients for `http://127.0.0.1:8765/mcp` and check their store IDs with `doctor --plain`. A disabled or unreachable endpoint supplies no context and leaves edits unblocked.
- **Upgrading from 1.2?** `recall` defaults to the current stdio project. HTTP callers must name the project or explicitly set `all_projects=true`. A single `*` now stays within one path component. Use `**` for nested directories. See [examples](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/tools.md).
- **Keeping `HANDOFF.md` local?** Pass `--git-exclude` to `uvx workspace-memory init` to add `HANDOFF.md` to `.git/info/exclude` without touching `.gitignore`. Set `WORKSPACE_MEMORY_LANG=zh` for Chinese cards and freshness output (default is English).
- **What stays local?** The installed CLI keeps memory, hook state and setup receipts under `~/.workspace-memory/` by default. Project cards and client configuration live in the repository. Vectors are off by default, with zero external embedding requests. For optional semantic recall, only OpenAI-compatible `/embeddings` endpoints are supported (enable with `WORKSPACE_MEMORY_EMBED=openai`; see [install guide](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/install.md)). A client can send returned context to its model provider. The optional `last_pack.txt` debug copy requires `WORKSPACE_MEMORY_SAVE_LAST_PACK=1` (or legacy `DSH_RAG_SAVE_LAST_PACK=1`) in the installed server.
- **Keyword + path vs. hybrid vectors?** Default `EMBED=off` uses local SQLite FTS5 + deterministic path matching (offline, exact, clean empty results on unrelated queries). Optional `EMBED=openai` fuses OpenAI-compatible embeddings with FTS5 via RRF (`k=60`) to handle paraphrased `recall` / `pages_search` queries, while hooks and `path=`/`ids=` lookups remain identical. See the [full comparison](https://github.com/Fqh22/workspace-memory/blob/main/docs/en/design.md#retrieval-modes-local-keyword--path-off-vs-hybrid-vector-openai).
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
