# Workspace Memory 产品路线图

核心场景是**换一个 Agent，接着做对下一步**。接手者需要知道上次完成了什么、哪些路径约束仍然有效、现场变了哪里，以及下一步需要确认什么。

- **信任底线（防坏不防长）**：
  1. 数据透明、用户拥有（人可直接读、改、删）；
  2. 状态诚实、认不清绝不静默写入（不覆盖手工编辑、不虚报命中）；
  3. 默认隔离、跨界显式（避免上下游串污染，但不把隔离死绑在 Git 目录上；路径绑定是代码场景的增强能力，而不是全部工作的准入门槛）；
  4. 新能力可开关、可干净退场（艺术、学习等垂直领域优先以外挂扩展 / DLC 形态试水，不僵化也不拖累本体）。
- **与客户端生态的分工**：静态项目规范通常放在 `AGENTS.md` / `CLAUDE.md`，个人偏好可交给客户端原生记忆，历史会话检索可交给客户端原生入口；本工具核心聚焦**跨客户端活跃交接态（`HANDOFF.md`）**与按需决策/踩坑沉淀。
- **当前暂缓（按条件重估，非永久禁令）**：后台模型自动改写记忆、重型外部服务/独立向量库、隐藏接管用户 Git 分支或 worktree、云端同步与管理网页。若未来真实使用场景出现明确需求，再按外挂或可选项重估。
- **版本策略**：语义化版本递进。修复与体验打磨按补丁/次版本清晰交付，每次发布前均以离线自测矩阵和隔离实跑验真。
- **本地检索默认**：当前仅保留纯本地 SQLite FTS5 + 确定性路径/通配符匹配（零外部请求、无后台模型调用）。若未来纯本地检索在真实查询上明显不足，再重新评估可选检索扩展。

## v1.3.0 · 可信的项目归属、跨端一致与一分钟可验证

| 用户问题 | 本版交付 | 验收方式 |
|---|---|---|
| 省略项目时担心串库 | MCP `recall` 与 CLI `recall` 默认限定当前项目；跨项目需显式 `all_projects=true` / `--all-projects` | 同父目录双仓库同名文件检索不串项目，显式跨库可查全 |
| 精准文件规则被目录规则挤掉 | 精确文件优先于目录/通配符排序 | 3 条目录规则 + 1 条精确文件规则时，精确规则稳定命中 |
| 同版交接 MCP 与 CLI 新鲜度矛盾 | 同版元数据统一读取、Git `-z` 解析中文与重命名、超过 25 个脏文件标示部分覆盖 | 未改动的 `a.py` + `z.py` 两端一致绿灯；中文文件与第 26 个脏文件不再假绿灯 |
| Antigravity 重复注册或延迟提醒丢失 | 同名托管 stdio 自动收敛、异配置显式报冲突并 Fail-Open；待发队列按每批 3 条分批送达并仅确认已送达批次 | `3+1` 队列跨两轮完整送达；重复项可预览收敛、冲突项不静默选边 |
| 禁用 Codex 或多端异库难以察觉 | Codex `enabled=false` 时 Hook 直接跳过不回退本地库；`doctor --plain` 同时比对 CLI 与 HTTP `store_id` | 禁用后返回空对象；异库或 HTTP 不可达显式告警 |
| 面板/CLI 普通编辑悄悄改坏交接 | `memory_update` / `cli update` 拒绝修改 `handoff`/`checkpoint`/`baseline` | 尝试普通编辑返回失败且 `HANDOFF.md` 不变 |
| 首次建卡和日常查看信息过长 | 新增 `init --goal/--next/--question`、`resume --path/--full`、`--version` 与跨端模拟 `demo` | 终端 `demo`、20 秒 `docs/demo.gif` 与首屏故事一致 |

### v1.3.0 发布前验收清单

1. 在独立环境构建 wheel 和源码包，安装后离开源码目录运行 `workspace-memory --version` 与 `workspace-memory demo`，核对 MCP 握手、工具列表和版本。
2. 跑通全部离线 CI 自测，包含新增的 `scripts/selftest_experience.py`（隔离临时 `HOME`、Git 仓库与 SQLite 库，`DSH_RAG_EMBED=off`）。
3. 在可信测试仓库核对双客户端（Codex / Claude Code / Antigravity）指向同一数据源，验证：一端发布交接并绑定路径决策 → 另一端说出下一步与未决问题 → 编辑匹配文件命中约束 → 重复编辑返回 0 字节新增上下文。
4. 用 `doctor --plain` 与 `status --stats --plain` 核对路由、`store_id` 与计数；确认文档与 PyPI 展示链接全部使用绝对 GitHub 路径。

## 1.3 的其他变化

- 同一条决策可以显式替换路径。精确匹配优先，单星号限一级路径，递归匹配使用 `**`。
- 编辑事件没有可用路径时提前返回。向量加速库按需加载。本机 HTTP 连接建立阶段最多等待 250 毫秒（每个地址），已连接的服务保留独立的响应时限。
- 面板切换项目时清除旧内容，忽略先前请求迟到的结果。结构化交接通过带版本检查的接口发布。
- `status --stats` 提供近 7 个 UTC 日的 MCP 交接同步、合并和冲突计数。Hook 累计数据区分排队、生成提醒和重复抑制。
- 安装版默认关闭 `last_pack.txt` 全文副本。直接运行源码时保留原有默认值。

## v1.4.0 · 国际化默认口径、主流客户端生态与协议完善

- 默认英文输出（`WORKSPACE_MEMORY_LANG=zh` 可切中文）、默认 `core` 13 工具档与 MCP `2025-06-18` `annotations`。
- 扩展一键接入至 Claude Code、Codex、Antigravity、Cursor、VS Code、Gemini CLI 与 OpenCode，补充 `docs/clients.md` / `docs/en/clients.md` 一键安装徽章与多客户端配置模板。
- 新增标准 MCP Prompts（`resume`、`handoff`、`remember-rule`）、Resources（`workspace-memory://projects/{project}/handoff|pack|decisions`）以及 `agentskills.io` 规范的 `skills/workspace-memory-handoff/SKILL.md`。
- 完善 Streamable HTTP `2025-06-18` 响应头 / 可选会话 / SSE 协商、官方 MCP Registry 清单 `server.json`、`release.yml` 动态提取 `CHANGELOG.md` 发布说明、GitHub Issue/PR 模板与 Dependabot。

## v1.4.1 & v1.5.0 · 引擎级可靠性、轻量运行时与拓展功能

- **Schema v8 引擎级约束**：部分唯一索引 `uniq_mem_active_singleton`（同项目 `handoff`/`checkpoint` 单活跃约束）、触发器 `trg_memories_inactive_del_vec` / `trg_memories_del_cleanup`、`PRAGMA temp_store=MEMORY` 与 `PRAGMA foreign_keys=ON`，彻底避免 Windows FTS5 大批量删除触发 `SQLITE_CANTOPEN`。
- **轻量运行时栈**：引入 `filelock`、`httpx`、`loguru`（拆分 `mcp.log` 与 `WARNING+` `errors.log` 轮转）、`Starlette + uvicorn` ASGI Streamable HTTP，保留 `LocalThreadingHTTPServer` 兼容回退。
- **v1.5.0 新能力**：后台异步向量化队列（`WORKSPACE_MEMORY_ASYNC_EMBED=1`）、到期复审提醒（`expires_at` / `review_by`，接入 `handoff_pack` 与 `doctor`）、检索反馈闭环（`helpful` / `stale` 重排与 `cleanup --stale-feedback`）、低频记忆清单（`neverUsedOld.items`），以及可移植脱敏导出/导入包（`src/bundle.py`，`cli.py export/import`）。
- **验证体系**：补齐 `ruff`、`pytest`、`hypothesis` 状态机模糊测试、4 进程并发压测、8 线程并发 `uvicorn` 压测、故障注入与真实库只读快照演练（`scripts/rehearse_prod_db.py`）。

## v1.5.1 · 架构瘦身、无状态 HTTP 与可信交接加固

- **架构瘦身**：移除 DSH 插件（`plugin/`）、`src/adapters/`、`src/engine/`、可选向量检索（`embed.py` / `store_embed.py` / `httpx` / `numpy` / `zstandard`）、`bundle.py`、`ledger.py`、`pages.py`、`changelog.py`、`archive.py`、`insight.py`、`handbook_search.py` 以及重复的 stdlib HTTP 回退实现；运行时精简为 4 个轻量依赖（`filelock`、`loguru`、`starlette`、`uvicorn`），`full` 档收拢为 15 个工具。
- **核心可靠性加固**：Streamable HTTP 默认无状态（服务重启不再引发长连接 `404 Session not found`，可按需设 `WORKSPACE_MEMORY_HTTP_STRICT_SESSION=1` 恢复严格会话）；补齐 pitfall `resolve`/`reopen` 生命周期与 `disk_drifted` 人工编辑保护；`demo` 升级为 7 步，覆盖并发三路自动合并与人工编辑防覆盖。

## 下一步验证

1. 在相同代码和任务下对比 `lite`、`core` 和 `full` 的工具选择成功率、提示长度及缺失能力。已有接入保持原档位。
2. 在多文件补丁和大型单仓库中测试提醒覆盖范围与延迟，分别计量进程启动、Git 检查与本地检索。
3. 补充真实客户端版本与配置组合的验收记录（可使用 `.github/ISSUE_TEMPLATE/client_report.yml` 模板），分别标记事件模拟、客户端实际触发和模型正确执行。

## 设计依据

- [Engram](https://github.com/Gentleman-Programming/engram) 的分客户端接入，以及[多仓库归属反馈](https://github.com/Gentleman-Programming/engram/issues/262)。
- [Handoff-CLI](https://github.com/kdev1966/Handoff-CLI) 的初始化与交接流程，以及 [Beads](https://github.com/steveyegge/beads) 的任务接手方式。
- [Claude-Mem 重复注入反馈](https://github.com/thedotmack/claude-mem/issues/1079)与 [Claude Code 过期记忆反馈](https://github.com/anthropics/claude-code/issues/85075)。这些案例用于设计测试，不能代表问题发生率。
- 客户端协议参照 [Codex Hooks](https://developers.openai.com/codex/hooks/)、[Codex MCP](https://developers.openai.com/codex/mcp/)、[Claude Code Hooks](https://code.claude.com/docs/en/hooks)、[Claude Code MCP](https://code.claude.com/docs/en/mcp) 与 [Antigravity Hooks](https://antigravity.google/docs/hooks/) / [MCP](https://antigravity.google/docs/mcp/) 规范。
