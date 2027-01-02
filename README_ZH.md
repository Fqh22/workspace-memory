# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Fqh22/workspace-memory/blob/main/LICENSE)
[![workspace-memory MCP server](https://glama.ai/mcp/servers/Fqh22/workspace-memory/badges/score.svg)](https://glama.ai/mcp/servers/Fqh22/workspace-memory)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-fqh22-workspace-memory-18bfc052/badge.svg)](https://www.tensorblock.co/mcp/servers/github-fqh22-workspace-memory-18bfc052)


[English](https://github.com/Fqh22/workspace-memory/blob/main/README.md) · **中文**

**换个 Agent，知道下一步做什么，也知道上次为什么这样改。**

今天在 Codex 处理支付超时，明天换到 Antigravity。还差哪个测试？改重试逻辑时，哪条规则不能忘？

Workspace Memory 把当前进度写在项目里的 `HANDOFF.md`，把决策依据保存在本地 SQLite。新会话能接上“补超时重试测试”。接入编辑 Hook 后，改到 `src/pay.py` 时会提醒你复用幂等键。如果代码在交接后变了，先看差异再继续。

[在自己的仓库试用](#在自己的仓库建第一张卡) · [接入客户端](#接入客户端) · [交接包怎样选内容](https://github.com/Fqh22/workspace-memory/blob/main/docs/pack-format.md)

## 先试一次交接

装好 Git 和 [uv](https://docs.astral.sh/uv/) 后，在任意目录执行下面的命令。演示在临时仓库中模拟客户端，实际运行 MCP 和 Hook，无需 API 密钥或客户端配置。

```sh
uvx workspace-memory demo
```

![从交接支付重试测试到保护人工修改的七步演示](https://raw.githubusercontent.com/Fqh22/workspace-memory/main/docs/demo-zh.gif)

动图按命令行演示的七步绘制。展开下方可看实际终端输出。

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

## 下一位 Agent 会看到什么

| 时机 | 实际行为 |
| --- | --- |
| 新会话开始 | 读取当前交接、未决问题和 Git 新鲜度。默认预算约 1,000 token。已核实工作目录且有看板时，`auto` 优先保留适用的约束，普通决策或踩坑最多带一条简短记录。 |
| 准备改文件 | 支持的 Hook 在命中路径时最多返回 3 条规则，同一会话去重。可用 `uvx workspace-memory resume --path src/pay.py` 手动预览。 |
| 追问当时的原因 | 用 `handoff_pack(query=...)` 补读相关历史。要看原文，用标识符、路径或 ID 调 `recall`。已验证修复的旧坑可以附证据标记为已解决。 |
| 多人共同收尾 | 兼容的检查点更新可自动合并。托管看板被人手工修改后，系统拦截局部覆盖，等你核对文件再对齐。 |

核心使用 SQLite FTS5 和 4 个 Python 运行依赖，无需后台模型或向量服务。客户端可能把返回的上下文发送给模型服务商。

## 接入客户端

[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522workspace-memory%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522workspace-memory%2522%255D%257D)
[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_MCP-000000?logo=cursor&logoColor=white)](https://cursor.com/en/install-mcp?name=workspace-memory&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJ3b3Jrc3BhY2UtbWVtb3J5Il19)

在可信的仓库根目录选择一条命令。先加 `--dry-run` 可以查看将要修改的内容。

| 客户端 | 命令 | 什么时候看到提醒 |
|---|---|---|
| Antigravity | `uvx workspace-memory setup antigravity` | `SessionStart` 带入交接，编辑命中后排队，在**下一次模型调用**（`PreInvocation`）提醒；作用域与重复注册说明见[接入指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/install.md#antigravity) |
| Codex | `uvx workspace-memory setup codex` | 开场带入交接，`apply_patch` 前提醒（`PreToolUse` 上下文支持随版本有差异） |
| Claude Code | `uvx workspace-memory setup claude` | 开场带入交接，`Edit`、`Write`、`MultiEdit` 前提醒 |
| Cursor / VS Code | `uvx workspace-memory setup cursor` / `uvx workspace-memory setup vscode` | MCP 工具（`.cursor/mcp.json` 或 `.vscode/mcp.json`）与按需触发的 Prompts / Resources，可配合 [Agent Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) |
| Gemini CLI / OpenCode | `uvx workspace-memory setup gemini` / `uvx workspace-memory setup opencode` | MCP 工具（`.gemini/settings.json` 或 `opencode.json`）与按需触发的 Prompts / Resources |
| 其他 MCP 客户端 | 通过 stdio 启动 `uvx workspace-memory` | 裸命令会等待标准输入里的 JSON-RPC 请求。HTTP 接入与各客户端验证情况见[兼容指南](https://github.com/Fqh22/workspace-memory/blob/main/docs/clients.md)。 |

按上表接入 Cursor、VS Code、Gemini CLI 或 OpenCode 时，启动后可让 Agent 调 `handoff_pack`，改文件前调 `recall(path="src/pay.py")`。这些接入提供 MCP 工具，编辑时不会自动提醒。也可以使用[交接 Skill](https://github.com/Fqh22/workspace-memory/blob/main/skills/workspace-memory-handoff/SKILL.md) 复用这套步骤。

同时使用 Codex 和 Claude Code 可执行 `uvx workspace-memory setup both`。默认开放 13 个工具。精简档和完整档见[工具说明](https://github.com/Fqh22/workspace-memory/blob/main/docs/tools.md)。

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

输出末尾会显示命中的规则和路径。预览不会消耗提醒次数。以下为中文环境（`WORKSPACE_MEMORY_LANG=zh`）的实际输出。

```text
src/pay.py · 1 matching decision(s) · local preview
- 支付重试: 同一笔支付重试必须复用幂等键。
  src/pay*.py
```

还记得关键词、但想不起文件名时，可在同一仓库里按词检索。Bash 和 PowerShell 中的 `$PWD` 会传入工作树绝对路径。

```sh
uvx workspace-memory pack --project shop --worktree "$PWD" --query "幂等键"
```

检查结果里是否出现复用幂等键的决定。系统按词面匹配，换种说法没找到时可换回原始标识符或文件路径。定向查询在交接预算内最多补充两条摘录。

**收尾时可以直接把这段话交给 Agent。**

> 读取当前工作树的 `handoff_pack`，核对项目和 Git 差异。用返回的 `expected_revision` 调用 `checkpoint_put`，保留他人成果，写明已验证结果和一个具体的下一步。告诉我 `HANDOFF.md` 是否已同步，遇到冲突请说明原因。

## 常见问题与隐私

- **清缓存后离线 Hook 报错**。执行 `uvx --refresh workspace-memory --help`，重启客户端，再运行 `uvx workspace-memory doctor --plain`。
- **多端共用本机服务**。在项目根目录运行 `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`，让客户端连接 `http://127.0.0.1:8765/mcp`。用 `doctor --plain` 核对各端的数据库标识。若客户端配置中禁用了该服务，或本机 HTTP 服务不可达，Hook 会跳过注入，编辑照常进行。
- **已有库升级到 1.5.2**。新写入内容支持驼峰子词检索。需要检索历史子词或遇到索引告警时，按[旧库索引维护](https://github.com/Fqh22/workspace-memory/blob/main/docs/ops.md#旧库索引维护)操作。
- **从 1.2 或 1.3 升级**。参阅[安装与兼容说明](https://github.com/Fqh22/workspace-memory/blob/main/docs/install.md)及[检索范围与路径规则](https://github.com/Fqh22/workspace-memory/blob/main/docs/tools.md)。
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
