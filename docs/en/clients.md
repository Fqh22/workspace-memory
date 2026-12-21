# Client Compatibility & Ecosystem Guide

Workspace Memory works with every standard MCP client over **stdio** or **Streamable HTTP** (`2025-06-18`). Clients with native lifecycle hooks can inject handoffs and file-scoped reminders automatically; hookless clients do not auto-inject on file edits, but the server exposes built-in MCP **Prompts**, **Resources**, and a standard **Agent Skill** for on-demand handoffs.

## One-Click Install

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

## Client Matrix

| Client | Setup Command | Config File | Hooks | Prompts / Resources | Verification |
| --- | --- | --- | --- | --- | --- |
| **Antigravity** | `uvx workspace-memory setup antigravity` | `.agents/mcp_config.json`, `.agents/hooks.json` | `SessionStart`, `PreToolUse`, `PreInvocation`, `Stop` | Supported | Local real-client testing + offline self-tests |
| **Codex** | `uvx workspace-memory setup codex` | `.codex/config.toml`, `.codex/hooks.json` | `SessionStart`, `PreToolUse` | Supported | Local real-client testing + offline self-tests (`PreToolUse` context support varies by version; check `doctor --plain`) |
| **Claude Code** | `uvx workspace-memory setup claude` | `.mcp.json`, `.claude/settings.local.json` | `SessionStart`, `PreToolUse` | Supported | Official spec + offline self-tests & wheel tests (real-session reports welcome) |
| **Cursor** | `uvx workspace-memory setup cursor` | `.cursor/mcp.json` | — (use Skill / Prompt) | Supported | Official spec + offline self-tests & wheel tests (real-session reports welcome) |
| **VS Code (Copilot)** | `uvx workspace-memory setup vscode` | `.vscode/mcp.json` | — (use Skill / Prompt) | Supported | Official spec + offline self-tests & wheel tests (real-session reports welcome) |
| **Gemini CLI** | `uvx workspace-memory setup gemini` | `.gemini/settings.json` | — (use Skill / Prompt) | Supported | Official spec + offline self-tests & wheel tests (real-session reports welcome) |
| **OpenCode** | `uvx workspace-memory setup opencode` | `opencode.json` | — (use Skill / Prompt) | Supported | Official spec + offline self-tests & wheel tests (real-session reports welcome) |
| **Claude Desktop** | Manual JSON | `claude_desktop_config.json` | — (use Prompt / Resource) | Supported | Standard MCP config template (community reports welcome) |
| **Windsurf** | Manual JSON | `~/.codeium/windsurf/mcp_config.json` | — (use Skill / Prompt) | Supported | Standard MCP config template (community reports welcome) |
| **Cline / Roo Code** | Manual JSON | Client MCP settings JSON | — (use Skill / Prompt) | Supported | Standard MCP config template (community reports welcome) |
| **Zed** | Manual JSON | `settings.json` (`context_servers`) | — (use Prompt / Resource) | Supported | Standard MCP config template (community reports welcome) |
| **Shared HTTP** | `workspace-memory-server --http 127.0.0.1:8765` | `http://127.0.0.1:8765/mcp` | Optional external hook | Supported | Offline self-tests & local loopback testing |

Used Workspace Memory in a real session? Share what worked or broke via the [Client Compatibility & Adoption Report](https://github.com/Fqh22/workspace-memory/issues/new?template=client_report.yml).

## Copy-Paste Configurations

### Gemini CLI (`.gemini/settings.json`)

Or run `uvx workspace-memory setup gemini` at the repository root.

```json
{
  "mcpServers": {
    "workspace-memory": {
      "command": "uvx",
      "args": ["workspace-memory"]
    }
  }
}
```

### OpenCode (`opencode.json`)

Or run `uvx workspace-memory setup opencode` at the repository root.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "workspace-memory": {
        "type": "local",
        "command": ["uvx", "workspace-memory"]
      }
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)

Add under `mcpServers` in `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows).

```json
{
  "mcpServers": {
    "workspace-memory": {
      "command": "uvx",
      "args": ["workspace-memory"]
    }
  }
}
```

### Windsurf (`~/.codeium/windsurf/mcp_config.json`)

```json
{
  "mcpServers": {
    "workspace-memory": {
      "command": "uvx",
      "args": ["workspace-memory"]
    }
  }
}
```

### Cline / Roo Code

Add the same `mcpServers` entry in the extension's MCP settings JSON (supports `uvx` stdio or `http://127.0.0.1:8765/mcp` Streamable HTTP).

```json
{
  "mcpServers": {
    "workspace-memory": {
      "command": "uvx",
      "args": ["workspace-memory"]
    }
  }
}
```

### Zed (`settings.json`)

```json
{
  "context_servers": {
    "workspace-memory": {
      "command": "uvx",
      "args": ["workspace-memory"]
    }
  }
}
```

## Agent Skill (`agentskills.io`)

Pair hookless clients (Cursor, VS Code, Gemini CLI, OpenCode, Windsurf) with the bundled handoff skill so agents consistently read `handoff_pack`, claim shared files, record path-scoped pitfalls, and call `checkpoint_put`:

```sh
npx skills add Fqh22/workspace-memory
```

You can also copy [`skills/workspace-memory-handoff/SKILL.md`](../../skills/workspace-memory-handoff/SKILL.md) (mirrored at [`docs/SKILL.md`](../SKILL.md)) directly into `.claude/skills/workspace-memory-handoff/`, `.cursor/skills/workspace-memory-handoff/`, or `.agents/skills/workspace-memory-handoff/`.

## Built-in MCP Prompts & Resources

Clients that support MCP Prompts and Resources expose these natively with zero extra configuration:

- **Prompts** (`prompts/list`, `prompts/get`):
  - `resume` — loads the live `handoff_pack` (if resolvable), asks the agent to check Git freshness and active claims, and continues from `next`. Optional args: `project`, `budget_tokens`.
  - `handoff` — embeds the detected `expected_revision` and guides the agent to publish verified progress via `checkpoint_put`. Optional args: `project`, `actor`.
  - `remember-rule` — guides the agent to save a durable path-scoped decision or pitfall with `remember`. Optional args: `project`, `path`, `topic`.
- **Resources** (`resources/list`, `resources/templates/list`, `resources/read`):
  - `workspace-memory://projects/{project}/handoff` — published `HANDOFF.md` markdown.
  - `workspace-memory://projects/{project}/pack` — layered context pack with freshness and active claims.
  - `workspace-memory://projects/{project}/decisions` — active path-scoped decisions and pitfalls.

## Registries & Directories

- **PyPI**: [`workspace-memory`](https://pypi.org/project/workspace-memory/)
- **Official MCP Registry**: manifest in [`server.json`](../../server.json) (`io.github.Fqh22/workspace-memory`, ownership marker in `README.md`)
- **Glama**: [`Fqh22/workspace-memory`](https://glama.ai/mcp/servers/Fqh22/workspace-memory) (`glama.json`)
