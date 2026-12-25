# Installation & Client Setup

Requires Git and Python 3.10+. The recommended entry point is `uvx workspace-memory` via [uv](https://docs.astral.sh/uv/). Source checkouts also work with `python src/server.py` and `python src/cli.py`.

> Try the full handoff first with `uvx workspace-memory demo` (runs real MCP calls and hooks in a temporary repository with zero model calls and leaves your project untouched). The bare `uvx workspace-memory` command is for MCP clients over stdio and waits for JSON-RPC on stdin.

## 1. Project-local Setup

Run `uvx workspace-memory setup` at the root of a trusted repository. Auto-detection checks installed CLIs/directories for Claude Code, Codex, and Antigravity, and existing `.cursor/` or `.vscode/` directories for Cursor and VS Code. Append `--dry-run` to preview changes first.

| Client | MCP Config | Lifecycle Hooks | When Context Appears |
| --- | --- | --- | --- |
| **Claude Code** | `.mcp.json` | `.claude/settings.local.json` | `SessionStart` injects handoff; `PreToolUse` (`Edit`/`Write`/`MultiEdit`) returns up to 3 matching rules |
| **Codex** | Reuses global loopback HTTP or writes `.codex/config.toml` | `.codex/hooks.json` | `SessionStart` injects handoff; `PreToolUse` (`apply_patch`, up to 20 files) returns up to 3 rules |
| **Antigravity** | Global `~/.gemini/config/mcp_config.json` or `.agents/mcp_config.json` | `.agents/hooks.json` | `SessionStart` injects handoff; `PreToolUse` queues matches; `PreInvocation` delivers batches of up to 3 on the next turn; `Stop` writes a local pending draft |
| **Cursor** | `.cursor/mcp.json` (`mcpServers`) | — | Agent calls MCP tools, Prompts & Resources (pair with [SKILL.md](../../skills/workspace-memory-handoff/SKILL.md)) |
| **VS Code** | `.vscode/mcp.json` (`servers`, `type: "stdio"`) | — | Agent calls MCP tools, Prompts & Resources (pair with [SKILL.md](../../skills/workspace-memory-handoff/SKILL.md)) |
| **Gemini CLI** | `.gemini/settings.json` (`mcpServers`) | — | Agent calls MCP tools, Prompts & Resources (pair with [SKILL.md](../../skills/workspace-memory-handoff/SKILL.md)) |
| **OpenCode** | `opencode.json` (`mcp.servers`, `type: "local"`) | — | Agent calls MCP tools, Prompts & Resources (pair with [SKILL.md](../../skills/workspace-memory-handoff/SKILL.md)) |

Key notes:
- **Reversible merges**: `setup` checks for conflicts, rejects symlinks *inside* the repository root (while allowing symlinked ancestor directories such as macOS `/var -> /private/var`), preserves manual config sections, and stores ownership receipts in `<data>/integrations/`. Run `uvx workspace-memory uninstall --dry-run` before `uninstall` to remove only managed entries; `HANDOFF.md` and SQLite memory remain.
- **No `--offline` on MCP registrations**: Managed MCP entries use `uvx workspace-memory` so fresh team clones and cleared caches still launch cleanly. Legacy `["--offline", "workspace-memory"]` entries remain accepted during upgrades and uninstall. High-frequency hooks keep `uvx --offline` for instant local execution—after clearing `uv`'s cache, run `uvx --refresh workspace-memory --help` once.
- **Local-only `HANDOFF.md`**: Pass `--git-exclude` to `uvx workspace-memory init` to append `HANDOFF.md` idempotently to `.git/info/exclude` without touching the repository's `.gitignore` or PR diffs.
- **Linked git worktrees**: Worktrees created in different parent directories automatically anchor to the main repository's parent directory for the default `~/.workspace-memory/<hash>/memory.db` store.
- **First card example** (for a practice repo named `shop`):
  ```sh
  uvx workspace-memory init --goal "Avoid duplicate charges" --next "Add a timeout retry test" --question "Who sets the timeout?"
  uvx workspace-memory remember --project shop --kind decision --title "Retry payments" --content "Reuse the idempotency key on every retry." --path "src/pay*.py"
  uvx workspace-memory resume
  uvx workspace-memory resume --path src/pay.py
  uvx workspace-memory doctor --plain
  uvx workspace-memory status --stats --plain
  ```

### Manual Claude Code Setup

If you prefer configuring Claude Code manually, run `uvx workspace-memory --version` once to warm the cache, then merge this into `.claude/settings.local.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10}]}
    ],
    "PreToolUse": [
      {"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10}]}
    ]
  }
}
```

And merge this into `.mcp.json`:

```json
{
  "mcpServers": {
    "workspace-memory": {"type": "stdio", "command": "uvx", "args": ["workspace-memory"]}
  }
}
```

## Antigravity

Preview and install in a trusted repository:

```sh
uvx workspace-memory setup antigravity --dry-run
uvx workspace-memory setup antigravity
uvx workspace-memory doctor --plain
```

- **Project vs. global scope**: If no global registration exists in `~/.gemini/config/mcp_config.json`, `setup antigravity` writes both `.agents/mcp_config.json` and `.agents/hooks.json`. In `agy 1.5.25`, `agy mcp list` may omit project-only registrations; verify tools inside the workspace.
- **Duplicates and conflicts**: Identical managed stdio entries in both project and global configs keep hooks working and show a `duplicate` warning in `doctor --plain`; re-running `setup antigravity` removes only the unchanged project entry it installed. Conflicting targets fail open with `{}` and report both config paths.

### Optional Global stdio Registration

To share one registration across multiple projects, merge this entry into `~/.gemini/config/mcp_config.json` under `mcpServers` (not needed if you already run the shared loopback HTTP server):

```json
{
  "mcpServers": {
    "workspace-memory": {"command": "uvx", "args": ["workspace-memory"]}
  }
}
```

## Cursor, VS Code, Gemini CLI & OpenCode

```sh
uvx workspace-memory setup cursor --dry-run
uvx workspace-memory setup cursor

uvx workspace-memory setup vscode --dry-run
uvx workspace-memory setup vscode

uvx workspace-memory setup gemini --dry-run
uvx workspace-memory setup gemini

uvx workspace-memory setup opencode --dry-run
uvx workspace-memory setup opencode
```

Cursor and Gemini CLI use `mcpServers`, VS Code uses `servers` with `"type": "stdio"`, and OpenCode uses `mcp.servers` with `"type": "local"` and a `command` array. All four are reversible with `uvx workspace-memory uninstall <client>`. For one-click install badges and configs for Claude Desktop, Windsurf, Cline/Roo Code, and Zed, see [clients.md](clients.md).

## 2. Shared Local HTTP Server

Any Streamable HTTP MCP client can share one local server and SQLite store:

```sh
uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765
# Or from a source checkout:
python src/server.py --http 127.0.0.1:8765
```

- Endpoint: `http://127.0.0.1:8765/mcp`
- Health check: `GET http://127.0.0.1:8765/healthz` (returns version, tool profile, database path, and stable `store_id`)
- Security: binds to loopback, enforces loopback `Host`/peer checks, blocks cross-site writes (`Origin`/`Sec-Fetch-Site`), rejects non-JSON `POST /mcp`, and supports optional Bearer auth via `WORKSPACE_MEMORY_TOKEN`.

## Environment Variables & Privacy

Prefer `WORKSPACE_MEMORY_*`. Legacy `DSH_RAG_*` names continue to work; when both are set, `WORKSPACE_MEMORY_*` wins.

| Variable | Purpose & Default |
| --- | --- |
| `WORKSPACE_MEMORY_LANG` / `DSH_RAG_LANG` | Output language for generated `HANDOFF.md`, context packs, freshness, and claims: `en` (default) or `zh` |
| `WORKSPACE_MEMORY_TOOL_PROFILE` / `DSH_RAG_TOOL_PROFILE` | Tool profile: `lite` (5 tools), `core` (default for both stdio and HTTP, 13 tools), or `full` (19 tools incl. DSH tools) |
| `WORKSPACE_MEMORY_PROJECTS_ROOT` / `DSH_RAG_PROJECTS_ROOT` | Parent folder containing project repositories (defaults to the repo's parent directory) |
| `WORKSPACE_MEMORY_DATA` / `DSH_RAG_DATA` | Data directory for SQLite, locks, and setup receipts (defaults to `~/.workspace-memory/<hash>/` when installed, `data/` in source runs) |
| `WORKSPACE_MEMORY_DB` / `DSH_RAG_DB` | SQLite path (defaults to `<data>/memory.db`); `<db>.hooks.sqlite3` stores content-free hook state |
| `WORKSPACE_MEMORY_SAVE_LAST_PACK` / `DSH_RAG_SAVE_LAST_PACK` | Set to `1` to write `last_pack.txt` beside the database (`0` default installed, `1` default from source) |
| `WORKSPACE_MEMORY_HANDOFFS_ROOT` / `DSH_RAG_HANDOFFS_ROOT` | Export directory when a project has no directory on disk |
| `WORKSPACE_MEMORY_EMBED` / `DSH_RAG_EMBED` | Vector backend: `off` (default, pure local FTS5 + path recall, zero external requests) or `openai` (only supported format: OpenAI-compatible `/embeddings`) |
| `WORKSPACE_MEMORY_EMBED_BASE_URL` / `OPENAI_BASE_URL` | OpenAI-compatible API base URL (default `https://api.openai.com/v1`) |
| `WORKSPACE_MEMORY_EMBED_MODEL` / `DSH_RAG_EMBED_MODEL` | Embedding model name (default `text-embedding-3-small`) |
| `WORKSPACE_MEMORY_EMBED_DIM` / `DSH_RAG_EMBED_DIM` | Optional positive integer; omitted means the provider's native dimension with no `dimensions` request field |
| `WORKSPACE_MEMORY_EMBED_API_KEY` / `OPENAI_API_KEY` | API key (dedicated `WORKSPACE_MEMORY_EMBED_API_KEY` wins over global `OPENAI_API_KEY`); loopback URLs (e.g. Ollama / vLLM) may omit the key |
| `WORKSPACE_MEMORY_ASYNC_EMBED` / `DSH_RAG_ASYNC_EMBED` | Run embedding writes on a background queue when `EMBED=openai` (default `1`, non-blocking with active-status recheck); set `0` for synchronous mode |
| `WORKSPACE_MEMORY_TOKEN` / `DSH_RAG_TOKEN` | Optional Bearer token for HTTP mode |
| `WORKSPACE_MEMORY_PROJECT_AUTHORITY` / `DSH_RAG_PROJECT_AUTHORITY` | Include long-term facts in `handoff_pack` automatically (default off) |
| `WORKSPACE_MEMORY_STARTUP_ARCHIVE` / `DSH_RAG_STARTUP_ARCHIVE` | Run an initial DSH session archive scan on startup (default `0`) |
| `WORKSPACE_MEMORY_SCAN_SECONDS` / `DSH_RAG_SCAN_SECONDS` | DSH archive watcher interval (default `300`) |

**Privacy boundaries**:
- Default mode (`EMBED=off`) performs zero external network calls and zero background model calls.
- `*.hooks.sqlite3` stores only hashed session keys, fingerprints, pending memory IDs, and aggregate counters—never prompts, patches, raw paths, or plaintext session IDs.
- When a client receives context from an MCP tool or hook, that client controls whether and how it sends context to its configured model provider.
- Enabling `WORKSPACE_MEMORY_EMBED=openai` sends text to the configured OpenAI-compatible `/embeddings` endpoint; missing keys (on non-loopback endpoints) or failures fall back automatically to local keyword and path matching.
