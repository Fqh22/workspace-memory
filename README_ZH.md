# Workspace Memory

> **Language**: [English](README.md) | **中文**

换个客户端继续上次的工作。Workspace Memory 把交接保存在 `HANDOFF.md`，修改文件时还可以自动带回相关决策。在项目目录用 [uv](https://docs.astral.sh/uv/) 启动 MCP 服务。

```sh
uvx workspace-memory
```

首次运行会从 [PyPI](https://pypi.org/project/workspace-memory/) 安装。服务启动后等待 MCP 客户端通过标准输入发送请求，按 Ctrl+C 退出。

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

| 对比项 | 纯 Markdown | 后台模型型记忆 | workspace-memory |
|---|---|---|---|
| 依赖 | 文本编辑器 | 模型和后台任务 | Python 3.10+ 标准库 |
| token 成本 | 读入多少算多少 | 摘要、检索结果可能消耗 token | 交接包可限预算，路径匹配最多返回 3 条 |
| 隐私 | 文件本地保存 | 取决于模型部署位置 | 默认本地 SQLite，hook 内容进入客户端上下文 |
| 多 agent 并发冲突 | 手动协调 | 取决于具体实现 | 在途声明、版本检查、兼容更新自动合并 |

### 在 Claude Code 或 Codex 体验交接（1.2+）

第一条命令用临时项目模拟交接、路径命中和重复编辑，可在任意目录运行。其余命令请在可信项目根目录运行。只接入一个客户端时，把 `both` 换成 `claude` 或 `codex`。

```sh
uvx workspace-memory demo
uvx workspace-memory setup both --dry-run
uvx workspace-memory setup both
uvx workspace-memory init --dry-run
uvx workspace-memory init
uvx workspace-memory resume
uvx workspace-memory doctor --plain
```

`setup` 在项目内配置 MCP 和 Hook。重启客户端，检查项目和 Hook 信任提示。生成的命令使用 `uvx --offline`，客户端需能访问同一套 uv 和缓存。新版上架前，本地构建可先用 `uv tool install path/to/wheel.whl` 安装。

`init` 参考最近五条提交标题、文档标题和构建文件，保留已有交接。分享前请先查看预览。用 `uvx workspace-memory status --stats --plain` 看触发次数和去重情况。用 `uvx workspace-memory uninstall --dry-run` 预览，再执行 `uvx workspace-memory uninstall` 撤销接入，保留交接和记忆。

[接入细节](docs/install.md) · [路线图和验收步骤](docs/roadmap.md)

Antigravity 用户请先运行 `uvx workspace-memory setup antigravity --dry-run`，核对后去掉 `--dry-run`。Codex 请另行执行 `setup codex`。`both` 仍指 Claude Code 和 Codex。详见 [Antigravity 接入和限制](docs/install.md#antigravity)。

### 手动配置 Claude Code Hook（与 setup 二选一）

在可信项目根目录启动 Claude Code。将以下配置合入 `.claude/settings.json`。开场读取交接包，编辑时按相对路径查决策。hook 只补充上下文，不拦截操作，模型可能在下一轮才读到提示。

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [{ "type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10 }] }
    ],
    "PreToolUse": [
      { "matcher": "Edit|Write|MultiEdit", "hooks": [{ "type": "command", "command": "uvx --offline workspace-memory claude-hook", "timeout": 10 }] }
    ]
  }
}
```

先运行顶部命令一次，让离线 hook 能从 uv 缓存加载。以 `shop` 目录为例，在根目录写好 `HANDOFF.md`，再绑定一条决策。

```sh
uvx --offline workspace-memory remember --project shop --kind decision --title Payments --content "Reuse the idempotency key on every retry." --path "src/pay*.py"
```

安装版默认以当前 Git 仓库（否则为当前目录）的父目录为工作区，数据按工作区保存在 `~/.workspace-memory/`，默认关闭向量。`DSH_RAG_*` 沿用原项目 `dsh-rag` 的名称，兼容已有配置。与源码服务共用时，统一设置 `DSH_RAG_PROJECTS_ROOT` 和 `DSH_RAG_DATA`。

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![npm](https://img.shields.io/npm/v/dsh-rag-panel)](https://www.npmjs.com/package/dsh-rag-panel)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## 核心特性

- **零强制依赖 & 标准封装**：核心交接、MCP（stdio + 无状态 Streamable HTTP）与 SQLite FTS5 中文 bigram 检索均为纯 Python 标准库实现；提供标准 `pyproject.toml`（`workspace-memory` / `workspace-memory-server` 入口），`numpy` 与 `zstandard` 均为可选加速。
- **字段级三路自动合并**：多 Agent 持旧 `expected_revision` 并发更新互不重叠字段（如一方改 `done`、另一方改 `validation`）或增量追加列表时，服务端基于历史快照自动三路合并并发布，消灭假冲突重试；仅在同标量并发修改或破坏性编辑时拦截冲突。
- **路径绑定决策记忆**：`remember` 支持 `paths` 绑定代码文件或目录通配符（如 `src/store*.py`、`app_core/memory`），`recall` 支持按 `path` 零向量精准召回关联决策与踩坑。
- **三态新鲜度红绿灯**：发布成功（`synced`）时自动锚定工作区现场指纹（排除 `HANDOFF.md` 自身）；读取 `handoff_pack` 或执行 `cli.py status` 时实时比对磁盘现状，给出 🟢 最新 / 🔴 已过期 / ⚪ 无法比对（分叉 worktree 绝不给假绿灯）。
- **多 Agent 打卡与防漂移护栏**：`work_claim` / `work_release` 开工声明负责模块（默认 2 小时过期，发布 `synced` 自动撤卡）；写入未登记项目名时温和提示防孤儿项目扩散；HTTP 默认 `core` 档位（13 工具）降低上下文开销，stdio 默认 `full` 档位完整兼容 DSH。
- **模块化纯净架构**：协议分发、工具声明、业务处理、HTTP 传输、三路合并、检索/交接/协作存储彻底解耦，CI 自动守护零循环依赖。

---

## 快速开始

需要 Git 与 Python 3.10+。

### 方式一：轻量跨客户端 HTTP MCP（推荐，零第三方依赖）

```bash
git clone https://github.com/Fqh22/workspace-memory.git
cd workspace-memory

# 启动无状态 HTTP MCP（默认 core 精简工具集，纯标准库即可运行）
python src/server.py --http 127.0.0.1:8765
```

或安装为标准 CLI 包（可选 `[all]` 启用 `numpy` 向量加速与 `zstandard` DSH 日志解压）：

```bash
pip install -e .          # 零第三方依赖核心版
# pip install -e ".[all]" # 可选：启用 numpy + zstandard
workspace-memory-server --http 127.0.0.1:8765
```

在支持 Streamable HTTP 的 MCP 客户端中指向 `http://127.0.0.1:8765/mcp` 即可（探活：`GET http://127.0.0.1:8765/healthz`）。

> **源码运行的默认约定与适用边界**
> - **项目根目录**：默认把本仓库的**父目录**当作工作区（扫描同级子目录作为项目）。如果你把仓库单独克隆在 `~/Downloads` 等目录，启动前请显式设置 `DSH_RAG_PROJECTS_ROOT=/你的代码总目录`。
> - **离线零 Key 可用**：`DSH_RAG_EMBED` 默认为 `zhipu`，未配 API Key 时会自动降级为纯本地 FTS5 关键词 + 路径绑定检索，完全不影响核心交接功能；想彻底静默离线可直接设 `DSH_RAG_EMBED=off`。
> - **无需安装 DSH**：项目原名 `dsh-rag`，环境变量为向后兼容保留了 `DSH_RAG_*` 前缀；HTTP 模式默认已隐藏全部 DSH 专属工具，任意支持 MCP 的客户端均可独立使用。
> - **适用边界**：定位为**单人本地多 Agent / 多客户端协作**（默认仅监听 `127.0.0.1`；HTTP 拒绝非回环 Host 与跨站写入，可选 `DSH_RAG_TOKEN`），不面向多人共享公网部署，也不同步到云端。

### 方式二：接入 DeepSeek Harness (DSH)

先打开一次目标 DSH profile，再运行对应平台安装脚本（默认安装 stdio MCP 与本地面板）：

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

```bash
# macOS / Linux
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
bash scripts/install.sh
```

更多客户端配置、环境变量与自动归档见 [安装与接入](docs/install.md)。

---

## 典型用法

### 1. 一次完整的多 Agent 交接

1. **开场读卡**：调用 `handoff_pack({"project": "my-project", "worktree": "/abs/path"})`，获取分层上下文包、新鲜度红绿灯、在途打卡与 `expected_revision`（省略 `project` 时可由 `worktree` 自动反推）。
2. **并行打卡（可选）**：调用 `work_claim({"project": "my-project", "actor": "codex", "focus": "重构存储层", "files": ["src/store.py"]})`。
3. **收尾发布**：调用 `checkpoint_put`，携带 `expected_revision`（并行协作时建议带 `append: true` 与 `claim_id`）：

```json
{
  "project": "my-project",
  "expected_revision": "<刚读取的看板版本>",
  "goal": "完成导入流程",
  "done": ["已验证样例可正常导入"],
  "next": ["用空文件验证错误提示"],
  "validation": ["样例导入测试通过"],
  "files": [{"path": "tests/fixtures/import.csv", "why": "已验证输入样例"}],
  "append": true,
  "actor": "codex",
  "claim_id": "clm_xxxxxxxxxx"
}
```

4. **检查 `publication.status`**：`synced` 表示已同步到项目根 `HANDOFF.md`（若期间另一位 Agent 改了非重叠字段，服务端自动三路合并）；`conflict` 表示同字段真实冲突，重读合并后重试；`manual` 表示人工维护看板，跳过文件覆写。

### 2. 按代码路径绑定与召回决策记忆

```json
// 写入时绑定代码路径/通配符
remember({
  "project": "my-project",
  "kind": "decision",
  "title": "存储层禁止顶层硬依赖 numpy",
  "content": "未装 numpy 时自动退化为纯标准库 array/math 路径。",
  "paths": ["src/store*.py"]
})

// 修改相关文件前按路径零向量精准召回
recall({"query": "", "project": "my-project", "path": "src/store_search.py"})
```

### 3. 轻量外部 Hook（无需依赖 AI 自觉）

```bash
# 供 SessionStart Hook 或终端快速查看单行红绿灯与在途打卡
python -B src/cli.py status --worktree /path/to/repo --plain

# 也可挂到目标仓库的 .git/hooks/post-commit（永不阻塞提交）
python scripts/hooks/git-post-commit.py
```

---

## 数据与隐私

SQLite 数据库和导出文件默认全部保存在本机。设置 `DSH_RAG_EMBED=off` 可完全离线运行纯关键词 + 路径绑定检索；默认 `zhipu` 向量后端仅在配置 API Key 时发送待向量化文本；`local` 模式可在本地模型就绪后离线向量检索。详见 [环境变量与隐私](docs/install.md#环境变量与隐私)。

---

## 文档导航

| 内容 | 入口 |
| --- | --- |
| 安装、多客户端接入、Hook 与隐私说明 | [安装与接入](docs/install.md) |
| MCP 工具清单、三路合并与离线发布 | [工具与页面层](docs/tools.md) |
| 模块分层、架构边界与 SQLite 数据模型 | [设计与数据结构](docs/design.md) |
| 备份、清理、体检与升级回滚 | [日常运维](docs/ops.md) |
| 上下文包段序、裁剪与前缀缓存设计 | [上下文包格式](docs/pack-format.md) |
| 本地自测、CI 清单与贡献约定 | [开发指南](docs/dev.md) |
| 项目研究与历史实测判据 | [HANDOFF.md](HANDOFF.md) |

许可证为 [MIT](LICENSE)。
