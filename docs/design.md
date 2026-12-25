# 设计与数据结构

## 模块分层

核心层保持零循环依赖与严格导入边界（由 `scripts/check_imports.py` 在 CI 守护，核心模块仅允许内部依赖 `envcfg`），运行时仅引入 5 个轻量依赖（`filelock`、`httpx`、`loguru`、`starlette`、`uvicorn`）：

| 模块 | 职责 |
| --- | --- |
| `src/server.py`、`src/mcp_schemas.py`、`src/mcp_tools.py`、`src/transport_http.py` | MCP 协议分发、英文工具清单（含 `annotations`）、Prompts/Resources、`loguru` 轮转日志（`mcp.log` + `WARNING+` `errors.log`）与 Streamable HTTP（`2025-06-18`）传输（`Starlette + uvicorn` ASGI，`LocalThreadingHTTPServer` 兼容回退） |
| `src/wm_onboard.py`、`src/wm_clients.py`、`src/wm_hooks.py`、`src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`、多客户端配置托管（Claude Code / Codex / Antigravity / Cursor / VS Code / Gemini CLI / OpenCode 与祖先软链兼容）、原生 Hook 去重与延迟重验队列 |
| `src/cli.py`、`scripts/hooks/git-post-commit.py` | 本地命令行、离线看板发布、`export`/`import`/`feedback`、`status` 轻量 Hook 与面板后端入口 |
| `src/store.py`、`src/store_search.py`、`src/store_handoff.py`、`src/store_collab.py`、`src/schema.py` | SQLite 存储、后台异步向量化队列（`WORKSPACE_MEMORY_ASYNC_EMBED=1`）、FTS5/路径/ID 检索、反馈重排、交接发布、在途打卡与 Schema v8 迁移 |
| `src/bundle.py` | 可移植项目导出/导入包（`workspace-memory-bundle/v1` JSON，默认脱敏本机路径与密钥模式，幂等导入） |
| `src/merge.py` | 字段级三路自动合并引擎（零内部依赖） |
| `src/projects.py` | 项目名解析、非顶层路径注册表（`data/project-registry.json`）、版本检查、`filelock` 跨进程文件锁与 Windows 原子替换重试 |
| `src/freshness.py` | 工作区现场指纹采集、三态新鲜度红绿灯（`fresh` / `stale` / `unknown`） |
| `src/card.py` | 结构化交接渲染、写入防膨胀裁剪与分层上下文包 |
| `src/embed.py` | 可选 OpenAI 兼容 `/embeddings` 客户端（`httpx` 连接池，默认 `off`） |
| `src/archive.py`、`scripts/watch_archive.py`、`plugin/` | 可选 DSH 会话归档与桌面面板 |

## 读写与并发模型

- **单一发布真相**：对存在项目目录的仓库，根目录 `HANDOFF.md` 是跨客户端已发布状态。`handoff_get` 与 `handoff_pack` 优先读取该文件，无项目目录时回退 SQLite 并导出副本至 `WORKSPACE_MEMORY_HANDOFFS_ROOT`（兼容旧名 `DSH_RAG_HANDOFFS_ROOT`）。
- **原子写入与锁**：`checkpoint_put`、`checkpoint_promote` 与 `Stop` 本地草稿共用按项目路径派生的 `handoff_lock` 与进程内 `_lock`：
  - 托管看板写入先验 SHA-256，并发改非重叠字段时基于历史快照自动三路合并；
  - 人工维护的无托管标记 `HANDOFF.md` 始终原样保留；
  - `Stop` 自动草稿在临界区内原子校验，绝不覆盖人工或归档来源的已有草稿。

## Hook 与诊断隔离

- **无正文诊断库（`*.hooks.sqlite3`）**：独立于主库存放，只存哈希后的 `session` 键、决策指纹（`seen`，7 天 TTL）、事件统计（`activity`）和 Antigravity 延迟注入的整数记忆 ID 引用（`pending_refs`，绑定 `store_key` 与 10 分钟 TTL），**不持久化原始决策正文、路径或提示词**。
- **可靠重试与过期自检**：Antigravity `PreInvocation` 先读取 `pending_refs`、向当前数据源按 ID 精确重验 `status='active'` 并执行 `git diff --quiet <source_commit> -- <path>`，成功后才落 `seen` 并删除队列；瞬态断线时保留队列供下次重试。任何 Hook 故障默认 Fail-Open，不阻塞编辑。

## SQLite 数据模型（Schema v8）

v8 在引擎层强制约束一致性：部分唯一索引 `uniq_mem_active_singleton`（同项目 `handoff`/`checkpoint` 至多一条 `active`）、触发器 `trg_memories_inactive_del_vec`（置 `superseded`/`archived` 自动删向量）与 `trg_memories_del_cleanup`（删除记忆自动清向量并置空会话外键）；连接默认开启 `PRAGMA temp_store=MEMORY` 与 `PRAGMA foreign_keys=ON`。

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

## 检索模式对比：纯关键词与混合向量

Workspace Memory 默认关闭向量（`WORKSPACE_MEMORY_EMBED=off`），可选语义向量仅支持 OpenAI 兼容 `/embeddings`（`WORKSPACE_MEMORY_EMBED=openai`）。

| 对比维度 | 纯关键词 + 路径（`EMBED=off`，默认） | 混合向量 + 关键词 + 路径（`EMBED=openai`，可选） |
| --- | --- | --- |
| **检索机制** | SQLite FTS5（`tokenize_zh`：中文 bigram + 英文/符号分词，BM25）+ 确定性精确/通配路径打分 + 反馈权重（`helpful`/`stale` 乘子 `0.45x`–`1.30x`） | SQLite FTS5 + OpenAI 兼容 `/embeddings` 余弦相似度，经倒数排名融合（`RRF`，`k=60`）+ 确定性路径打分 + 类型降权（`changelog`/`session`）+ 反馈权重（`helpful`/`stale`） |
| **Hook 与 `handoff_pack`** | 完全一致：只读 `HANDOFF.md` 与确定性路径/通配规则（精确文件 > 通配/目录） | 完全一致：Hook 与 `handoff_pack` 从不调用向量接口 |
| **专有名词、函数名、文件名、错误码** | 毫秒级、精确、可复现 | 同样由 FTS5 分支保障命中 |
| **改说法 / 同义词 `recall(query=...)` 与 `pages_search`** | 若查询词与原文无重叠 token（例如存储“重试必须复用幂等键”，检索“防止重复扣款”），可能漏召回 | 可跨同义词和不同表述召回语义相近记录 |
| **无关 / 不可答问题** | 无词面重叠时干净返回空结果 | 余弦相似度总能找出“最接近”的向量，易硬凑弱相关 top-1，依赖项目隔离与人工判断 |
| **联网、隐私、延迟与费用** | 零外部请求、零额外延迟与费用、纯离线 | 写入与查询文本会发往配置的 `/embeddings` 地址（本机回环 Ollama/vLLM 可免 Key）；增加网络 RTT，失败自动降级回 FTS5 |
| **维护成本与加速依赖** | 零维护 | 向量按模型标签隔离（`openai/<model>` 或 `openai/<model>@<dim>`）；换模型或改维度须跑 `scripts/reembed.py`（补算历史离线记录用 `scripts/backfill_vectors.py`）。可选 `pip install workspace-memory[vectors]`（`numpy`）加速余弦计算，未装自动回退纯标准库 `array`/`math` |

**怎么选**：
- **默认保持 `off`**：覆盖绝大多数日常代码交接、路径防坑提醒、精确符号/报错检索以及离线/隐私敏感仓库。
- **按需开启 `openai`**（注重隐私可接本机 Ollama/vLLM 回环地址）：仅当沉淀了大量跨会话笔记、经常用自然语言换说法搜 `recall(query=...)` 或 `pages_search` 时再启用。

上下文包段序与预算裁剪见 [上下文包格式](pack-format.md)。
