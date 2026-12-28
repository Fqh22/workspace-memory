# Workspace Memory 路线图

> 核心原则与职责分工见 [product-charter.md](product-charter.md)，完整变更明细见 [CHANGELOG.md](../CHANGELOG.md)。

## 已完成里程碑

| 版本 | 阶段重点 |
|---|---|
| `v1.3.0` | 默认按项目隔离 `recall`、`--lite` 5 工具档、统一 Git 新鲜度检查、跨端模拟 `demo` |
| `v1.4.0` | 英文默认输出（`WORKSPACE_MEMORY_LANG=zh` 切中文）、7 客户端一键接入、标准 MCP Prompts/Resources 与 Agent Skill |
| `v1.4.1`–`v1.5.0` | SQLite Schema v8 引擎级约束、到期复审（`expires_at`）、检索反馈（`helpful`/`stale`）、并发与模糊测试矩阵 |
| `v1.5.1` | 架构大瘦身（收敛至 4 个轻量依赖 + 纯本地 FTS5）、默认无状态 Streamable HTTP、pitfall `resolve`/`reopen` 闭环、`disk_drifted` 人工编辑防覆盖 |
| `v1.5.2` | 按需检索项目历史、交接预算与护栏省略提示、项目范围校验和[旧库索引维护](ops.md#旧库索引维护) |

## 当前迭代（`1.5.x` 检索质量维护）

目标：**该找到时更容易找到，没有相关时安静返回空**，同时维持 4 依赖、零常驻后台模型、1000 Token 默认预算不变。

### 第一阶段：纯检索与透明度优化（不改记忆格式）

- 统一 `recall`（适度宽松）与 `handoff_pack(query)`（严格筛选）的相关性基础，压低无答案泛词误报（目标 `<= 10%`）。
- 补齐英文驼峰拆词（不做全量中文单字索引），修正 `path_score` 中 `single *` 与 `recursive **` 的优先级。
- `handoff_pack` / `SessionStart` 增加强约束预算截断的按需提示；在 CI 中运行 [80 项脱敏回归及 12 项补充用例](../tests/test_retrieval_regression.py)。已查看的留出题归入回归集。
- 精简 `HANDOFF.md` 与文档职责边界。

### 第二阶段（条件触发）：写入侧检索线索对照实验

- 首轮固定题回放确认低词面重叠仍有漏召。标题生成的线索仅在隔离库对照，未引入写入字段。
- 在隔离库中做 A（现网）/ B（纯算法改良）/ C（改良 + 盲写可选 `aliases`）三组对照，要求不引起无答案误报回弹，确认稳定收益后再决定是否合入。

## 评测记录

2026 年 11 月的向量检索实验（见 `2d0e0dc` 的 `HANDOFF.md`）中，原词 Top-3 为 100%，改说法 Top-1 为 33%，无关问题也会强制返回首条。该组数据仅供历史参照。当前 FTS5 的评测分别记录原词、改写、无答案、路径与交接效果。

新会话接手需分开比较无记忆、默认开场、按需补读三组。记录实际首步、重复解释次数和授权判断。单次检索命中不能证明模型会自主检索或正确采用证据。

## 后续观察项

1. 在真实跨端日常使用中统计首步命中率与重复解释次数，而非只看单次检索打分。
2. 持续收集各客户端（Claude Code / Codex / Antigravity / Cursor / VS Code / Gemini CLI / OpenCode）真实配置与 Hook 触发记录（可用 `.github/ISSUE_TEMPLATE/client_report.yml`）。

## 设计参考

- [Engram](https://github.com/Gentleman-Programming/engram)（分客户端接入与[多仓库归属讨论](https://github.com/Gentleman-Programming/engram/issues/262)）、[Handoff-CLI](https://github.com/kdev1966/Handoff-CLI)、[Beads](https://github.com/steveyegge/beads)
- 真实问题案例：[Claude-Mem 重复注入](https://github.com/thedotmack/claude-mem/issues/1079)、[Claude Code 过期记忆](https://github.com/anthropics/claude-code/issues/85075)
- 客户端规范：[Codex Hooks](https://developers.openai.com/codex/hooks/) / [MCP](https://developers.openai.com/codex/mcp/)、[Claude Code Hooks](https://code.claude.com/docs/en/hooks) / [MCP](https://code.claude.com/docs/en/mcp)、[Antigravity Hooks](https://antigravity.google/docs/hooks/) / [MCP](https://antigravity.google/docs/mcp/)
