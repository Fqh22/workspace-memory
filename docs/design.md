# 设计与数据结构

## 模块分层

核心层保持零循环依赖与严格导入边界（由 `scripts/check_imports.py` 守护，核心模块仅允许内部依赖 `envcfg`），运行时仅引入 4 个轻量依赖（`filelock`、`loguru`、`starlette`、`uvicorn`）：

| 模块 | 职责 |
| --- | --- |
| `src/envcfg.py`、`src/paths.py` | 双前缀环境变量读取（`WORKSPACE_MEMORY_*`，兼容 `DSH_RAG_*`）、语言切换（`en` / `zh`）与存储路径 |
| `src/server.py`、`src/mcp_schemas.py`、`src/mcp_tools.py`、`src/mcp_handoff_tools.py`、`src/mcp_protocol.py`、`src/transport_http/` | MCP 协议分发、工具清单（`lite`=5 / `core`=13 默认 / `full`=15）、Prompts/Resources、`loguru` 轮转日志与单一无状态 Streamable HTTP（`Starlette + uvicorn` ASGI） |
| `src/wm_onboard.py`、`src/wm_clients.py`、`src/wm_hooks.py`、`src/wm_hook_state.py`、`src/wm_antigravity.py` | `demo`/`init`/`resume`/`setup`/`uninstall`、多客户端配置托管（Claude Code / Codex / Antigravity / Cursor / VS Code / Gemini CLI / OpenCode）、原生 Hook 去重与延迟重验队列 |
| `src/cli.py`、`src/cli_parser.py`、`src/cli_ops.py`、`scripts/hooks/git-post-commit.py` | 本地命令行、离线看板发布、`backup`/`backup-restore`/`sync-from-file`/`snapshot`/`pitfall`/`feedback`/`status` |
| `src/store.py`、`src/store_search.py`、`src/store_handoff.py`、`src/store_pack.py`、`src/store_collab.py`、`src/store_admin.py`、`src/schema.py` | SQLite 存储、纯本地 FTS5 + 路径/通配符检索、反馈重排、交接发布、在途打卡与 Schema v8 迁移 |
| `src/merge.py` | 字段级三路自动合并引擎（零内部依赖） |
| `src/projects.py`、`src/handoff_io.py` | 项目名解析、非顶层路径注册表、版本检查、`filelock` 跨进程文件锁与 Windows 原子替换重试 |
| `src/freshness.py` | 工作区现场指纹采集、三态新鲜度红绿灯（`fresh` / `stale` / `unknown`） |
| `src/card.py` | 结构化交接渲染、写入防膨胀裁剪与分层上下文包 |
| `src/backup_ops.py`、`src/cleanup.py`、`src/doctor.py` | 校验备份/镜像/恢复、默认 dry-run 清理与健康体检 |

## 读写与并发模型

- **单一发布真相**：对存在项目目录的仓库，根目录 `HANDOFF.md` 是跨客户端已发布状态。`handoff_get` 与 `handoff_pack` 优先读取该文件，无项目目录时回退 SQLite 并导出副本至 `WORKSPACE_MEMORY_HANDOFFS_ROOT`。
- **无状态 Streamable HTTP**：默认不签发 `Mcp-Session-Id`，不因旧/未知会话 ID 返回 404，服务重启后可发起新请求。进行中的请求仍可能中断（设 `WORKSPACE_MEMORY_HTTP_STRICT_SESSION=1` 可开启严格会话校验）。
- **原子写入与锁**：`checkpoint_put`、`checkpoint_promote` 与 `Stop` 本地草稿共用按项目路径派生的 `handoff_lock` 与进程内 `_lock`，人工维护的无托管标记 `HANDOFF.md` 始终原样保留。

## Hook 与诊断隔离

- **无正文诊断库（`*.hooks.sqlite3`）**：独立于主库存放，只存哈希后的 `session` 键、决策指纹（`seen`，7 天 TTL）、事件统计（`activity`）和 Antigravity 延迟注入的整数记忆 ID 引用（`pending_refs`，绑定 `store_key` 与 10 分钟 TTL），**不持久化原始决策正文、路径或提示词**。
- **可靠重试与 Fail-Open**：Antigravity `PreInvocation` 先重验 `status='active'` 并检查 `git diff --quiet`，成功后才落 `seen`；任何 Hook 故障默认 Fail-Open，不阻塞编辑。

## SQLite 数据模型（Schema v8）

v8 在引擎层强制约束一致性：部分唯一索引 `uniq_mem_active_singleton`（同项目 `handoff`/`checkpoint` 至多一条 `active`）以及清理触发器；连接默认开启 `PRAGMA temp_store=MEMORY` 与 `PRAGMA foreign_keys=ON`。历史 `vectors`、`sessions`、`pages`、`chunks` 表保留以兼容现有 v8 数据库文件，不再写入新向量。

| 表 / 索引 | 内容 |
| --- | --- |
| `meta` | 数据库结构版本（`schema_version`）与稳定数据源标识（`store_id`） |
| `projects` | 项目名、目录记录与归档标记 |
| `memories` | 交接、checkpoint、决策、踩坑、事实、待办、会话摘要（`active` / `superseded` / `draft` / `archived`） |
| `memories_fts` | FTS5 全文索引（中文 bigram 切词） |
| `handoff_snapshots` | 已发布版本（`project + revision`）对应的 Git/文件现场指纹快照 |
| `work_claims` | 多 Agent 在途模块声明与 TTL |

## 纯本地检索

SQLite FTS5 在项目和状态范围内按 BM25 取候选。中文连续文本使用相邻双字，例如“文件锁”可以搜“文件锁”，单查“锁”可能漏掉。英文保留完整标识符，索引时补充驼峰子词。查 `server` 可以找到 `HTTPServerError`，查完整异常名时不会仅因共享 `Error` 返回别的异常。下划线和路径分隔符由 FTS5 的 `unicode61` 处理。

`recall` 与 `handoff_pack(query)` 使用相同的查询分析，后者对长问句要求更强的词面证据。低重叠改写仍可能漏召，通用词重合也可能误报。遇到这种情况，可用当前文件路径、原始错误码、配置项或已知 ID 核对。路径匹配独立于关键词过滤。基础分依次为精确文件、单层通配、跨层 `**`、目录前缀，最终排序还考虑过期、日志类型和 `helpful`/`stale` 反馈（乘子范围 `0.45–1.30`）。

### 旧索引维护

新写入和更新的记录使用新分词。现有库不会在打开时批量重写。若 `doctor` 提示缺少项目索引，或需要让历史驼峰标识符支持子词查询，确认目标库后先备份。源码目录下用 `python -B scripts/rebuild_fts.py --dry-run` 只读检查，再按需运行 `python -B scripts/rebuild_fts.py`。脚本读取 `WORKSPACE_MEMORY_DB`，兼容 `DSH_RAG_DB`。它在同一事务内重建全文索引并补齐缺失的项目索引，失败时回滚，保留原文、状态和使用计数。重建期间其他写入可能需要等待。详见[旧库索引维护与验证](ops.md#旧库索引维护)。

上下文包段序与预算裁剪见 [上下文包格式](pack-format.md)。
