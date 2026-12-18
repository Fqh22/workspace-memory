# 安装与接入

使用 Git 和 Python 3.10+，按 [README 快速开始](../README_ZH.md#快速开始) 创建虚拟环境并安装依赖。下文命令中的 `python` 指这个虚拟环境的解释器。

## 接入 DSH

配置脚本以已初始化的 profile 为目标，默认安装 stdio MCP 和本地链接的面板。脚本会备份修改的配置。

| 操作 | Windows `scripts/install.ps1` | macOS / Linux `scripts/install.sh` |
| --- | --- | --- |
| 查看执行计划 | `-DryRun` | `--dry-run` |
| 选择 Web profile | `-Profile web` | `--profile web` |
| 仅配置 MCP | `-SkipPanel` | `--skip-panel` |
| 卸载安装项 | `-Uninstall` | `--uninstall` |

手动接入时，在目标 profile 的 `cordis.patch.yml` 末尾新增带 `- insert:` 的条目。桌面和 Web profile 各自加载自己的配置。把示例的路径替换成绝对路径。POSIX 上的解释器通常是 `<repo>/.venv/bin/python`。

```yaml
- insert:
    - id: dsh-rag
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: rag
        transport: stdio
        command: 'C:\path\to\dsh-rag\.venv\Scripts\python.exe'
        args: ['C:\path\to\dsh-rag\src\server.py']
        cwd: 'C:\path\to\dsh-rag\src'
        env:
          PYTHONIOENCODING: utf-8
        toolCallTimeoutMs: 120000
        failOnStartupError: false
```

重启 DSH，确认工具列表出现 `mcp__rag__handoff_pack`。DSH 的 stdio 子进程使用 MCP 条目的 `config.env`。如果配置桥过滤 `DSH_*` 环境变量，可通过自有启动脚本为 Python 进程传递这些设置。其他支持 stdio 的 MCP 客户端也可用同一解释器和 `src/server.py`，环境变量按客户端的配置格式传入。

## HTTP 接入与轻量 Hook（推荐多客户端共用）

核心交接、MCP 与 FTS5/路径检索均为纯 Python 标准库零依赖，可直接启动或通过 `pip install -e .` 安装为命令行入口：

```bash
python src/server.py --http 127.0.0.1:8765
# 或安装后：workspace-memory-server --http 127.0.0.1:8765
```

MCP 客户端使用 `http://127.0.0.1:8765/mcp`（HTTP 模式默认启用 `core` 精简工具集，可通过 `DSH_RAG_TOOL_PROFILE=full` 展开全部工具）。服务提供无状态 JSON-RPC POST，支持通知、单条与批量请求。`GET /healthz` 返回服务版本、工具档位和数据库路径。`GET /mcp` 返回 405，服务仅提供 JSON 响应。

HTTP 传输只接受回环 `Host`。监听在回环地址时，非回环对端也会被拒绝。`POST /mcp` 的 `Content-Type` 必须是 `application/json`。`Sec-Fetch-Site: cross-site` 和与 `Host` 不一致的跨源 `Origin` 返回 403。`DELETE /mcp`、`OPTIONS` 和 `GET /healthz` 使用同一套回环与跨站检查，且不会返回 `Access-Control-Allow-Origin`。未设置令牌时，本机 MCP 客户端不需要额外请求头。设置 `DSH_RAG_TOKEN` 后，`/mcp` 与 `/healthz` 都要带 `Authorization: Bearer <token>`，缺失或错误返回 401。跨机器访问请把服务留在回环地址上，由反向代理做 TLS 和认证，并把上游 `Host` 写成回环地址（例如 `127.0.0.1:8765`）。

### 外部 Hook 接入

可在客户端 `SessionStart` Hook 或仓库 `.git/hooks/post-commit` 中调用轻量状态检查，无需完全依赖提示词提醒：

```bash
python -B src/cli.py status --worktree /path/to/repo --plain
# Git post-commit 封装脚本（永不阻塞提交）：
python scripts/hooks/git-post-commit.py
```

## 环境变量与隐私

| 变量 | 用途与默认值 |
| --- | --- |
| `DSH_RAG_PROJECTS_ROOT` | 项目根集合，默认是本仓库的父目录 |
| `DSH_RAG_DATA` | 数据目录，默认是仓库的 `data/`，含归档游标和看板锁 |
| `DSH_RAG_DB` | SQLite 文件，默认是数据目录下的 `memory.db` |
| `DSH_RAG_HANDOFFS_ROOT` | 项目目录缺失时的导出位置，默认是仓库的 `data/handoffs/` |
| `DSH_RAG_EMBED` | 向量后端，默认 `zhipu`，可选 `local` 或 `off` |
| `DSH_RAG_TOOL_PROFILE` | 工具集档位：`core`（HTTP 默认，13 工具）或 `full`（stdio 默认，全部 19 工具） |
| `DSH_RAG_PROJECT_AUTHORITY` | 项目归属可信时的事实注入开关，默认关闭，DSH 里使用 `RAG_PROJECT_AUTHORITY` |
| `DSH_RAG_STARTUP_ARCHIVE` | 设为 `1` 时随 MCP 启动补扫一次 DSH 会话，默认关闭 |
| `DSH_RAG_SCAN_SECONDS` | 归档守护扫描间隔，默认 300 秒 |
| `DSH_RAG_TOKEN` | 可选。设置后 HTTP 的 `/mcp` 与 `/healthz` 要求 `Authorization: Bearer`。未设置则只靠回环与跨站检查。环境变量仍使用 `DSH_RAG_*` 前缀 |

使用同一个看板的 MCP 服务和离线 CLI 应设置相同的数据目录、项目根和导出目录，以共享文件锁与路径解析。

- **`zhipu`** 默认使用 `embedding-3`。配置凭证后，待向量化的文本会发送给智谱。程序依次查找 `ZHIPUAI_API_KEY` / `ZHIPU_API_KEY` / `BIGMODEL_API_KEY`、Windows 用户环境设置、仓库 `data/.zhipu_key`。凭证在本机管理。
- **`local`** 需要 `fastembed`。首次使用可能下载模型，准备好模型后可本地推理。
- **`off`** 仅运行关键词检索与本地存储。云向量缺少凭证或暂时不可用时，关键词检索仍可使用。

更换向量模型后按 [运维指南](ops.md) 重建向量。工作区约定可跟随代码提交到 Git，而运行数据库、日志、会话原文和凭证应留在本机。准备公开 `HANDOFF.md` 时审阅正文中的路径、会话指针和项目状态。

## 会话归档

在 MCP 服务运行时可调用 `archive_sessions` 手动归档。需要定期扫描 DSH 会话时，再安装守护进程。

| 平台 | 命令 |
| --- | --- |
| Windows | `powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1` |
| Linux / macOS | `bash scripts/install-autostart.sh` |

卸载使用 `-Uninstall` 或 `--uninstall`。请先通过脚本的帮助或源码核对当前平台的自启配置。还可以直接运行 `python scripts/watch_archive.py`，或用 `DSH_RAG_STARTUP_ARCHIVE=1` 启用启动补扫。

## 面板

同仓库的 [dsh-rag-panel](../plugin/README.md) 提供项目概览、交接卡、检索和记忆编辑。它调用本地 Python CLI，使用与 CLI 相同的仓库、配置和数据库。安装脚本会把本地插件链接到选定 profile。也可以为已配置 Python 后端的 profile 安装 [npm 包](https://www.npmjs.com/package/dsh-rag-panel)。
