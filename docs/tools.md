# 工具与页面层

## MCP 工具

| 操作 | 工具 | 用途 |
| --- | --- | --- |
| 会话开场/复核 | `handoff_pack(project?, budget_tokens?, with_meta?, worktree?)` | 读取分层上下文包、看板版本、新鲜度红绿灯（🟢/🔴/⚪）与活跃打卡；省略 `project` 时可按 `worktree` 自动反推项目 |
| 查看正文 | `handoff_get(project?, worktree?)` | 优先读取项目根的 `HANDOFF.md`，缺失时查看 SQLite 中的旧交接 |
| 查看结构化状态 | `checkpoint_get(project)` | 查看 SQLite 中的状态字段和归档草稿 |
| 更新状态 | `checkpoint_put(project?, expected_revision?, worktree?, actor?, claim_id?, append?, …)` | 提交状态并发布看板；`append=true` 支持增量去重追加列表，并发写非重叠字段时自动三路合并，自动防膨胀裁剪、`synced` 时锚定现场快照并释放 `claim_id` |
| 更新正文 | `handoff_put(project, content, expected_revision?, session_id?, worktree?, actor?)` | 保存 Markdown 交接正文并发布看板 |
| 多 Agent 打卡 | `work_claim`、`work_release` | 开工声明负责模块与文件（默认 2 小时 TTL 自动过期），防多 Agent 撞车 |
| 采纳草稿 | `checkpoint_promote(project, expected_revision?)` | 将归档草稿合并到结构化状态 |
| 检索 | `recall(query, project?, path?, limit?, kinds?)` | 关键词、可用向量与代码路径绑定合并排序；传 `path` 时可零向量精准召回关联决策 |
| 维护记忆 | `remember(project, kind, title, content, paths?)`、`memory_update`、`memory_recent`、`memory_stats` | 追加（支持 `paths` 绑定代码路径）、编辑、查看与统计记忆 |
| 检查与归档 | `doctor`、`cache_stats`、`cleanup`、`archive_sessions` | 检查运行状态、缓存指标，计划清理或手动扫描会话 |
| 长文档 | `pages_index`、`pages_search` | 按项目列出页面摘要或检索段落 |

工具参数以 MCP 客户端返回的 `tools/list` 为准。DSH 安装器将服务名配置为 `rag`，因此会显示为 `mcp__rag__handoff_pack` 等名称。HTTP 通用模式默认使用 `core` 工具档位（隐藏 DSH 专属工具以降低上下文开销），stdio 模式默认使用 `full` 档位保留完整 DSH 工具；可通过 `DSH_RAG_TOOL_PROFILE=lite|core|full` 覆盖。轻量模式仅提供 `handoff_pack`、`checkpoint_put`、`remember`、`recall` 和 `doctor`。非顶层项目路径可在 `data/project-registry.json` 中显式登记。

`validation` 是已执行的检查及结果列表。`files` 每项可含 `path` 和 `why`，已有的路径字符串也可读取。`source_refs` 每项提供 `session_id` 和非负整数 `seq`，需要定位到已知原文事件。归档草稿可以带来自写入事件的指针，确认后再采纳。

### 看板版本与发布结果

现有托管看板的版本是文件字节的 SHA-256。在 `handoff_get` 的结构化结果里读取 `revision`，或在 `handoff_pack` 的文本末尾读取 `expected_revision`。将该版本传给下一次写入。项目目录存在但看板缺失时，开场包可返回 `missing`，表示首次发布的前置条件。

| `publication.status` | 处理方式 |
| --- | --- |
| `synced` | 看板写入成功 |
| `manual` | 状态已入库，原有手工看板由其作者维护 |
| `conflict` | 重新读取看板，合并双方确认的内容后带新版本重试 |
| `failed` | 检查返回的路径或错误。SQLite 可能已更新，已发布看板仍保留原值。采纳失败时草稿会保留，用重新读取的版本重试 |

本地 CLI 采纳草稿使用同一套版本检查。更新现有托管看板前，用 `handoff --project my-project` 读取 `revision`，再运行 `python src/cli.py draft --project my-project --promote --expected-revision <revision>`。检查返回的 `publication.status`。

没有项目目录时，MCP 读取 SQLite，写入可导出到 `DSH_RAG_HANDOFFS_ROOT`。该导出目录用于保存可读副本。需要跨客户端共享正式看板时，应将项目放在已配置的项目根下。

### 离线发布

MCP 不可用时，可以直接发布已审阅的 UTF-8 Markdown。已有托管文件必须带当前 SHA-256。

```powershell
$revision = (Get-FileHash -Algorithm SHA256 -LiteralPath ../my-project/HANDOFF.md).Hash.ToLowerInvariant()
python src/cli.py handoff_publish --project my-project --file summary.md --expected-revision $revision
```

首次创建时可以省略 `--expected-revision`，或传 `missing`。离线发布只写文件，新会话可以通过 MCP 读取该文件。之后首次恢复结构化写入时，应重新提交要保留的字段，避免把离线发布前的 SQLite 状态带回。

## 页面层

较长的设计稿、运维手册可按文档单独索引。页面存标题、摘要和时效，切块存可检索段落。索引周期与交接卡独立。

```bash
python src/cli.py pages --project my-project --dir path/to/docs
python src/cli.py pages --project my-project --limit 20
python src/cli.py pages --project my-project --query "部署前要验证什么"
```

默认按内容哈希跳过未修改文件。用 `--reindex` 强制重算。搜索结果中的 `stale` 表明已超过页面的时效阈值。变更记录若要作为记忆导入，可先运行 `python src/cli.py ingest --project my-project --dry-run`，审阅结果后去掉 `--dry-run`。
