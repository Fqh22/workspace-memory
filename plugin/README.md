# dsh-rag-panel

DeepSeek Harness 面板插件，用于查看交接卡、浏览和检索项目记忆、编辑记忆条目。可在新会话收到第一条用户消息后提示读取 `handoff_pack`。

## 安装

先准备 Python 后端，再运行 [Workspace Memory 安装脚本](https://github.com/Fqh22/workspace-memory/blob/main/docs/install.md)。默认将 MCP 和面板装入同一个 DSH profile。安装完成后重启 DSH，从右下角打开面板。

已配置 Python 后端时，可以在目标 DSH profile 目录直接安装 npm 包。

```text
pnpm add dsh-rag-panel
```

在 profile 的 `package.json` 将 `dsh-rag-panel` 加入 `dsh.profile.bundles`，再重启 DSH。

## 配置与排查

| 设置 | 作用 |
| --- | --- |
| `WORKSPACE_MEMORY_ROOT` / `DSH_RAG_ROOT` | 指向 Workspace Memory 仓库根目录，内含 `src/cli.py`。未设置时依次探测插件上级目录及默认工作区路径。 |
| `WORKSPACE_MEMORY_PYTHON` / `DSH_RAG_PYTHON` | 显式指定 Python。默认优先使用仓库的 `.venv`，再查找 PATH 上的解释器。 |
| `WORKSPACE_MEMORY_AUTO_INJECT=off` / `DSH_RAG_AUTO_INJECT=off` | 关闭开场提示，面板仍可浏览、检索和编辑。 |

面板由 DSH 宿主启动 CLI。自定义数据库或项目根时，让宿主进程和 MCP 子进程使用一致的路径配置。开场提示依赖 DSH 的会话事件接口，升级 DSH 后可通过工具列表和注入日志分别检查 MCP 与提示链路。

许可证为 MIT。
