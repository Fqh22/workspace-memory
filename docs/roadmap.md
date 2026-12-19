# Workspace Memory 产品路线图

核心场景是换一个编程客户端后继续同一份工作。接手者需要知道上次完成了什么、哪些约束仍然有效、现场变了哪里，以及下一步需要确认什么。

## v1.2 · 首次交接与可诊断接入

| 用户问题 | 本版入口 | 验收方式 |
|---|---|---|
| 没有项目也想试用 | `demo` | 隔离演示收到交接、命中支付决策、重复编辑不再注入 |
| 不清楚会写什么 | `setup both --dry-run`、`init --dry-run` | 预览不创建配置、数据库或交接卡 |
| 新项目没有交接 | `init`、`resume` | 只用本地证据建首卡，保留已有看板、检查点和草稿 |
| 客户端接不上 | `doctor --plain` | 分开显示本地配置、可执行文件、最近观测到的事件 |
| 同一决策反复出现 | `status --stats --plain` | 同一会话同一决策版本只返回一次，新会话和更新后能再次命中 |
| 工具太多 | `DSH_RAG_TOOL_PROFILE=lite` | 五个工具可见，隐藏工具也不能直接调用 |
| 想撤销集成 | `uninstall --dry-run`、`uninstall` | 仅撤销安装记录中属于本工具的配置，保留数据库、交接卡及其他工具设置 |

### 发布前验收

1. 在独立环境构建 wheel 和源码包，安装 wheel 后离开源码目录运行 `workspace-memory demo`，核对 MCP 握手、工具列表和版本。
2. 在空 Git 仓库、已有手工卡仓库和嵌套仓库分别试用。重复安装不应生成第二组 Hook。已有配置冲突时应保留原件。
3. 在可信测试仓库运行 `setup both`，再运行 `init`。在客户端中检查项目配置和 Hook 审批。让 Claude Code 写入一条绑定路径的决策，通过 `checkpoint_put` 发布带明确下一步的交接。关闭会话，让 Codex 接手并编辑匹配文件，再交换角色。
4. 用 `doctor --plain`、`status --stats --plain` 与客户端事件记录交叉核对。模拟事件只能证明处理器输出符合约定。客户端是否显示、模型是否采纳，需要独立验收。
5. 修改工作树后检查 `resume` 的变化提示。撤销集成后核对无关配置和记忆仍在。确认新版本已上架后再用空缓存验收 `uvx workspace-memory demo`。

### 推广前要记录的指标

首次运行分别计时下载、初始化和热启动。用同一个仓库固定五次重复编辑，记录返回内容次数与字节数。跨客户端验收记录交接目标、未决问题和路径决策三项是否一致。计数保存在本机，不能据此推断节省的 token 或避免的缺陷。

## v1.3 · 复核过期信息与收尾

- 为决策保存来源提交、适用路径和最后核验时间。路径消失、引用改变时提示复核，保留人工确认入口。
- 在客户端支持的收尾事件中检查变化，只为未覆盖的工作生成本地候选草稿。复用现有草稿审核和版本冲突处理。未经确认不改正式交接。
- 固定测试矩阵覆盖同名仓库、独立 worktree、历史分叉及跨客户端并发发布。验证不会跨项目注入、丢失另一方验收或把无法核对的现场标成最新。
- 验收要求包括同一现场重复收尾不产生重复草稿、拒绝草稿后不改发布版本、旧版本写入冲突可恢复。

## v1.4 · 让收益可核对

- 扩展本地事件统计，区分读取、发布、自动合并和冲突拒绝。先定义计数时机，再让面板和 CLI 使用同一数据源。禁止用保留数量有限的快照反推历史总量。
- 增加可选的路径命中解释、保留期限与清理入口。默认不保存原始路径、提示词、补丁或会话 ID 到诊断记录。
- 比较 lite 与 full 的实际调用成功率、重复请求次数和客户端输入开销，再决定是否调整默认档位。现有 DSH 用户继续保留完整模式。

## 设计依据

- [Engram](https://github.com/Gentleman-Programming/engram) 的分客户端接入，以及[多仓库归属反馈](https://github.com/Gentleman-Programming/engram/issues/262)。
- [Handoff-CLI](https://github.com/kdev1966/Handoff-CLI) 的初始化与交接流程，以及 [Beads](https://github.com/steveyegge/beads) 的任务接手方式。
- [Claude-Mem 重复注入反馈](https://github.com/thedotmack/claude-mem/issues/1079)与 [Claude Code 过期记忆反馈](https://github.com/anthropics/claude-code/issues/85075)。这些案例用于设计测试，不能代表问题发生率。
- 客户端协议参照 [Codex Hooks](https://developers.openai.com/codex/hooks/)、[Codex MCP](https://developers.openai.com/codex/mcp/)、[Claude Code Hooks](https://code.claude.com/docs/en/hooks) 和 [Claude Code MCP](https://code.claude.com/docs/en/mcp)。
