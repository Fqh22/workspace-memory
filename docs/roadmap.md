# Workspace Memory 产品路线图

核心场景是换一个编程客户端后继续同一份工作。接手者需要知道上次完成了什么、哪些约束仍然有效、现场变了哪里，以及下一步需要确认什么。

- **边界**：静态项目规范留在 `AGENTS.md` / `CLAUDE.md`，个人偏好交给客户端原生记忆，历史会话检索交给客户端原生入口；本工具只负责**跨客户端活跃交接态（`HANDOFF.md`）**与**绑定文件路径的确定性决策**。
- **不做的事**：不引入后台模型自动改写记忆、不增加强制第三方依赖、不接管用户 Git 分支或隐藏 worktree、不做云端同步。
- **版本策略**：以 **v1.2** 为统一主线，后续小幅改进与修复按 **`1.2.1`、`1.2.2`…** 滚动递进；仅在发生重大架构变更或引入大类新能力时才提升次版本号。

## v1.2 · 首次交接、可诊断接入与跨客户端一致

| 用户问题 | 本版入口 | 验收方式 |
|---|---|---|
| 没有项目也想试用 | `demo` | 隔离演示收到交接、命中支付决策、重复编辑不再注入 |
| 不清楚会写什么 | `setup both --dry-run`、`setup antigravity --dry-run`、`init --dry-run` | 预览不创建配置、数据库或交接卡 |
| 新项目没有交接 | `init`、`resume` | 只用本地证据建首卡，保留已有看板、检查点和草稿 |
| 客户端接不上或库不一致 | `doctor --plain` | 分开显示本地配置、可执行文件、MCP 路由（含 HTTP/stdio 混用告警）与最近观测事件 |
| 同一决策反复出现 | `status --stats --plain` | 同一会话同一决策版本只返回一次，新会话和更新后能再次命中 |
| 工具太多吃上下文 | `DSH_RAG_TOOL_PROFILE=lite` | 五个工具可见，隐藏工具也不能直接调用 |
| 想撤销集成 | `uninstall --dry-run`、`uninstall` | 仅撤销安装记录中属于本工具的配置，保留数据库、交接卡及其他工具设置 |

### v1.2 发布前验收

1. 在独立环境构建 wheel 和源码包，安装 wheel 后离开源码目录运行 `workspace-memory demo`，核对 MCP 握手、工具列表和版本。
2. 在空 Git 仓库、已有手工卡仓库和嵌套仓库分别试用。重复安装不应生成第二组 Hook。已有配置冲突时应保留原件。
3. 在可信测试仓库核对双客户端（Claude Code / Codex / Antigravity）指向同一数据源（同库 stdio 或同一本机回环 HTTP）。一端写入绑定路径的决策并通过 `checkpoint_put` 发布带明确下一步的交接，另一端接手并编辑匹配文件，再交换角色。
4. 用 `doctor --plain`、`status --stats --plain` 与客户端事件记录交叉核对。模拟事件只能证明处理器输出符合约定；客户端是否显示、模型是否采纳（含 Antigravity `PreInvocation` 注入），需要独立验收。
5. 修改工作树后检查 `resume` 的变化提示。撤销集成后核对无关配置和记忆仍在。确认新版本已上架后再用空缓存验收 `uvx workspace-memory demo`。

### 推广前要记录的指标

首次运行分别计时下载、初始化和热启动。用同一个仓库固定五次重复编辑，记录返回内容次数与字节数。跨客户端验收记录交接目标、未决问题和路径决策三项是否一致。计数保存在本机，不能据此推断节省的 token 或避免的缺陷。

## v1.2.x 滚动改进清单（按需以 1.2.1+ 递进）

以下均属于 v1.2 主线的增量完善，按单点小步交付，不再拆分为大版本里程碑：

1. **数据源与接入收口**
   - 统一 Codex / Antigravity / Claude 与普通 CLI 对本机回环 HTTP 服务的复用策略，避免同一台机器默认落成 HTTP 与 stdio 两套库。
   - 随包提供一份精简的跨客户端交接 `SKILL.md`（≤30 行），引导模型在切换客户端或 `/compact` 前写入 `checkpoint_put` 与路径 `remember`。
   - 清理打包细节（如 `pyproject.toml` 的 SPDX `license` 字段写法）。
2. **决策过期复核与显式替代**
   - `remember` 在 Git 仓库内自动记录来源提交（`source_commit`）与适用路径；命中时若路径已消失或自来源提交后有新改动，附带低噪音复核提示，保留人工确认入口。
   - 支持写入新决策时显式替代旧决策（`supersedes_id`），避免同类约束新旧并存互相冲突。
3. **零模型开销的收尾草稿与并发矩阵**
   - 在客户端支持的收尾事件（如 `Stop`）中做纯本地 diff 检查，只为未覆盖的工作生成待确认本地草稿，未经确认不改正式交接，重复收尾不产生重复草稿。
   - 固定回归矩阵覆盖同名仓库、独立 worktree、历史分叉及跨客户端并发发布，验证不跨项目注入、不丢另一方验收、不给无法核对的现场假绿灯。
4. **工具档位收敛与可核对统计**
   - 对比 `lite` 与 `core`/`full` 的真实调用成功率与输入开销后，向“通用默认精简档 + DSH 完整兼容档”收敛，压低常驻 MCP schema 占用。
   - 扩展本地统计区分读取、发布、自动合并、冲突拒绝与过期复核命中，面板与 CLI 共用同一数据源；提供过期决策清理与保留期入口，默认不落原始路径、提示词、补丁或会话 ID。

## 设计依据

- [Engram](https://github.com/Gentleman-Programming/engram) 的分客户端接入，以及[多仓库归属反馈](https://github.com/Gentleman-Programming/engram/issues/262)。
- [Handoff-CLI](https://github.com/kdev1966/Handoff-CLI) 的初始化与交接流程，以及 [Beads](https://github.com/steveyegge/beads) 的任务接手方式。
- [Claude-Mem 重复注入反馈](https://github.com/thedotmack/claude-mem/issues/1079)与 [Claude Code 过期记忆反馈](https://github.com/anthropics/claude-code/issues/85075)。这些案例用于设计测试，不能代表问题发生率。
- 客户端协议参照 [Codex Hooks](https://developers.openai.com/codex/hooks/)、[Codex MCP](https://developers.openai.com/codex/mcp/)、[Claude Code Hooks](https://code.claude.com/docs/en/hooks)、[Claude Code MCP](https://code.claude.com/docs/en/mcp) 与 Antigravity 原生 Hooks/MCP 规范。
