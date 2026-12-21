# HANDOFF · Workspace Memory

> 当前发布：`v1.3.0`（提交 `108a9fd`，2026-12-20）
> 产品定位：换一个 Agent，接着做对下一步。跨客户端活跃交接态写在项目根 `HANDOFF.md`，文件级决策按路径召回。

## 当前状态

- 安装入口：`uvx workspace-memory`。源码入口：`python src/cli.py` / `python src/server.py`。
- 默认向量：OpenAI 兼容 `/embeddings`。未设置 `WORKSPACE_MEMORY_EMBED` / `DSH_RAG_EMBED` 时，安装命令和源码入口都启用该后端。默认模型 `text-embedding-3-small`，默认地址 `https://api.openai.com/v1`。
- 向量需要 API key（`OPENAI_API_KEY` 或 `WORKSPACE_MEMORY_EMBED_API_KEY`）和网络。缺 key、请求失败或没有当前模型向量时，`recall` 仍用本地 FTS5 与路径匹配。
- 设 `WORKSPACE_MEMORY_EMBED=off` 或 `DSH_RAG_EMBED=off` 后完全关闭向量，检索只走本地 FTS5 与路径匹配。
- 演示和离线自测会把向量设为 `off`，因此不需要模型密钥。
- `recall` 默认限定当前项目；跨项目必须显式 `all_projects=true` / `--all-projects`。
- 新鲜度三态：🟢 最新 / 🔴 已过期 / ⚪ 无法比对。缺快照、worktree 分叉或 Git 超时不给假绿灯。
- 环境变量新名是 `WORKSPACE_MEMORY_*`，旧名 `DSH_RAG_*` 继续可用。
- 离线验收：`python -B scripts/run_selftests.py --plugin`。演示：`workspace-memory demo`。

## 下一步

1. 在真实 Codex / Claude Code / Antigravity 会话里分别记录：配置已写入、客户端实际触发、模型按交接继续。这三层目前仍主要靠模拟事件和自测覆盖。
2. 对比 `lite` / `core` / `full` 的工具选择成功率、提示长度和缺失能力。
3. 在多文件补丁和大型仓库里计量 Hook 启动、Git 检查与本地检索延迟。

## 不要再提

- 后台模型自动改写记忆
- 强制第三方依赖或云同步
- 把 `recall` 分数当成事实
- 把“Hook 返回了上下文”说成“模型已经采纳”

## 历史研究（2026-11，已过时）

早期仓库名是 `dsh-rag`。当时的 census 结论是：不要从对话猜项目，不要重建会话回放器，不要按项目推送零消费的 pitfall。那些止损线仍然成立。

已经变化、不要再按旧文执行的部分：

- `recall` 在 v1.3 起默认按当前项目过滤，不再把 `project` 只当展示字段。
- 向量默认已改为 OpenAI 兼容 `/embeddings`，不再使用其他向量后端。
- 仓库交接正文以本节以上的当前状态为准。
