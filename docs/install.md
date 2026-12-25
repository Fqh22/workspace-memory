# 安装与接入

需要 Git 与 Python 3.10+。推荐使用 [uv](https://docs.astral.sh/uv/) 通过 `uvx workspace-memory` 运行，也支持在源码仓库中创建虚拟环境执行 `python src/server.py` / `python src/cli.py`。

> 首次体验可直接运行 `uvx workspace-memory demo`（使用临时仓库和模拟客户端事件，不改本机任何项目）。裸命令 `uvx workspace-memory` 用于 MCP 客户端 stdio 启动，手动直接执行会等待 JSON-RPC 输入。

## 1. 一键项目级接入

在可信项目根目录运行 `uvx workspace-memory setup`，默认按本机已安装的 CLI 或目录自动探测；也可显式指定 `claude`、`codex`、`antigravity`、`cursor`、`vscode`、`gemini`、`opencode` 或 `both`（Claude Code + Codex）。`setup`、`init` 和 `uninstall` 均支持 `--dry-run` 预览。

| 客户端 | MCP 配置与作用域 | 生命周期 Hook 配置 | 何时可见与路径提取 |
|---|---|---|---|
| **Claude Code** | 项目 `.mcp.json` | `.claude/settings.local.json` | `SessionStart` 注入交接；`PreToolUse`（`Edit`/`Write`/`MultiEdit` 的 `file_path`）当场返回最多 3 条匹配规则 |
| **Codex** | 自动复用全局回环 HTTP，否则写项目 `.codex/config.toml` | `.codex/hooks.json` | `SessionStart` 注入交接；`PreToolUse`（`apply_patch` 中的文件头，最多 20 个）当场返回最多 3 条匹配规则 |
| **Antigravity** | 全局 `~/.gemini/config/mcp_config.json` 或项目 `.agents/mcp_config.json` | `.agents/hooks.json` | `SessionStart` 注入交接；`PreToolUse` 排队，`PreInvocation` 在**下一轮模型调用**分批提醒（每批最多 3 条）；`Stop` 本地生成待审草稿 |
| **Cursor** | `.cursor/mcp.json`（`mcpServers`） | — | Agent 调用 MCP 工具、Prompts 与 Resources（可配合 [SKILL.md](../skills/workspace-memory-handoff/SKILL.md)） |
| **VS Code** | `.vscode/mcp.json`（`servers` + `type: "stdio"`） | — | Agent 调用 MCP 工具、Prompts 与 Resources（可配合 [SKILL.md](../skills/workspace-memory-handoff/SKILL.md)） |
| **Gemini CLI** | `.gemini/settings.json`（`mcpServers`） | — | Agent 调用 MCP 工具、Prompts 与 Resources（可配合 [SKILL.md](../skills/workspace-memory-handoff/SKILL.md)） |
| **OpenCode** | `opencode.json`（`mcp.servers` + `type: "local"`） | — | Agent 调用 MCP 工具、Prompts 与 Resources（可配合 [SKILL.md](../skills/workspace-memory-handoff/SKILL.md)） |

使用要点：
- **安全合并与可逆卸载**：安装器会预检冲突、拒绝仓库内的符号链接（同时兼容 macOS/Linux 上仓库祖先目录为软链的路径）、保留用户手工修改的配置段；安装归属记录保存在数据目录 `integrations/`。执行 `uvx workspace-memory uninstall --dry-run` 预览后再 `uninstall`，只移除本工具新增的托管段，保留 `HANDOFF.md`、SQLite 记忆库与其他工具配置。
- **MCP 去掉 `--offline`，Hook 保留 `--offline`**：托管 MCP 注册默认写入 `uvx workspace-memory`，避免团队仓库新克隆或清缓存后启动失败（旧版 `["--offline", "workspace-memory"]` 仍兼容升级与卸载）。高频 Hook 继续使用 `uvx --offline` 零网络触发；清空 `uv` 缓存后请先执行一次 `uvx --refresh workspace-memory --help`。
- **仅在本地保留 `HANDOFF.md`**：`uvx workspace-memory init --git-exclude` 可将 `HANDOFF.md` 幂等写入 `.git/info/exclude`，不改动 `.gitignore` 也不污染 PR。
- **跨目录 git worktree 同库**：未显式设置 `PROJECTS_ROOT` 时，linked git worktree 自动锚定主仓库父目录共享同一份 `memory.db`。
- 在 `setup` 后运行 `init --dry-run` 预览首卡，再运行 `init`。以下示例适用于名为 `shop` 的练习仓库。
  ```sh
  uvx workspace-memory init --goal "避免重复扣款" --next "补支付超时重试测试" --question "超时阈值由谁确认"
  uvx workspace-memory remember --project shop --kind decision --title "支付重试" --content "同一笔支付重试必须复用幂等键。" --path "src/pay*.py"
  uvx workspace-memory resume                      # 精简交接视图 + Git 新鲜度
  uvx workspace-memory resume --path src/pay.py    # 只读预览路径命中（不消耗去重）
  uvx workspace-memory doctor --plain              # 核对配置、路由、store_id 与事件历史
  uvx workspace-memory status --stats --plain      # 查看新鲜度与 Hook 触发/去重计数
  ```
  `init` 只提取根目录文档一级标题、构建文件名与近 5 条提交标题并过滤常见敏感模式，已有 `HANDOFF.md` 始终原样保留。
- **Codex 禁用路由保护**：若在项目 `.codex/config.toml` 或全局 `CODEX_HOME/config.toml` 中将 `workspace-memory` 设为 `enabled = false`，Codex Hook 会直接跳过并返回空对象，绝不静默回退去读旧本地库；`doctor --plain` 会明确提示已禁用。
- **非顶层项目与嵌套仓库**：在嵌套 Git 仓库或非顶层目录中使用时，可在 `data/project-registry.json` 显式登记路径映射，或调整 `WORKSPACE_MEMORY_PROJECTS_ROOT`（兼容旧名 `DSH_RAG_PROJECTS_ROOT`）。不同 worktree 默认独立存放，不自动互写。

### 手动接入 Claude Code

`setup claude` 会配置 MCP 和 Hook。若已经有 MCP，仅需手工接入 Hook，先执行 `uvx workspace-memory --version` 缓存软件包，再把以下条目合并到项目的 `.claude/settings.local.json`。已有同名事件时追加到相应数组，保留原有条目。用过 `setup claude` 的项目无需重复添加。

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

若还需手动注册 Claude Code 的 MCP 工具，请将以下条目合并到项目根目录的 `.mcp.json`。

```json
{
  "mcpServers": {
    "workspace-memory": {"type": "stdio", "command": "uvx", "args": ["workspace-memory"]}
  }
}
```

重启客户端并审阅项目权限。开场时 Hook 返回交接包，编辑时只返回匹配的规则。运行 `uvx workspace-memory status --stats --plain` 核对事件。手动添加的条目由你维护，`uninstall` 只撤销安装器登记的内容。

## Antigravity

在可信项目根目录先预览再执行：

```sh
uvx workspace-memory setup antigravity --dry-run
uvx workspace-memory setup antigravity
uvx workspace-memory doctor --plain
```

### 作用域、`agy 1.5.25` 验证与避免重复注册

- **两种配置位置**：Antigravity 支持全局 `~/.gemini/config/mcp_config.json`（对多项目生效，由用户显式决定）和项目 `.agents/mcp_config.json`（仅当前仓库）。`setup antigravity` 会在未检测到全局项时写入项目 `.agents/mcp_config.json` 与 `.agents/hooks.json`；如果已存在有效的全局项，则只写入项目 `.agents/hooks.json`。
- **`agy 1.5.25` 核对要点**：在 `agy 1.5.25` 中，当只存在项目 `.agents/mcp_config.json` 时，`agy mcp list` 可能返回空列表。请先在客户端确认工作区 MCP 是否已加载；若需全局可见，建议改用单个全局项（通过全局 `~/.gemini/config/mcp_config.json` 配置 stdio 或本机共享 HTTP），**不要在已有项目项时再盲目手加同名全局项**。
- **项目与全局同名时的处理规则**：
  1. **两边完全一致（同为托管 stdio 项）**：Hook 仍可正常运行，`doctor --plain` 会明确提示 `duplicate` 重复注册；此时重新执行 `uvx workspace-memory setup antigravity --dry-run` 预览并运行 `setup antigravity`，工具只会移除有安装记录且仍与原值一致的项目注册，保留其他条目、全局 MCP 与项目 Hook。没有安装记录时需自行核对并处理重复项。
  2. **两边目标不同（异配置冲突，例如项目为 stdio、全局为 HTTP 或自定义命令）**：`doctor --plain` 会直接指出两处配置文件与冲突原因，Hook 按 Fail-Open 返回 `{}` 而不会猜测其一，也不会改写你的手工配置。请手动保留其中一处后再跑 `doctor --plain`。
- **原生 Hook 与分批提醒机制**：
  - `SessionStart` 通过 `injectSteps` 注入交接卡。
  - `PreToolUse` 识别 `edit_file` / `write_file` / `write_to_file` / `replace_file_content` / `multi_replace_file_content` 的路径参数，不改审批权限，仅将命中记忆 ID 放入待发队列；随后在下一次 `PreInvocation` 重新核验 `active` 状态后以 `systemMessage` 分批注入（每批最多 3 条，剩余条目自动留到下一轮，仅确认已送达的批次，附带 `git diff` 过期提示）。这属于**编辑后下一轮可见的提醒，不是编辑前强制拦截**。
  - `Stop` 仅在本地 stdio 模式下检查未覆盖的工作树变更文件与新增提交数，并生成幂等待审草稿（绝不覆盖人工或归档草稿，HTTP 模式跳过）。
- **旧版托管配置升级**：从 `v1.2.0` 升级时，直接重跑 `setup antigravity` 即可自动升级托管 Hook；运行 `uninstall antigravity` 也可干净卸载旧版托管段，人工修改过的配置始终保留。

### 可选的全局 stdio 注册

确实需要在多个项目共用一个注册时，可将以下 `workspace-memory` 条目合并到 `~/.gemini/config/mcp_config.json` 的 `mcpServers`，保留其他服务器。此操作影响多个工作区。使用已有 HTTP 注册时无需再加 stdio。

```json
{
  "mcpServers": {
    "workspace-memory": {"command": "uvx", "args": ["workspace-memory"]}
  }
}
```

先运行 `uvx workspace-memory --version` 预热离线命令。回到项目根目录预览 `uvx workspace-memory setup antigravity --dry-run`，确认后正式执行。重启工作区，用 `doctor --plain` 和新会话核对注册范围、事件及数据库标识。

## 2. 通用 MCP 客户端与本机共享 HTTP（推荐多客户端共用）

Cursor、VS Code、Gemini CLI、OpenCode、Windsurf、Cline、Zed、Claude Desktop 等任意支持 Streamable HTTP 或 stdio 的标准 MCP 客户端，均可接入共享同一份 `HANDOFF.md` 与 SQLite 数据库。无原生 Hook 客户端可通过内置 MCP Prompts/Resources 与 [SKILL.md](../skills/workspace-memory-handoff/SKILL.md) 完成交接；一键安装徽章与配置模板见[客户端兼容指南](clients.md)。

```sh
# 方式 A：通过 uvx 启动常驻本机 HTTP MCP（Starlette + uvicorn Streamable HTTP）
uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765

# 方式 B：在源码仓库根运行
python src/server.py --http 127.0.0.1:8765
```

- **连接与健康检查**：MCP 端点 `http://127.0.0.1:8765/mcp`；健康检查 `GET http://127.0.0.1:8765/healthz` 返回版本、工具档位、数据库路径与稳定 `store_id`。
- **多端同库与脑裂检查**：当全局 `~/.gemini/config/mcp_config.json` 与 `CODEX_HOME/config.toml`（默认 `~/.codex/config.toml`）均配置了无凭证本机回环 HTTP `/mcp` 时，`setup` 与 Hook 会自动复用该 HTTP 服务。运行 `uvx workspace-memory doctor --plain` 可同时核对 CLI 与各 HTTP 客户端的 `store_id`，若混用 HTTP/stdio、指向不同库或 HTTP 不可达都会显式告警。
- **安全防护**：默认仅接受回环 `Host` 与回环对端，拒绝跨站写入（`Sec-Fetch-Site: cross-site` 或跨源 `Origin` 返回 403）且不返回 CORS 放行头。需要鉴权时设置 `WORKSPACE_MEMORY_TOKEN`（兼容旧名 `DSH_RAG_TOKEN`），`/mcp` 与 `/healthz` 将要求 `Authorization: Bearer <token>`。
- **轻量外部 Hook**：也可在任意客户端开场或 `.git/hooks/post-commit` 调用 `uvx workspace-memory status --worktree /path/to/repo --plain` 或 `python scripts/hooks/git-post-commit.py`（永不阻塞提交）。

## 环境变量与隐私边界

项目最初名为 `dsh-rag`。新配置使用 `WORKSPACE_MEMORY_*`；旧名 `DSH_RAG_*` 继续有效。两个名字都设置时，以 `WORKSPACE_MEMORY_*` 为准。

| 变量 | 用途与默认值 |
| --- | --- |
| `WORKSPACE_MEMORY_PROJECTS_ROOT` / `DSH_RAG_PROJECTS_ROOT` | 项目总目录；安装版默认当前 Git 仓库（或当前目录）的父目录，源码运行默认仓库父目录 |
| `WORKSPACE_MEMORY_DATA` / `DSH_RAG_DATA` | 数据目录（归档游标、看板锁、安装收据 `integrations/`）；安装版位于 `~/.workspace-memory/`，源码版默认 `data/` |
| `WORKSPACE_MEMORY_DB` / `DSH_RAG_DB` | SQLite 数据库文件，默认数据目录下的 `memory.db`。同目录 `*.hooks.sqlite3` 保存本地去重和统计状态 |
| `WORKSPACE_MEMORY_SAVE_LAST_PACK` / `DSH_RAG_SAVE_LAST_PACK` | 设置为 `1` 时，MCP `handoff_pack` 将最新上下文写入库旁的 `last_pack.txt`。安装版默认 `0`，直接运行源码默认 `1`。关闭后不会清理之前的文件 |
| `WORKSPACE_MEMORY_HANDOFFS_ROOT` / `DSH_RAG_HANDOFFS_ROOT` | 无项目目录时的看板导出目录，默认数据目录下的 `handoffs/` |
| `WORKSPACE_MEMORY_EMBED` / `DSH_RAG_EMBED` | 向量开关与格式。默认 `off`（纯本地 FTS5 + 路径召回，零外部请求）。设为 `openai` 时启用 OpenAI 兼容 `/embeddings`（唯一支持的向量格式） |
| `WORKSPACE_MEMORY_EMBED_BASE_URL` / `OPENAI_BASE_URL` | OpenAI 兼容接口根地址，默认 `https://api.openai.com/v1` |
| `WORKSPACE_MEMORY_EMBED_MODEL` / `DSH_RAG_EMBED_MODEL` | 向量模型名，默认 `text-embedding-3-small` |
| `WORKSPACE_MEMORY_EMBED_DIM` / `DSH_RAG_EMBED_DIM` | 可选输出维度；未设置时由服务端模型原生维度决定且不传 `dimensions` |
| `WORKSPACE_MEMORY_EMBED_API_KEY` / `OPENAI_API_KEY` | OpenAI 兼容接口密钥（专属 `WORKSPACE_MEMORY_EMBED_API_KEY` 优先于全局 `OPENAI_API_KEY`）；本机回环地址（如 Ollama / vLLM）可免 Key |
| `WORKSPACE_MEMORY_ASYNC_EMBED` / `DSH_RAG_ASYNC_EMBED` | 启用 `EMBED=openai` 时是否走后台异步向量化队列；默认 `1`（不阻塞写入，写向量前二次校验 `status='active'`），设 `0` 回退同步执行 |
| `WORKSPACE_MEMORY_LANG` / `DSH_RAG_LANG` | 看板、上下文包与新鲜度输出语言：`en`（默认）或 `zh`（兼容旧版 `dsh-rag` 中文看板） |
| `WORKSPACE_MEMORY_TOOL_PROFILE` / `DSH_RAG_TOOL_PROFILE` | 工具集档位：`lite`（5 工具）、`core`（stdio 与 HTTP 均默认，13 工具）、`full`（19 工具，含 DSH 工具） |
| `WORKSPACE_MEMORY_TOKEN` / `DSH_RAG_TOKEN` | 可选 HTTP Bearer 令牌；未设置时依赖本机回环与跨站校验 |
| `WORKSPACE_MEMORY_PROJECT_AUTHORITY` / `DSH_RAG_PROJECT_AUTHORITY` | 长期事实自动进包开关，默认关闭（DSH 中对应 `RAG_PROJECT_AUTHORITY`） |
| `WORKSPACE_MEMORY_STARTUP_ARCHIVE` / `DSH_RAG_STARTUP_ARCHIVE` | 设为 `1` 时随 MCP 启动补扫一次 DSH 会话，默认关闭 |
| `WORKSPACE_MEMORY_SCAN_SECONDS` / `DSH_RAG_SCAN_SECONDS` | DSH 归档守护扫描间隔，默认 300 秒 |

共用同一个看板的 MCP 服务与离线 CLI 应保持相同的项目根与数据目录。

**隐私与数据流边界**：
- 数据目录包含 `memory.db`、`*.hooks.sqlite3` 和安装收据 `integrations/`。Hook 库包含项目名、去重哈希、待发记忆 ID 与计数，不记录提示词、补丁或原始会话 ID。可选的 `last_pack.txt` 包含交接正文，请按项目数据保护。
- **客户端转交模型**：当 Hook 或 MCP 工具把交接卡或路径规则返回给客户端后，这些文本会进入当前客户端的对话上下文；是否以及如何发送给远端模型提供方，取决于你所使用的客户端，不属于本工具控制范围。
- **向量格式**：
  - `off`（默认）：完全离线，只走本地 SQLite FTS5 与路径匹配，零外部 API 请求。
  - `openai`（可选，唯一支持的向量格式）：显式设置 `WORKSPACE_MEMORY_EMBED=openai` 后，待向量化文本会发往配置的 OpenAI 兼容 `/embeddings` 接口；专属 `WORKSPACE_MEMORY_EMBED_API_KEY` 优先于 `OPENAI_API_KEY`，本机回环地址可免 Key；远端缺 Key 或请求失败时自动降级为本地检索。

## 接入 DSH

先打开一次目标 DSH profile，再运行对应平台的安装脚本（自动备份修改的配置，默认安装 stdio MCP 与本地链接面板）：

| 操作 | Windows (`scripts/install.ps1`) | macOS / Linux (`scripts/install.sh`) |
| --- | --- | --- |
| 预览计划 | `-DryRun` | `--dry-run` |
| 选择 Web profile | `-Profile web` | `--profile web` |
| 仅装 MCP | `-SkipPanel` | `--skip-panel` |
| 卸载 | `-Uninstall` | `--uninstall` |

手动接入时，在目标 profile 的 `cordis.patch.yml` 末尾追加 `- insert:` 条目（将路径替换为本机绝对路径）：

```yaml
- insert:
    - id: workspace-memory
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: rag
        transport: stdio
        command: 'C:\path\to\workspace-memory\.venv\Scripts\python.exe'
        args: ['C:\path\to\workspace-memory\src\server.py']
        cwd: 'C:\path\to\workspace-memory\src'
        env:
          PYTHONIOENCODING: utf-8
        toolCallTimeoutMs: 120000
        failOnStartupError: false
```

重启 DSH 后确认工具列表出现 `mcp__rag__handoff_pack`。同仓库的 [dsh-rag-panel](../plugin/README.md) 是可选配套面板，提供项目概览、交接卡、检索和记忆编辑，也可通过 npm 安装 `dsh-rag-panel`。

## 会话归档

仅 DSH 用户需要定期归档会话时使用（MCP 运行时可调 `archive_sessions` 手动归档）：

| 平台 | 自启安装命令 | 卸载 |
| --- | --- | --- |
| Windows | `powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1` | 追加 `-Uninstall` |
| Linux / macOS | `bash scripts/install-autostart.sh` | 追加 `--uninstall` |

也可直接运行 `python scripts/watch_archive.py`，或设 `WORKSPACE_MEMORY_STARTUP_ARCHIVE=1`（兼容旧名 `DSH_RAG_STARTUP_ARCHIVE=1`）启动补扫。
