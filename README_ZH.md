# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Language**: [English](README.md) | **中文**

**切换编程客户端，不用从头再讲一遍项目背景。** Workspace Memory 把跨客户端活跃交接保存在项目根目录的 `HANDOFF.md`，并在 Claude Code、Codex、Antigravity 修改关键文件时自动带回关联决策——纯 Python 3.10+ 标准库 + 本地 SQLite，零强制第三方依赖。

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

---

## 30 秒零风险体验

在任意目录用 [uv](https://docs.astral.sh/uv/) 运行 `demo`。它会在临时目录模拟完整交接、改文件触发路径决策与重复编辑静音，退出后自动清理，不改动你的任何文件：

```sh
uvx workspace-memory demo
```

*（如果之前缓存过旧版本，先跑一次 `uvx --refresh workspace-memory demo` 刷新 uv 缓存。）*

---

## 1 分钟接入项目

在可信项目根目录执行。所有配置写入都支持 `--dry-run` 预览，且随时可以 `uninstall` 干净撤销（保留 `HANDOFF.md` 与记忆库）：

```sh
# 1. 配置项目 MCP 与原生 Hook（可选 claude / codex / antigravity / both[claude+codex]）
uvx workspace-memory setup both --dry-run
uvx workspace-memory setup both
# Antigravity 单独执行：uvx workspace-memory setup antigravity

# 2. 基于本地文档与近期提交生成首份 HANDOFF.md（已有交接卡原样保留）
uvx workspace-memory init --dry-run
uvx workspace-memory init

# 3. 核对客户端路由、Hook 状态与跨端数据源一致性
uvx workspace-memory doctor --plain
```

重启客户端并按提示确认项目/Hook 信任即可生效。需要撤销集成时：

```sh
uvx workspace-memory uninstall --dry-run
uvx workspace-memory uninstall
```

想让 Agent 更自觉地按规范读写交接，可直接把 [docs/SKILL.md](docs/SKILL.md) 放进客户端的 Skill 目录。

---

## 为什么做 Workspace Memory？

- **零强制依赖，无后台大模型黑盒**：核心交接、MCP 传输（stdio + 无状态 Streamable HTTP）与 SQLite FTS5 中文 bigram 检索全部基于 Python 3.10+ 标准库；不跑后台摘要模型、不偷改原文、不接管用户 Git 分支或隐藏 worktree。
- **按代码路径确定性提醒 + Git 过期自检**：用 `remember(..., paths=["src/pay*.py"])` 绑定易错决策，编辑匹配文件时零向量精准召回；同会话自动去重不刷屏，且通过 `git diff` 检测已提交/未提交改动，代码变化时自动附带 `[verify: path changed since <sha>]` 复核提示。
- **三态新鲜度红绿灯 + 并发三路自动合并**：每次发布 `HANDOFF.md` 自动锚定工作区指纹（🟢 最新 / 🔴 已过期 / ⚪ 无法比对，分叉绝不给假绿灯）；双 Agent 并发更新互不重叠字段（如 `done` 与 `validation`）时，服务端自动三路合并，减少无谓的冲突重试。
- **单机多客户端同库防脑裂**：支持 Antigravity、Codex 等客户端共用本机回环 HTTP MCP（`http://127.0.0.1:8765/mcp`），`doctor --plain` 会比对传输路由与 `store_id`，提前拦截跨端错库。

---

## 与常见方案的分工边界

| 维度 | `AGENTS.md` / `CLAUDE.md` | 客户端原生记忆 | 后台模型型记忆 | **Workspace Memory** |
|---|---|---|---|---|
| 适合放什么 | 静态项目规范与风格 | 个人聊天偏好 | 模糊语义检索 | **跨端活跃交接态 + 路径绑定决策** |
| 运行依赖 | 文本编辑器 | 绑定单一客户端 | 外部模型 + 向量库 | **Python 3.10+ 标准库 + 本地 SQLite** |
| Token 开销 | 每轮全量加载 | 客户端管理 | 检索膨胀不可控 | **预算裁剪交接包，路径最多 3 条且会话去重** |
| 防过期机制 | 纯手工维护 | 较弱 | 旧记忆易“自信误导” | **Git 红绿灯 + `[verify]` 提示 + `supersedes_id`** |
| 多 Agent 并发 | 手工合并 | 单端孤岛 | 视实现而定 | **在途打卡、版本锁、字段级三路自动合并** |

---

## 边界与已知限制（坦诚说明）

我们更愿意把边界提前写清楚，而不是藏在细节里：

- **定位单人本地协作**：HTTP 默认仅监听 `127.0.0.1` 回环，拒绝非回环 Host 与跨站写入（可选 `DSH_RAG_TOKEN`）；**不做云同步**，也不面向多人公网部署。
- **不做后台 LLM 自动总结**：`init` 与 `Stop` 候选草稿只提取确定的本地事实（文档标题、提交记录、变更状态），不替你杜撰已完成工作。
- **Antigravity（`agy 1.5.25`）特有边界**：
  - `agy` 当前只从全局 `~/.gemini/config/mcp_config.json` 与已启用插件加载 MCP（不读项目 `.agents/mcp_config.json`），请通过 `agy mcp add` 全局注册或复用本机 HTTP 服务。
  - Antigravity 原生 `PreToolUse` 不保证把允许操作的 `reason` 注入模型上下文，因此采用无正文 ID 队列并在下一次 `PreInvocation` 重新核验后以 `injectSteps` 注入——这是**编辑后下一轮可见的提示，不是编辑前强制拦截**。
- **`Stop` 自动草稿**：当前仅在本地 stdio 模式下生成（HTTP 模式跳过），且绝不覆盖已有人工/归档草稿或已发布的 `HANDOFF.md`。
- **默认 Fail-Open**：Hook 异常或本机 HTTP 短暂断线时永不阻塞文件编辑，也不会静默回退去读另一套本地库。

---

## 多客户端共用本机 HTTP 服务 & 核心流程

单机多客户端共用一份数据库时，可启动常驻本地 HTTP 服务：

```sh
workspace-memory-server --http 127.0.0.1:8765
# 客户端连接：http://127.0.0.1:8765/mcp
# 健康检查（含稳定 store_id）：GET http://127.0.0.1:8765/healthz
```

核心 MCP 循环（支持 `DSH_RAG_TOOL_PROFILE=lite` 5 工具 / HTTP 默认 `core` 13 工具 / stdio `full` 19 工具）：
1. **开场接手**：`handoff_pack(project, worktree)` 读取分层交接包、新鲜度红绿灯、在途打卡与 `expected_revision`。
2. **沉淀路径决策**：`remember(project, kind="decision", title, content, paths=["src/pay*.py"], supersedes_id?)`。
3. **收尾发布**：`checkpoint_put(project, goal, done, next, validation, expected_revision, worktree, actor)`。

---

## 文档导航

| 内容 | 入口 |
| --- | --- |
| 安装、Antigravity/Codex/Claude/DSH 接入、Hook 与隐私 | [安装与接入](docs/install.md) |
| 跨客户端轻交接 Skill 模板 | [SKILL.md](docs/SKILL.md) |
| 产品路线图、版本策略与验收标准 | [路线图](docs/roadmap.md) |
| MCP 工具清单、三路合并与离线发布 | [工具与页面层](docs/tools.md) |
| 模块分层与 SQLite 数据模型 | [设计与数据结构](docs/design.md) |
| 备份、清理、体检与升级回滚 | [日常运维](docs/ops.md) |
| 上下文包裁剪与前缀缓存设计 | [上下文包格式](docs/pack-format.md) |
| 本地自测、CI 清单与贡献约定 | [开发指南](docs/dev.md) |

许可证为 [MIT](LICENSE)。
