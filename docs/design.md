# 设计与数据结构

## 模块分层

核心层保持纯 Python 3.10+ 标准库与零循环依赖（由 `scripts/check_imports.py` 在 CI 守护）：

| 模块 | 职责 |
| --- | --- |
| `src/server.py`、`src/mcp_schemas.py`、`src/mcp_tools.py`、`src/transport_http.py` | MCP 协议分发、声明式工具清单、业务处理器与无状态回环 HTTP 传输 |
| `src/wm_onboard.py`、`src/wm_clients.py`、`src/wm_hooks.py`、`src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`、多客户端配置托管（含 Cursor / VS Code 与祖先软链兼容）、原生 Hook 去重与延迟重验队列 |
| `src/cli.py`、`scripts/hooks/git-post-commit.py` | 本地命令行、离线看板发布、`status` 轻量 Hook 与面板后端入口 |
| `src/store.py`、`src/store_search.py`、`src/store_handoff.py`、`src/store_collab.py`、`src/schema.py` | SQLite 存储、FTS5/路径/ID 检索、交接发布、在途打卡与 Schema 迁移 |
| `src/merge.py` | 字段级三路自动合并引擎（零内部依赖） |
| `src/projects.py` | 项目名解析、非顶层路径注册表（`data/project-registry.json`）、版本检查与跨进程文件锁 |
| `src/freshness.py` | 工作区现场指纹采集、三态新鲜度红绿灯（`fresh` / `stale` / `unknown`） |
| `src/card.py` | 结构化交接渲染、写入防膨胀裁剪与分层上下文包 |
| `src/archive.py`、`scripts/watch_archive.py`、`plugin/` | 可选 DSH 会话归档与桌面面板 |

## 读写与并发模型

- **单一发布真相**：对存在项目目录的仓库，根目录 `HANDOFF.md` 是跨客户端已发布状态。`handoff_get` 与 `handoff_pack` 优先读取该文件，无项目目录时回退 SQLite 并导出副本至 `DSH_RAG_HANDOFFS_ROOT`。
- **原子写入与锁**：`checkpoint_put`、`checkpoint_promote` 与 `Stop` 本地草稿共用按项目路径派生的 `handoff_lock` 与进程内 `_lock`：
  - 托管看板写入先验 SHA-256，并发改非重叠字段时基于历史快照自动三路合并；
  - 人工维护的无托管标记 `HANDOFF.md` 始终原样保留；
  - `Stop` 自动草稿在临界区内原子校验，绝不覆盖人工或归档来源的已有草稿。

## Hook 与诊断隔离

- **无正文诊断库（`*.hooks.sqlite3`）**：独立于主库存放，只存哈希后的 `session` 键、决策指纹（`seen`，7 天 TTL）、事件统计（`activity`）和 Antigravity 延迟注入的整数记忆 ID 引用（`pending_refs`，绑定 `store_key` 与 10 分钟 TTL），**不持久化原始决策正文、路径或提示词**。
- **可靠重试与过期自检**：Antigravity `PreInvocation` 先读取 `pending_refs`、向当前数据源按 ID 精确重验 `status='active'` 并执行 `git diff --quiet <source_commit> -- <path>`，成功后才落 `seen` 并删除队列；瞬态断线时保留队列供下次重试。任何 Hook 故障默认 Fail-Open，不阻塞编辑。

## SQLite 数据模型（Schema v7）

| 表 / 索引 | 内容 |
| --- | --- |
| `meta` | 数据库结构版本（`schema_version`）与稳定数据源标识（`store_id`） |
| `projects` | 项目名、目录记录与归档标记 |
| `memories` | 交接、checkpoint、决策、踩坑、事实、待办、会话摘要（`active` / `superseded` / `draft` / `archived`） |
| `sessions` | DSH 会话台账、压缩与接力度量 |
| `vectors` | 按向量模型隔离的嵌入向量（默认 `off` 不写入；启用 `openai` 后仅支持 OpenAI 兼容 `/embeddings`） |
| `memories_fts` | FTS5 全文索引（中文 bigram 切词） |
| `pages`、`chunks` | 长文档目录项与可检索段落 |
| `handoff_snapshots` | 已发布版本（`project + revision`）对应的 Git/文件现场指纹快照 |
| `work_claims` | 多 Agent 在途模块声明与 TTL |

上下文包段序与预算裁剪见 [上下文包格式](pack-format.md)。
