# 安装与接入

需要 Git 与 Python 3.10+。推荐使用 [uv](https://docs.astral.sh/uv/) 通过 `uvx workspace-memory` 运行，也支持按源码方式创建虚拟环境执行 `python src/server.py` / `python src/cli.py`（见 [README 1 分钟接入项目](../README_ZH.md#1-分钟接入项目)）。

## 1. 一键项目级接入（Claude Code / Codex / Antigravity）

在可信项目根目录运行 `uvx workspace-memory setup`，默认按本机已安装的 CLI 自动探测；也可显式指定 `claude`、`codex`、`antigravity` 或 `both`（Claude Code + Codex）。建议先加 `--dry-run` 预览。

| 客户端 | MCP 配置 | 生命周期 Hook 配置 | 触发与路径提取 |
|---|---|---|---|
| **Claude Code** | `.mcp.json` | `.claude/settings.local.json` | `SessionStart` + `PreToolUse`（`Edit`/`Write`/`MultiEdit` 的 `file_path`） |
| **Codex** | 自动复用全局回环 HTTP，否则写 `.codex/config.toml` | `.codex/hooks.json` | `SessionStart` + `PreToolUse`（`apply_patch` 中的文件头，最多 20 个） |
| **Antigravity** | 自动复用全局回环 HTTP，否则写 `.agents/mcp_config.json` | `.agents/hooks.json` | `SessionStart`、`PreToolUse`、`PreInvocation`、`Stop` |

使用要点：
- **安全合并与可逆卸载**：安装器会预检冲突、拒绝跟随符号链接、保留用户手工修改的配置段；安装归属记录保存在数据目录 `integrations/`。执行 `uvx workspace-memory uninstall` 只移除本工具新增的托管段，保留 `HANDOFF.md`、SQLite 记忆库与其他工具配置。
- **信任确认与刷新缓存**：接入后重启客户端，按提示审阅项目与 Hook 信任。生成的 Hook 使用 `uvx --offline`，升级版本前先跑一次 `uvx --refresh workspace-memory --help` 刷新缓存。
- **首卡与体检**：建议先 `setup` 再 `init`（`init` 只提取根目录文档一级标题、构建文件名与近 5 条提交标题，过滤常见敏感模式，已有 `HANDOFF.md` 始终保留）。之后用 `doctor --plain` 查看配置、路由、数据源一致性与事件历史；用 `status --stats --plain` 查看触发和去重统计。
- **非顶层项目与嵌套仓库**：在嵌套 Git 仓库或非顶层目录中使用时，可在 `data/project-registry.json` 显式登记路径映射，或调整 `DSH_RAG_PROJECTS_ROOT`。不同 worktree 默认独立存放，不自动互写。

## Antigravity

在可信项目根目录运行：

```sh
uvx workspace-memory setup antigravity --dry-run
uvx workspace-memory setup antigravity
```

使用边界与细节：
- **原生 Hook 机制**：使用 `.agents/hooks.json` 原生格式。`SessionStart` 通过 `injectSteps` 注入交接；`PreToolUse` 识别 `edit_file` / `write_file` 的 `Path` 及 `TargetFile` / `file_path` 等参数，不改审批权限，仅将命中的记忆 ID 暂存到无正文引用队列，并在下一次 `PreInvocation` 重新核验 `active` 状态后以 `systemMessage` 注入（附带 `git diff` 过期提示）。这属于**编辑后下一轮可见的提醒，不是编辑前强制拦截**。`Stop` 仅在本地 stdio 模式下检查未覆盖的工作树改动并生成幂等本地草稿（绝不覆盖人工/归档草稿，HTTP 模式跳过）。
- **MCP 注册位置**：`agy 1.5.25` 当前仅读取全局 `~/.gemini/config/mcp_config.json` 与已启用插件的 `mcp_config.json`，不自动加载项目 `.agents/mcp_config.json`。若 `agy mcp list` 未显示 `workspace-memory`，建议通过 `agy mcp add` 注册全局项，或启动下文的本机共享 HTTP 服务。
- **旧版托管配置升级**：从 `v1.2.0` 升级到 `v1.2.1` 时，直接重跑 `setup antigravity` 即可自动升级托管 Hook；运行 `uninstall antigravity` 也可干净卸载 `v1.2.0` 托管段，人工修改过的配置始终保留。

## 2. 通用 MCP 客户端与本机共享 HTTP（推荐多客户端共用）

Cursor、Windsurf、Cline、OpenCode、Grok Build 等任意支持 Streamable HTTP 或 stdio 的 MCP 客户端，均可直接接入共享同一份 `HANDOFF.md` 与 SQLite 数据库。

```sh
# 方式 A：启动常驻本机 HTTP MCP（纯 Python 标准库，零第三方依赖）
workspace-memory-server --http 127.0.0.1:8765
# 或在源码仓库根运行：python src/server.py --http 127.0.0.1:8765
```

- **连接地址**：`http://127.0.0.1:8765/mcp`（健康检查：`GET http://127.0.0.1:8765/healthz`，返回版本、工具档位、数据库路径与稳定 `store_id`）。
- **多端同库与脑裂检查**：当全局 `~/.gemini/config/mcp_config.json` 与 `CODEX_HOME/config.toml`（默认 `~/.codex/config.toml`）均配置了无凭证本机回环 HTTP `/mcp` 时，`setup` 与 Hook 会自动复用该 HTTP 服务。若多端混用 HTTP 与 stdio，或两个 HTTP 端口指向不同 `store_id`，`doctor --plain` 会显式告警。
- **安全防护**：默认仅接受回环 `Host` 与回环对端，拒绝跨站写入（`Sec-Fetch-Site: cross-site` 或跨源 `Origin` 返回 403）且不返回 CORS 放行头。需要鉴权时设置 `DSH_RAG_TOKEN`，`/mcp` 与 `/healthz` 将要求 `Authorization: Bearer <token>`。
- **配合轻交接 Skill**：没有原生 Hook 的通用客户端，可直接把 [docs/SKILL.md](SKILL.md) 放进客户端 Skill 目录，引导模型按规范开场读卡与收尾发布。
- **轻量外部 Hook**：也可在任意客户端开场或 `.git/hooks/post-commit` 调用 `python -B src/cli.py status --worktree /path/to/repo --plain` 或 `python scripts/hooks/git-post-commit.py`（永不阻塞提交）。

## 环境变量与隐私

所有运行数据默认留在本地。为向后兼容历史项目名，环境变量统一沿用 `DSH_RAG_*` 前缀：

| 变量 | 用途与默认值 |
| --- | --- |
| `DSH_RAG_PROJECTS_ROOT` | 项目总目录；安装版默认当前 Git 仓库（或当前目录）的父目录，源码运行默认仓库父目录 |
| `DSH_RAG_DATA` | 数据目录（归档游标、看板锁、安装记录）；安装版位于 `~/.workspace-memory/`，源码版默认 `data/` |
| `DSH_RAG_DB` | SQLite 数据库文件，默认数据目录下的 `memory.db`（诊断去重库为同目录 `*.hooks.sqlite3`） |
| `DSH_RAG_HANDOFFS_ROOT` | 无项目目录时的看板导出目录，默认数据目录下的 `handoffs/` |
| `DSH_RAG_EMBED` | 向量后端：安装版默认 `off`（纯本地 FTS5 + 路径召回）；源码运行可选 `zhipu` / `local` / `off` |
| `DSH_RAG_TOOL_PROFILE` | 工具集档位：`lite`（5 工具）、`core`（HTTP 默认，13 工具）、`full`（stdio 默认，19 工具） |
| `DSH_RAG_TOKEN` | 可选 HTTP Bearer 令牌；未设置时依赖本机回环与跨站校验 |
| `DSH_RAG_PROJECT_AUTHORITY` | 长期事实自动进包开关，默认关闭（DSH 中对应 `RAG_PROJECT_AUTHORITY`） |
| `DSH_RAG_STARTUP_ARCHIVE` | 设为 `1` 时随 MCP 启动补扫一次 DSH 会话，默认关闭 |
| `DSH_RAG_SCAN_SECONDS` | DSH 归档守护扫描间隔，默认 300 秒 |

共用同一个看板的 MCP 服务与离线 CLI 应保持相同的 `DSH_RAG_PROJECTS_ROOT` 与 `DSH_RAG_DATA`。

- **`off`（推荐默认）**：完全离线，零外部 API 请求。
- **`zhipu`**：仅在配置了 `ZHIPUAI_API_KEY` / `ZHIPU_API_KEY` / `BIGMODEL_API_KEY` 时向智谱发送待向量化文本；缺 Key 自动降级本地检索。
- **`local`**：需安装 `fastembed`（可选扩展 `[local-embed]`），本地推理。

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

重启 DSH 后确认工具列表出现 `mcp__rag__handoff_pack`。同仓库的 [dsh-rag-panel](../plugin/README.md) 提供项目概览、交接卡、检索和记忆编辑，也可通过 npm 安装 `dsh-rag-panel`。

## 会话归档

仅 DSH 用户需要定期归档会话时使用（MCP 运行时可调 `archive_sessions` 手动归档）：

| 平台 | 自启安装命令 | 卸载 |
| --- | --- | --- |
| Windows | `powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1` | 追加 `-Uninstall` |
| Linux / macOS | `bash scripts/install-autostart.sh` | 追加 `--uninstall` |

也可直接运行 `python scripts/watch_archive.py`，或设 `DSH_RAG_STARTUP_ARCHIVE=1` 启动补扫。
