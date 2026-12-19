# 工具与页面层

## MCP 工具

| 场景 | 工具 | 说明 |
| --- | --- | --- |
| 开场接手 / 复核 | `handoff_pack(project?, budget_tokens?, with_meta?, worktree?)` | 返回分层上下文包、新鲜度红绿灯（🟢/🔴/⚪）、活跃打卡与 `expected_revision`；省略 `project` 时可按 `worktree` 自动反推 |
| 读取完整交接 | `handoff_get(project?, worktree?)` | 优先读取项目根 `HANDOFF.md`，缺失时回退 SQLite 历史交接 |
| 查看结构化状态 | `checkpoint_get(project)` | 查看 SQLite 中的结构化字段与待审核草稿 |
| 发布结构化交接 | `checkpoint_put(project?, expected_revision?, worktree?, actor?, claim_id?, append?, …)` | 更新状态并同步 `HANDOFF.md`；支持 `append=true` 增量去重、非重叠字段三路自动合并、防膨胀裁剪、`synced` 时锚定现场快照并自动释放 `claim_id` |
| 直接发布正文 | `handoff_put(project, content, expected_revision?, session_id?, worktree?, actor?)` | 直接写入 Markdown 正文并同步看板 |
| 多 Agent 打卡 | `work_claim` / `work_release` | 声明正在修改的模块与文件（默认 2 小时 TTL），避免双端撞车 |
| 采纳草稿 | `checkpoint_promote(project, expected_revision?)` | 将本地候选草稿合并入正式状态并发布 |
| 检索记忆 | `recall(query, project?, path?, ids?, limit?, kinds?, include_superseded?)` | 关键词 + 可选向量 + 路径绑定精准召回；传 `ids` 可 O(k) 精确批量查验生效状态（`lite`/`core`/`full` 全档可用） |
| 写入与维护记忆 | `remember(project, kind, title, content, paths?, supersedes_id?)`、`memory_update`、`memory_recent`、`memory_stats` | 写入记忆（绑定 `paths` 时在 Git 仓库自动记录 `source_commit`；传 `supersedes_id` 显式替代同类旧决策，恢复历史决策时自动重新激活并刷新 `paths`） |
| 运维与归档 | `doctor`、`cache_stats`、`cleanup`、`archive_sessions` | 体检、缓存统计、计划清理与 DSH 会话扫描 |
| 长文档页面层 | `pages_index`、`pages_search` | 长文档目录摘要与段落检索 |

### 工具档位（`DSH_RAG_TOOL_PROFILE`）

- **`lite`（5 工具）**：`handoff_pack`、`checkpoint_put`、`remember`、`recall`、`doctor` —— 上下文占用最小，适合跨客户端日常使用。
- **`core`（13 工具，HTTP 默认）**：在 `lite` 基础上补充 `handoff_get/put`、`checkpoint_get`、`work_claim/release`、`memory_update/recent/stats`。
- **`full`（19 工具，stdio 默认）**：保留全部 DSH 归档、草稿、页面层与统计工具。

### 决策替代与恢复约束

- `supersedes_id` 仅允许用于用户记忆类型（`decision`、`pitfall`、`fact`、`todo`、`note`），严禁废弃 `checkpoint`、`handoff`、`baseline`、`session` 等系统记录，且严格限制在同一 `project` 内。
- 当历史被替代的决策（如 `A → B → A`）被重新写入并传入 `supersedes_id=B` 时，系统会先重新激活 `A`（清空其 `superseded_by`、刷新本次传入的 `paths` 与当前 `source_commit`），确认 `A` 为 `active` 后再将 `B` 置为 `superseded`，避免双失效或循环替代。

### 看板版本与发布结果

托管看板的版本为 `HANDOFF.md` 文件字节的 SHA-256（见 `handoff_pack` 末尾的 `expected_revision` 或 `handoff_get` 的 `revision`）；首次发布可传 `missing`。

| `publication.status` | 含义与处理 |
| --- | --- |
| `synced` | 看板写入成功（若并发修改互不重叠字段，服务端已自动三路合并） |
| `manual` | 状态已入库；项目已有人工维护的 `HANDOFF.md`，未覆写原文件 |
| `conflict` | 同字段存在真实并发冲突；重读最新看板合并双方内容后带新版本重试 |
| `failed` | 文件写入失败；已发布看板保留原值，草稿保留供重试 |

本地 CLI 采纳草稿复用同一套版本校验：

```sh
python src/cli.py handoff --project my-project
python src/cli.py draft --project my-project --promote --expected-revision <revision>
```

### 离线发布

MCP 不可用时，可直接用 CLI 发布已审阅的 UTF-8 Markdown（已有托管文件须提供当前 SHA-256）：

```powershell
$revision = (Get-FileHash -Algorithm SHA256 -LiteralPath ../my-project/HANDOFF.md).Hash.ToLowerInvariant()
python src/cli.py handoff_publish --project my-project --file summary.md --expected-revision $revision
```

首次创建可省略 `--expected-revision` 或传 `missing`。离线发布只更新 Markdown，后续首次结构化写入应提交完整需保留字段。

## 页面层

较长的设计稿、运维手册可按文档独立索引，按内容哈希增量跳过未改动文件（`--reindex` 强制重算）：

```sh
python src/cli.py pages --project my-project --dir path/to/docs
python src/cli.py pages --project my-project --limit 20
python src/cli.py pages --project my-project --query "部署前要验证什么"
```

变更记录导入支持先预览再落库：`python src/cli.py ingest --project my-project --dry-run`。
