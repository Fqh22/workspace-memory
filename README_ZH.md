# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)

[English](https://github.com/Fqh22/workspace-memory/blob/main/README.md) · **中文**

**换个 Agent，接着上次的决定往下做。**

支持 Codex、Antigravity、Claude Code、Cursor、VS Code、Gemini CLI、OpenCode 及任意 stdio / Streamable HTTP MCP 客户端。在一个会话留下已验证交接，在另一个客户端直接接手下一步，在改到对应路径时弹出文件级防坑规则（路径绑定是代码场景的增强，核心交接本身不限于代码）。

装好 [uv](https://docs.astral.sh/uv/) 后，在任意目录试跑一次多 Agent 交接演示——串联交接、路径提醒、重复抑制、新鲜度告警、三路自动合并与人工编辑防覆盖（运行真实 MCP 服务与 Hook，无需 API 密钥，不改当前仓库）：

```sh
uvx workspace-memory demo
```

给 MCP 客户端配置的启动命令是 `uvx workspace-memory`（手动直接执行时会等待标准输入里的 JSON-RPC 请求）。

![演示 Codex 交接给 Antigravity，重复编辑保持安静，代码变化后提醒复核](https://raw.githubusercontent.com/Fqh22/workspace-memory/main/docs/demo.gif)

<sub>上方 GIF 展示核心交接闭环（第 1–5 步）；展开下方可查看完整 7 步 <code>uvx workspace-memory demo</code> 输出（含并发三路合并与人工编辑防覆盖）。</sub>

<details>
<summary>查看真实 <code>uvx workspace-memory demo</code> 输出（7 步）</summary>

```text
shop  /  simulated clients · real MCP + hooks
1  Codex saved a handoff and a rule for src/pay*.py.
2  Antigravity picked up the next step: Test checkout retries after a timeout.
   Open question: Who confirms the retry timeout threshold?
3  Edit src/pay.py → next model turn: Reuse the idempotency key on every retry.
4  Repeat edit: duplicate suppressed. 0 extra context bytes.
5  New session: review src/pay.py. It changed after the handoff.
6  Concurrent update: Claude sent validation on the old revision → 3-way auto-merge kept both agents' updates.
7  Manual edit to HANDOFF.md: stale partial agent write blocked; human edit preserved.

Try your own project: uvx workspace-memory setup --dry-run
```

</details>

<details>
<summary>查看真实 <code>uvx workspace-memory resume --path src/pay.py</code> 输出</summary>

```text
shop
交接新鲜度：🟢 最新（master@2d18e0f）

### 当前目标
避免重复扣款

### 下一步
- 补支付超时重试测试

### 近期提交（仅供参考）
- Git 2d18e0f  Initial shop

### 现场文件
- `README.md` —— Shop

### 未决问题
- 超时阈值由谁确认？

src/pay.py · 1 matching decision(s) · local preview
- 支付重试: 同一笔支付重试必须复用幂等键。
  src/pay*.py
```

</details>

## 已验证的关键场景

除快速演示外，`tests/` 自动化测试直接覆盖了以下核心故障场景：

- **人机同改 `HANDOFF.md` 不丢稿**：人工编辑看板后，Agent 哪怕带最新 `expected_revision` 做局部写入也会触发 `disk_drifted` 保护（拒绝覆盖，需显式重新对齐）；两个 Agent 并发改互不重叠的字段则自动三路合并（[`tests/test_stage1_state_trust.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_stage1_state_trust.py)）。
- **踩坑闭环与到期复审**：已验证修复的 pitfall 可带证据标记 `resolve`（退出默认召回与路径规则），复发可 `reopen`；有时效性的决策支持 `expires_at` / `review_by` 到期提醒（[`tests/test_stage1_state_trust.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_stage1_state_trust.py)、[`tests/test_features_v15.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_features_v15.py)）。
- **多进程并发、模糊测试与 HTTP 重启不断链**：4 进程并发写 SQLite、8 线程并发 `uvicorn`、Hypothesis 状态机模糊测试，以及默认无状态 Streamable HTTP 重启后不让长连接客户端卡死在 `404 Session not found`（[`tests/test_multiprocess_stress.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_multiprocess_stress.py)、[`tests/test_stateful_hypothesis.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_stateful_hypothesis.py)、[`tests/test_audit_fixes.py`](https://github.com/Fqh22/workspace-memory/blob/main/tests/test_audit_fixes.py)）。

## 三种做法怎么选

|  | 纯 Markdown | 后台模型型记忆 | Workspace Memory 默认配置 |
|---|---|---|---|
| 运行依赖 | 文本编辑器 | 模型运行环境或 API，部分方案另需向量索引 | Python 3.10+ 自带 SQLite + 4 个轻量运行依赖（无需外部服务或独立向量库） |
| Token 成本 | 读入多少内容就占多少上下文 | 摘要生成和检索结果均可能消耗 Token | 无后台模型调用。交接包有预算，单次编辑或每轮最多返回 3 条规则，同会话去重 |
| 隐私 | 取决于仓库共享范围 | 取决于模型和索引部署位置 | 本地 SQLite 与 `HANDOFF.md`，客户端可能将返回内容转交模型服务商 |
| 多 Agent 并发 | 手工或 Git 合并 | 取决于存储实现 | 交接版本校验，可兼容的字段改动自动三路合并。可声明在做的工作，不锁源码 |

## 接入客户端

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

在可信的仓库根目录选择一条命令。先加 `--dry-run` 可以查看将要修改的内容。

| 客户端 | 命令 | 什么时候看到提醒 |
|---|---|---|
| Antigravity | `uvx workspace-memory setup antigravity` | `SessionStart` 带入交接，编辑命中后排队，在**下一次模型调用**（`PreInvocation`）提醒；作用域与重复注册说明见[接入指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/install.md#antigravity) |
| Codex | `uvx workspace-memory setup codex` | 开场带入交接，`apply_patch` 前提醒（`PreToolUse` 上下文支持随版本有差异） |
| Claude Code | `uvx workspace-memory setup claude` | 开场带入交接，`Edit`、`Write`、`MultiEdit` 前提醒 |
| Cursor / VS Code | `uvx workspace-memory setup cursor` / `setup vscode` | MCP 工具（`.cursor/mcp.json` 或 `.vscode/mcp.json`）与按需触发的 Prompts / Resources，可配合 [Agent Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| Gemini CLI / OpenCode | `uvx workspace-memory setup gemini` / `setup opencode` | MCP 工具（`.gemini/settings.json` 或 `opencode.json`）与按需触发的 Prompts / Resources |
| 其他 MCP 客户端 | `uvx workspace-memory` 通过 stdio 启动 | Claude Desktop、Windsurf、Cline/Roo Code、Zed 等，详见[客户端兼容指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/clients.md) |

无原生 Hook 的客户端（Cursor、VS Code、Gemini CLI、OpenCode 等）不会在编辑文件时自动注入，但服务端会内置暴露标准 MCP **Prompts**（`resume`、`handoff`、`remember-rule`）与 **Resources**（`workspace-memory://projects/{project}/handoff`、`.../pack`、`.../decisions`），可按需触发；建议配合标准 Agent Skill（`npx skills add Fqh22/workspace-memory`）。各客户端验证状态见[客户端兼容指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/clients.md)。

**日常三步闭环**
1. **开场**：有 Hook 客户端在 `SessionStart` 自动注入交接包；无 Hook 客户端调用 Prompt `resume`（或挂载 `workspace-memory://projects/{project}/pack`）。
2. **改动**：编辑命中路径规则时自动弹出最多 3 条去重提醒（也可手动调 `recall(path=...)` 或用 `remember` 沉淀新防坑）。
3. **交接 / 收尾**：用 `checkpoint_put`（或 Prompt `handoff`）带 `expected_revision` 发布已验证进度，保留他人成果。

同时使用 Codex 与 Claude Code 可执行 `setup both`。stdio 与 HTTP 默认均启用简洁的 `core` 13 工具档（并带 MCP `annotations`）。需要更少工具可用 `uvx workspace-memory --lite`（5 工具），需要全部 15 工具可设 `WORKSPACE_MEMORY_TOOL_PROFILE=full`。

### 在自己的仓库建第一张卡

`init` 从根目录文档标题、构建清单和最近 5 条 Git 提交标题整理出初始交接。先预览再落盘，已有 `HANDOFF.md` 会原样保留。

```sh
uvx workspace-memory init --dry-run
uvx workspace-memory init
uvx workspace-memory resume
uvx workspace-memory doctor --plain
```

重启客户端，按提示审阅项目信任与 Hook 权限，再开一个会话。`doctor --plain` 会区分已安装和实际收到过事件的 Hook。`status --stats --plain` 可以查看近 7 个 UTC 日的 MCP 交接结果与 Hook 累计次数。

### 在练习仓库验证文件提醒

以下示例适用于名为 `shop`、还没有交接卡的练习仓库。用于真实项目时，请换成自己的项目名、路径和决策。

```sh
uvx workspace-memory init --goal "避免重复扣款" --next "补支付超时重试测试" --question "超时阈值由谁确认？"
uvx workspace-memory remember --project shop --kind decision --title "支付重试" --content "同一笔支付重试必须复用幂等键。" --path "src/pay*.py"
uvx workspace-memory resume --path src/pay.py
```

预览会显示“支付重试”且不消耗去重状态。在已接入原生 Hook 的客户端（Claude Code、Codex 或 Antigravity）中，打开新会话询问下一步，再连续两次编辑 `src/pay.py`：同一条规则只提醒一次（Antigravity 在下一轮模型调用返回），重复编辑保持安静；无 Hook 客户端可通过 `resume` Prompt 或 `recall(path="src/pay.py")` 触发。仓库后续有新改动时，接手会自动提示复核。

收尾时可以直接把这段话交给 Agent。

> 读取当前工作树的 `handoff_pack`，核对项目名。用刚读到的 `expected_revision` 调用 `checkpoint_put`，保留已有成果，追加实际验证结果，留下一条具体的下一步。告诉我 `HANDOFF.md` 是否已同步，遇到冲突请说明原因。

遇到历史问题可用 `handoff_pack(project=..., worktree=..., query=...)` 或 `pack --query "..."`。仅显式提问时补读看板及项目决策、踩坑（含路径绑定），默认需核实工作目录才检索记忆。最多补两条、约占预算的四分之一且不超过 240 个估算 token。未命中时可用 `recall` 检查原始证据。

## 常见问题与隐私

- **清缓存后离线 Hook 报错**。执行 `uvx --refresh workspace-memory --help`，重启客户端，再运行 `uvx workspace-memory doctor --plain`。
- **多端共用本机服务**。在项目根目录运行 `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`，让客户端连接 `http://127.0.0.1:8765/mcp`。用 `doctor --plain` 核对各端的数据库标识。若客户端配置中禁用了该服务，或本机 HTTP 服务不可达，Hook 会跳过注入，编辑照常进行。
- **已有库升级到 1.5.2**。新写入内容支持驼峰子词检索。需要检索历史子词或遇到索引告警时，按[旧库索引维护](https://github.com/Fqh22/workspace-memory/blob/main/docs/ops.md#旧库索引维护)操作。
- **从 1.3（或 1.2）升级**。`1.4` 起默认输出改为英文（设 `WORKSPACE_MEMORY_LANG=zh` 恢复中文），stdio 默认启用 13 工具 `core` 档，托管 MCP 配置去掉 `--offline`（兼容旧配置）。检索纯走本地 SQLite FTS5 + 确定性路径/通配符匹配。若从 `1.2` 升级：`recall` 默认限定当前 stdio 项目（HTTP 需传 `project` 或 `all_projects=true`），单个 `*` 只匹配一级路径，跨目录请用 `**`（详见[路径示例](https://github.com/Fqh22/workspace-memory/blob/main/docs/tools.md)）。
- **仅在本地保留 `HANDOFF.md` / 切换中文输出**。执行 `uvx workspace-memory init --git-exclude` 可将 `HANDOFF.md` 幂等写入 `.git/info/exclude`，不污染 `.gitignore`。看板与新鲜度默认英文输出，设 `WORKSPACE_MEMORY_LANG=zh` 切换中文（兼容旧版 `<!-- dsh-rag: ... -->` 中文看板）。
- **本地会保存什么**。安装版默认把记忆、Hook 状态和安装记录保存在 `~/.workspace-memory/<hash>/`（按仓库父目录哈希隔离，linked Git worktree 自动共享主仓库数据目录）。交接卡和项目配置留在仓库里，分享前请审阅。检索纯走本地 SQLite FTS5 + 确定性路径/通配符匹配，零外部向量请求。客户端可能将返回的上下文发送给模型服务商。安装版仅在设置 `WORKSPACE_MEMORY_SAVE_LAST_PACK=1`（或旧名 `DSH_RAG_SAVE_LAST_PACK=1`）后保存 `last_pack.txt` 调试副本。
- **撤销项目接入**。先执行 `uvx workspace-memory uninstall --dry-run`，确认后运行 `uvx workspace-memory uninstall`。这会保留交接卡和历史记忆。一个数据目录可能包含多个项目，删除数据前请阅读[备份与清理指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/ops.md)。

## 文档导航

| 内容 | 入口 |
| --- | --- |
| 安装、全客户端接入、Hook、环境变量与隐私 | [安装与接入](https://github.com/Fqh22/workspace-memory/blob/main/docs/install.md) |
| 客户端兼容矩阵、一键安装与 Prompts/Resources | [客户端兼容指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/clients.md) |
| 跨客户端轻交接 Agent Skill | [skills/workspace-memory-handoff/SKILL.md](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| MCP 工具清单、三路合并与离线发布 | [工具与 CLI](https://github.com/Fqh22/workspace-memory/blob/main/docs/tools.md) |
| 架构分层与 SQLite 数据模型 | [设计与数据结构](https://github.com/Fqh22/workspace-memory/blob/main/docs/design.md) |
| 备份、清理、体检与升级回滚 | [日常运维](https://github.com/Fqh22/workspace-memory/blob/main/docs/ops.md) |
| 上下文包段序与预算裁剪 | [上下文包格式](https://github.com/Fqh22/workspace-memory/blob/main/docs/pack-format.md) |
| 路线图与版本策略 | [路线图](https://github.com/Fqh22/workspace-memory/blob/main/docs/roadmap.md) |
| 本地开发、离线自测与贡献约定 | [开发指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/dev.md) |
| 安全、贡献与变更记录 | [SECURITY.md](https://github.com/Fqh22/workspace-memory/blob/main/SECURITY.md) · [CONTRIBUTING.md](https://github.com/Fqh22/workspace-memory/blob/main/CONTRIBUTING.md) · [CHANGELOG.md](https://github.com/Fqh22/workspace-memory/blob/main/CHANGELOG.md) |

许可证为 [MIT](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)。
