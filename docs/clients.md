# 客户端兼容与生态接入指南

Workspace Memory 兼容所有支持 **stdio** 或 **Streamable HTTP**（`2025-06-18`）的标准 MCP 客户端。支持原生 Hook 的客户端可自动注入交接包与文件级防坑提醒；无原生 Hook 的客户端不会在编辑文件时自动注入，但服务端内置暴露 MCP **Prompts**、**Resources** 与标准 **Agent Skill**，可供按需触发。

## 一键安装

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

## 客户端支持矩阵

| 客户端 | 一键命令 | 配置文件 | 原生 Hook | Prompts / Resources | 验证状态 |
| --- | --- | --- | --- | --- | --- |
| **Antigravity** | `uvx workspace-memory setup antigravity` | `.agents/mcp_config.json`, `.agents/hooks.json` | `SessionStart`, `PreToolUse`, `PreInvocation`, `Stop` | 支持 | 本地实跑 + 离线自测 |
| **Codex** | `uvx workspace-memory setup codex` | `.codex/config.toml`, `.codex/hooks.json` | `SessionStart`, `PreToolUse` | 支持 | 本地实跑 + 离线自测（`PreToolUse` 上下文支持随版本有差异，建议用 `doctor --plain` 核对） |
| **Claude Code** | `uvx workspace-memory setup claude` | `.mcp.json`, `.claude/settings.local.json` | `SessionStart`, `PreToolUse` | 支持 | 按官方规范实现 + 离线/发行包自测（欢迎提交真机反馈） |
| **Cursor** | `uvx workspace-memory setup cursor` | `.cursor/mcp.json` | —（配合 Skill / Prompt） | 支持 | 按官方规范实现 + 离线/发行包自测（欢迎提交真机反馈） |
| **VS Code (Copilot)** | `uvx workspace-memory setup vscode` | `.vscode/mcp.json` | —（配合 Skill / Prompt） | 支持 | 按官方规范实现 + 离线/发行包自测（欢迎提交真机反馈） |
| **Gemini CLI** | `uvx workspace-memory setup gemini` | `.gemini/settings.json` | —（配合 Skill / Prompt） | 支持 | 按官方规范实现 + 离线/发行包自测（欢迎提交真机反馈） |
| **OpenCode** | `uvx workspace-memory setup opencode` | `opencode.json` | —（配合 Skill / Prompt） | 支持 | 按官方规范实现 + 离线/发行包自测（欢迎提交真机反馈） |
| **Claude Desktop** | 手动配置 JSON | `claude_desktop_config.json` | —（配合 Prompt / Resource） | 支持 | 标准 MCP 配置模板（欢迎社区反馈） |
| **Windsurf** | 手动配置 JSON | `~/.codeium/windsurf/mcp_config.json` | —（配合 Skill / Prompt） | 支持 | 标准 MCP 配置模板（欢迎社区反馈） |
| **Cline / Roo Code** | 手动配置 JSON | 插件 MCP 设置 JSON | —（配合 Skill / Prompt） | 支持 | 标准 MCP 配置模板（欢迎社区反馈） |
| **Zed** | 手动配置 JSON | `settings.json` (`context_servers`) | —（配合 Prompt / Resource） | 支持 | 标准 MCP 配置模板（欢迎社区反馈） |
| **共享 HTTP 服务** | `workspace-memory-server --http 127.0.0.1:8765` | `http://127.0.0.1:8765/mcp` | 可选外部 Hook | 支持 | 离线自测 + 本机回环实跑 |

如果你在真实会话里用过以上客户端，欢迎通过 [Client Compatibility & Adoption Report](https://github.com/Fqh22/workspace-memory/issues/new?template=client_report.yml) 反馈实际效果。

## 可复制配置模板

### Gemini CLI（`.gemini/settings.json`）

也可在仓库根目录直接执行 `uvx workspace-memory setup gemini`。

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

### OpenCode（`opencode.json`）

也可在仓库根目录直接执行 `uvx workspace-memory setup opencode`。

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

### Claude Desktop（`claude_desktop_config.json`）

写入 `~/Library/Application Support/Claude/claude_desktop_config.json`（macOS）或 `%APPDATA%\Claude\claude_desktop_config.json`（Windows）的 `mcpServers` 中。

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

### Windsurf（`~/.codeium/windsurf/mcp_config.json`）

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

在扩展的 MCP 设置 JSON 中合并以下 `mcpServers` 配置（也支持连接 `http://127.0.0.1:8765/mcp`）。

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

### Zed（`settings.json`）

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

## 标准 Agent Skill（`agentskills.io`）

对于没有原生 Hook 的客户端（Cursor、VS Code、Gemini CLI、OpenCode、Windsurf），建议配合安装标准 Skill，让 Agent 稳定执行“开局读 `handoff_pack` → 声明 `work_claim` → 沉淀路径决策 → 收尾带版本写 `checkpoint_put`”：

```sh
npx skills add Fqh22/workspace-memory
```

也可以将 [`skills/workspace-memory-handoff/SKILL.md`](../../skills/workspace-memory-handoff/SKILL.md)（与 [`docs/SKILL.md`](../SKILL.md) 同步）手动复制到 `.claude/skills/workspace-memory-handoff/`、`.cursor/skills/workspace-memory-handoff/` 或 `.agents/skills/workspace-memory-handoff/`。

## 内置 MCP Prompts 与 Resources

支持 MCP Prompts 与 Resources 的客户端开箱即用，无需额外配置：

- **Prompts**（`prompts/list`、`prompts/get`）：
  - `resume`：自动附带当前项目实时 `handoff_pack`，提醒核对 Git 新鲜度、在途声明并从 `next` 第一条继续。可选参数：`project`、`budget_tokens`。
  - `handoff`：带入当前检测到的 `expected_revision`，引导 Agent 通过 `checkpoint_put` 发布已验证进度。可选参数：`project`、`actor`。
  - `remember-rule`：引导 Agent 通过 `remember` 沉淀绑定路径的持久决策或踩坑提醒。可选参数：`project`、`path`、`topic`。
- **Resources**（`resources/list`、`resources/templates/list`、`resources/read`）：
  - `workspace-memory://projects/{project}/handoff`：已发布的 `HANDOFF.md` 正文。
  - `workspace-memory://projects/{project}/pack`：含 Git 新鲜度与在途声明的分层上下文包。
  - `workspace-memory://projects/{project}/decisions`：生效中的路径绑定决策与踩坑列表。

## 发行包与目录索引

- **PyPI**：[`workspace-memory`](https://pypi.org/project/workspace-memory/)
- **官方 MCP Registry**：仓库根目录 [`server.json`](../../server.json)（`io.github.Fqh22/workspace-memory`，`README.md` 已含归属标记）
- **Glama**：[`Fqh22/workspace-memory`](https://glama.ai/mcp/servers/Fqh22/workspace-memory)（`glama.json`）
