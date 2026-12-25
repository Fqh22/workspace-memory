# 工具、CLI 与页面层

## MCP 工具

| 场景 | 工具 | 说明 |
| --- | --- | --- |
| 开场接手 / 复核 | `handoff_pack(project?, budget_tokens?, with_meta?, worktree?)` | 返回分层上下文包、Git 新鲜度红绿灯（🟢/🔴/⚪）、7 天内到期/已过期复审提醒、活跃打卡与 `expected_revision`；省略 `project` 时可按 `worktree` 自动反推 |
| 读取完整交接 | `handoff_get(project?, worktree?)` | 优先读取项目根 `HANDOFF.md`，缺失时回退 SQLite 历史交接 |
| 查看结构化状态 | `checkpoint_get(project)` | 查看 SQLite 中的结构化字段与待审核草稿 |
| 发布结构化交接 | `checkpoint_put(project?, expected_revision?, worktree?, actor?, claim_id?, append?, pin_decisions?, …)` | 更新状态并同步 `HANDOFF.md`；支持 `append=true` 增量去重、非重叠字段三路自动合并、防膨胀裁剪、`pin_decisions`（支持 `expires_at`）、`synced` 时锚定现场快照并自动释放 `claim_id` |
| 直接发布正文 | `handoff_put(project, content, expected_revision?, session_id?, worktree?, actor?)` | 直接写入 Markdown 正文并同步看板 |
| 多 Agent 打卡 | `work_claim` / `work_release` | 声明正在修改的模块与文件（默认 2 小时 TTL），避免双端撞车（不锁源码） |
| 采纳草稿 | `checkpoint_promote(project, expected_revision?)` | 将本地候选草稿合并入正式状态并发布 |
| 检索记忆 | `recall(query?, project?, path?, all_projects?, ids?, limit?, kinds?, include_superseded?)` | 项目范围内按关键词 + 可选向量（默认 `off`，启用后仅支持 OpenAI 兼容 `/embeddings`）+ 路径绑定精准召回；传 `ids` 可 O(k) 精确批量查验生效状态（`lite`/`core`/`full` 全档可用） |
| 写入与维护记忆 | `remember(project, kind, title, content, paths?, replace_paths?, supersedes_id?, expires_at?)`、`memory_update(id, title?, content?, expires_at?, feedback?)`、`memory_recent`、`memory_stats` | 写入记忆（绑定 `paths` 时自动记录 `source_commit`；传 `expires_at` 登记到期复审日；开启异步向量时后台入队不阻塞）；`memory_update` 支持空串清除到期日及记录 `helpful`/`stale` 检索反馈（拒绝修改结构化 `handoff`/`checkpoint`/`baseline`）；`memory_stats` 展示后台向量队列待处理数 |
| 运维与归档 | `doctor`、`cache_stats`、`cleanup`、`archive_sessions` | 体检（含 v8 唯一性/非活跃向量/快照对齐/到期复审检查）、缓存统计、计划清理（含 `neverUsedOld.items` 与 `staleFeedback`）与 DSH 会话扫描 |
| 长文档页面层 | `pages_index`、`pages_search` | 长文档目录摘要与段落检索 |

### 项目归属与路径召回规则

- **`recall` 作用域**：
  - **stdio 模式**：省略 `project` 时自动从当前工作目录识别所属项目，绝不静默带入隔壁仓库的记忆；无法识别时返回明确报错，要求传入 `project` 或显式设置 `all_projects=true`。
  - **HTTP 模式**：服务端工作目录不代表调用方项目，省略 `project` 时必须显式传入 `project` 或 `all_projects=true`。
  - `project` 与 `all_projects=true` 互斥，同时传入会返回错误。
- **路径匹配与排序**：
  - 精确文件路径优先于目录前缀与通配符规则，再按路径具体程度、更新时间和稳定 ID 排序，单次 Hook 返回上限为 3 条（同会话去重）。
  - 各平台都忽略路径大小写，`*` 与 `?` 只匹配单个路径段。`src/pay*.py` 可匹配 `src/pay_retry.py`，不会匹配 `src/payroll/book.py`。从 1.2 升级时请检查旧规则，跨目录使用单独的 `**` 段，例如 `src/**/*.py` 覆盖 `src/pay.py` 和 `src/payroll/book.py`。
  - 同项目、同标题、同正文默认复用原记录，绑定不变。确需改绑时，用原类型、标题和正文再次调用 `remember`，传入 `replace_paths=true` 和完整的 `paths`（1 至 12 条）。CLI 使用 `--replace-paths` 并重复指定 `--path`。仅生效的普通记忆可改绑。此操作保留 ID，按现有 Git 提交刷新依据，不能与 `supersedes_id` 同用。
- **新鲜度一致性与采样边界**：
  - MCP `handoff_pack` 与 CLI `resume` 对同一 `expected_revision` 读取同一份快照元数据并执行相同的 Git 状态判定，保证两端红绿灯一致。
  - Git 状态解析使用 `git status --porcelain=v1 -z -uall`，原生支持中文等非 ASCII 文件名与重命名。
  - 单次快照最多对 25 个脏文件计算内容哈希；当未提交文件超过 25 个时，新鲜度会明确降级为 `⚪` 并提示覆盖范围，不给假绿灯。

### 纯关键词+路径（`off`）vs 混合向量（`openai`）

- **默认（`EMBED=off`）**：`recall` 走本地 SQLite FTS5（中文 bigram + 英文/符号分词）+ 确定性路径/ID 匹配，零外部请求，无关查询干净返回空结果，Hook 行为完全一致。
- **可选（`EMBED=openai`）**：叠加 OpenAI 兼容 `/embeddings` 余弦相似度，与 FTS5 经 `RRF`（`k=60`）融合后再叠加路径打分；适合换说法搜 `recall(query=...)` 与 `pages_search`，代价是网络延迟、数据外发（接本机 Ollama/vLLM 可免外发）以及无关问题可能硬凑弱相关 top-1。Hook 与纯 `path=`/`ids=` 检索不依赖向量。完整对比见 [设计与数据结构](design.md#检索模式对比纯关键词与混合向量)。

### 工具档位（`WORKSPACE_MEMORY_TOOL_PROFILE`）

手动接入独立 stdio 客户端时，启动命令 `uvx workspace-memory --lite` 就能试用五工具档。由 `setup` 管理的客户端请保留原有命令，可在启动环境设置 `WORKSPACE_MEMORY_TOOL_PROFILE=lite`（或 `full`）。全部 19 个工具均提供英文 Schema 与 MCP `2025-06-18` `annotations`（区分 `readOnlyHint` 等提示）。

- **`lite`（5 工具）**：`handoff_pack`、`checkpoint_put`、`remember`、`recall`、`doctor` —— 上下文占用最小，适合跨客户端日常使用。
- **`core`（13 工具，stdio 与 HTTP 均默认）**：在 `lite` 基础上补充 `handoff_get/put`、`checkpoint_get`、`work_claim/release`、`memory_update/recent/stats`。
- **`full`（19 工具）**：保留全部 DSH 归档、草稿、页面层与统计工具。

### 决策替代与结构化记录保护

- `supersedes_id` 仅允许用于用户记忆类型（`decision`、`pitfall`、`fact`、`todo`、`note`），严禁废弃 `checkpoint`、`handoff`、`baseline`、`session` 等系统记录，且严格限制在同一 `project` 内。
- 当历史被替代的决策（如 `A → B → A`）被重新写入并传入 `supersedes_id=B` 时，系统会先重新激活 `A`（清空其 `superseded_by`、刷新本次传入的 `paths` 与当前 `source_commit`），确认 `A` 为 `active` 后再将 `B` 置为 `superseded`，避免双失效或循环替代。
- 普通编辑入口（MCP `memory_update`、CLI `update` 与面板普通编辑）会拒绝修改 `handoff`、`checkpoint`、`baseline` 记录；正式交接必须走带 `expected_revision` 校验的 `checkpoint_put` 或 `handoff_put`。

### 常用 CLI 入口

```sh
uvx workspace-memory --version
uvx workspace-memory demo
uvx workspace-memory init --dry-run             # 在自己的项目中先看首卡，再运行 init
uvx workspace-memory resume                      # 精简人类交接视图
uvx workspace-memory resume --path src/pay.py    # 只读预览路径决策（不消耗去重）
uvx workspace-memory resume --full               # 完整机器视图与 expected_revision
uvx workspace-memory recall --path src/pay.py    # 默认当前项目；加 --all-projects 跨项目检索
uvx workspace-memory doctor --plain
uvx workspace-memory status --stats --plain

# v1.5：检索反馈、低频清理与可移植导出/导入包（源码或安装版）
python src/cli.py feedback --id 123 --rating helpful   # 或 stale
python src/cli.py cleanup --stale-feedback             # 仅预览；加 --apply 软归档
python src/cli.py export --project my-project --output my-project.bundle.json
python src/cli.py import --file my-project.bundle.json --dry-run
python src/cli.py import --file my-project.bundle.json --write-handoff
```

`export` 默认脱敏用户家目录与 `Bearer`/`sk-`/`gh*_`/`AIza` 类凭证（`--no-redact` 保留原文，`--include-superseded` 附带失效记录）；`import` 支持 `--project` 改名导入且天然幂等。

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
uvx workspace-memory handoff --project my-project
uvx workspace-memory draft --project my-project --promote --expected-revision <revision>
```

### 离线发布

MCP 不可用时，可直接用 CLI 发布已审阅的 UTF-8 Markdown（已有托管文件须提供当前 SHA-256）：

```powershell
$revision = (Get-FileHash -Algorithm SHA256 -LiteralPath ../my-project/HANDOFF.md).Hash.ToLowerInvariant()
uvx workspace-memory handoff_publish --project my-project --file summary.md --expected-revision $revision
```

首次创建可省略 `--expected-revision` 或传 `missing`。离线发布只更新 Markdown，后续首次结构化写入应提交完整需保留字段。

## 页面层

较长的设计稿、运维手册可按文档独立索引，按内容哈希增量跳过未改动文件（`--reindex` 强制重算）：

```sh
uvx workspace-memory pages --project my-project --dir path/to/docs
uvx workspace-memory pages --project my-project --limit 20
uvx workspace-memory pages --project my-project --query "部署前要验证什么"
```

变更记录导入支持先预览再落库：`uvx workspace-memory ingest --project my-project --dry-run`。

## MCP Prompts 与 Resources

stdio 与 Streamable HTTP 均已声明标准 MCP `prompts` 与 `resources` 能力，方便无原生 Hook 的客户端直接触发交接与挂载上下文：

- **Prompts**（`prompts/list`、`prompts/get`）：
  - `resume`（可选参数：`project`、`budget_tokens`）：自动附带实时 `handoff_pack`，提醒核对 Git 新鲜度并继续 `next`。
  - `handoff`（可选参数：`project`、`actor`）：自动带入 `expected_revision`，引导安全调用 `checkpoint_put` 并处理版本冲突。
  - `remember-rule`（可选参数：`project`、`path`、`topic`）：引导调用 `remember` 沉淀绑定路径的持久决策或踩坑。
- **Resources**（`resources/list`、`resources/templates/list`、`resources/read`）：
  - `workspace-memory://projects/{project}/handoff`：已发布的 `HANDOFF.md` 正文。
  - `workspace-memory://projects/{project}/pack`：含 Git 新鲜度与在途声明的分层上下文包。
  - `workspace-memory://projects/{project}/decisions`：生效中的路径绑定决策与踩坑列表。
