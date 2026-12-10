# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Workspace Memory（原名 `dsh-rag`）为多客户端 AI 协作（Antigravity、Codex、Grok、WorkBuddy、DeepSeek Harness 等）提供跨会话共享交接与多 Agent 协作防撞车能力。结束工作时写下当前状态、验证结果和下一步；新会话或另一位 Agent 接手时读取一张交接卡，并通过实时红绿灯与在途声明判断状态是否最新。

Python 服务提供无状态 HTTP（默认精简 `core` 工具集，面向通用多客户端）和 stdio（默认完整 `full` 工具集，兼容 DSH 与面板）两种 MCP 传输，使用本地 SQLite 保存结构化状态、现场快照与记忆。

## 核心能力（v0.9.0）

- **三态新鲜度红绿灯**：发布成功（`synced`）时自动锚定当前工作区现场指纹（排除 `HANDOFF.md` 自身）；读取 `handoff_pack` 时实时比对磁盘现状，给出 🟢 最新 / 🔴 已过期（附精炼变动摘要）/ ⚪ 无法比对（跨工作树分叉或老看板，绝不给假绿灯）。
- **多 Agent 轻量打卡牌**：`work_claim` / `work_release` 支持开工声明负责模块与文件（默认 2 小时自动过期），`checkpoint_put` 成功发布时按 `claim_id` 自动撤卡，版本冲突时提示保留对方验收条目。
- **防膨胀护栏与工具集分流**：托管看板写入自动控重（旧进展留存历史库），手工看板超长时轻提醒；HTTP 默认 `core` 档位隐藏 DSH 专属工具以降低上下文负担，stdio 默认 `full` 档位完整保留 DSH 体验。
- **非顶层项目路径映射**：支持通过 `data/project-registry.json` 登记 `_drafts/*` 或子目录项目，按最长路径匹配对应各自的 `HANDOFF.md`。

## 快速开始

需要 Git、Python 3.10+。使用 DSH 安装脚本前，先打开一次目标 DSH profile。

**Windows PowerShell**

```powershell
git clone https://github.com/Fqh22/workspace-memory.git
cd workspace-memory
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

**macOS / Linux**

```bash
git clone https://github.com/Fqh22/workspace-memory.git
cd workspace-memory
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
bash scripts/install.sh
```

重启 DSH 后，在工具列表确认 `mcp__rag__handoff_pack` 可用。安装脚本默认配置桌面 profile 和面板。Web profile、仅装 MCP、手动配置，以及其他客户端的 HTTP 接入见 [安装与接入](docs/install.md)。

## 一次完整交接

1. 新会话调用 `handoff_pack({"project":"my-project"})`。选定同一个项目名，并记下输出中的 `expected_revision`。有项目看板时，以包里的已发布正文为当前状态。
2. 收尾时调用 `checkpoint_put`，写入可复核的结果。把示例中的占位值替换成上一步返回的版本。首次创建看板且响应没有版本时，省略该参数。

   ```json
   {
     "project": "my-project",
     "expected_revision": "<刚读取的看板版本>",
     "goal": "完成导入流程",
     "done": ["已验证样例可正常导入"],
     "next": ["用空文件验证错误提示"],
     "validation": ["样例导入测试通过，输出与预期一致"],
     "files": [{"path": "tests/fixtures/import.csv", "why": "已验证的输入样例"}]
   }
   ```

3. 查看 `publication.status`。`synced` 表示看板已发布，`conflict` 时重读并合并，`manual` 表示手工维护的文件正文需要人工更新。下次会话再次调用 `handoff_pack`。

项目目录存在时，服务从项目根的 `HANDOFF.md` 读取已发布状态。结构化字段和待确认草稿可用 `checkpoint_get` 查阅。已知原文事件位置时，可补充 `source_refs`，每条记录包含 `session_id` 和 `seq`。开场提示根据实际工作目录选择项目。目录无法确认项目时，可以读取工作区交接卡或手动指定项目。项目名尚未核验时，检索历史记忆可使用不带 `project` 的 `recall`。

## 数据与隐私

SQLite 数据库和导出文件保存在本机。默认智谱向量后端在配置 API 凭证后会发送待向量化的文本。设置 `DSH_RAG_EMBED=off` 可使用纯关键词检索，`local` 可在本地模型准备好后运行向量检索。发布看板前请审阅其中的项目状态、路径和会话指针。详见 [环境变量与隐私](docs/install.md#环境变量与隐私)。

## 文档

| 内容 | 入口 |
| --- | --- |
| DSH、其他 MCP 客户端、归档守护与面板安装 | [安装与接入](docs/install.md) |
| MCP 工具、版本冲突和离线发布 | [工具与页面层](docs/tools.md) |
| 备份、清理、检查和回滚 | [日常运维](docs/ops.md) |
| 数据流、项目归属和存储结构 | [设计与数据结构](docs/design.md) |
| 上下文包段序、裁剪和版本 | [上下文包格式](docs/pack-format.md) |
| 开发、测试和贡献 | [开发指南](docs/dev.md) |
| 项目研究与历史判断 | [HANDOFF.md](HANDOFF.md) |

许可证为 [MIT](LICENSE)。
