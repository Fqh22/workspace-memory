# Workspace Memory

[![CI](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/Fqh22/workspace-memory/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/workspace-memory)](https://pypi.org/project/workspace-memory/)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Language**: [English](README.md) | **中文**

**在多个 AI 编程客户端之间切换时，不用每次从头再讲一遍项目背景。**

今天你在 Claude Code 里踩了一个支付重试的坑，顺手记了一条绑定 `src/pay*.py` 的决策；明天切到 Codex、Antigravity 或 Cursor 改 `src/pay.py`——新接手的 Agent 会自动看到上次做到哪、代码期间有没有变，以及那条不能破坏的约束。

![SessionStart and PreToolUse in a checkout project](https://raw.githubusercontent.com/Fqh22/workspace-memory/v1.1.0/docs/demo.gif)

---

## 30 秒零风险体验

无需配置、无需 API Key、不改动你电脑上的任何项目文件。装有 [uv](https://docs.astral.sh/uv/) 即可运行：

```sh
uvx workspace-memory demo
```

*（如果之前缓存过旧版本，先运行一次 `uvx --refresh workspace-memory demo` 刷新缓存。）*

---

## 支持的客户端

| 客户端 | 支持深度 | 接入方式 |
|---|---|---|
| **Claude Code、Codex、Antigravity** | **原生深度接入**（MCP + 生命周期 Hook） | 下方一键 `setup` / `uninstall` |
| **Cursor、Windsurf、Cline、OpenCode、Grok Build** *(任意 MCP 客户端)* | **标准 MCP 接入**（共享交接卡 + 路径决策） | 连接本机 HTTP `http://127.0.0.1:8765/mcp` 或 stdio `uvx workspace-memory`，配合 [docs/SKILL.md](docs/SKILL.md) |
| **DeepSeek Harness (DSH)** | **专用完整集成**（全量 MCP + 会话归档 + 面板） | 运行 `scripts/install.ps1` / `install.sh`（可选配 [dsh-rag-panel](plugin/README.md)） |

---

## 1 分钟接入项目

在可信项目根目录执行。每一步都支持 `--dry-run` 预览，随时可用 `uninstall` 干净退场：

```sh
uvx workspace-memory setup both          # 接入 Claude Code + Codex（也可单选 claude / codex / antigravity）
uvx workspace-memory init                # 缺少 HANDOFF.md 时按本地文档与提交建首卡，已有文件原样保留
uvx workspace-memory doctor --plain      # 检查路由、Hook 状态与跨客户端是否指向同一个数据库
```

不想用了随时一键撤销（保留你的 `HANDOFF.md` 和记忆库）：

```sh
uvx workspace-memory uninstall
```

**零风险默认保证：** 100% 本机运行（Python 3.10+ 标准库 + SQLite） · 无需 API Key 与云同步 · 不碰 Git 分支、绝不覆盖手写 `HANDOFF.md` · 数据统一存放在 `~/.workspace-memory/`（删掉该目录即彻底清空）。

---

## 为什么不用纯手写 `HANDOFF.md` 或后台模型记忆？

手写交接很容易过期却没人提醒，改具体文件时模型也不会主动去翻，双端并行写还会互相覆盖；而后台模型/重向量记忆则容易吃爆 Token，甚至把过时的旧架构高分召回来误导 Agent。

| 维度 | `AGENTS.md` / `CLAUDE.md` | 客户端原生记忆 | 后台模型型记忆 | **Workspace Memory** |
|---|---|---|---|---|
| 最适合放什么 | 静态项目规范与风格 | 个人聊天偏好 | 模糊长期联想 | **跨端活跃交接态 + 路径绑定决策** |
| 运行依赖 | 文本编辑器 | 绑定单一客户端 | 外部模型 + 向量库 | **Python 3.10+ 标准库 + 本地 SQLite** |
| 防过期机制 | 纯手工维护 | 较弱 | 旧记忆易“自信误导” | **Git 红绿灯（🟢/🔴/⚪）+ 变更复核提醒** |
| 多 Agent 协作 | 手工合并 | 单端孤岛 | 视实现而定 | **开工打卡 + 字段级自动合并防覆盖** |

- **确定性低噪音**：按代码路径零向量精准召回（最多 3 条、同会话去重），代码变更后自动附带 `[verify: path changed]` 提醒先核对代码。
- **单机多端防脑裂**：多客户端可共用一个本地 HTTP 服务（`workspace-memory-server --http 127.0.0.1:8765`），`doctor --plain` 会自动检查是否误连了两个不同的库。

---

## 边界与已知限制

- **仅面向单人本地开发**：仅监听 `127.0.0.1` 回环，不做云同步，不面向多人公网部署。
- **不做后台 LLM 自动总结**：`init` 与收尾草稿只记录确定的本地事实（文档标题、提交、变更文件），绝不替你杜撰进度。
- **Antigravity 使用说明**：MCP 需在全局配置注册（或复用本机 HTTP 服务）；路径提醒在编辑后的下一轮自动注入（非编辑前硬拦截）。详见 [安装与接入](docs/install.md#antigravity)。
- **默认 Fail-Open**：Hook 异常或本机 HTTP 短暂断线时永不阻塞文件编辑，也不会静默回退去读另一套本地库。

---

## 文档导航

| 内容 | 入口 |
| --- | --- |
| 安装、全客户端接入、Hook、环境变量与隐私 | [安装与接入](docs/install.md) |
| 跨客户端轻交接 Skill 模板 | [SKILL.md](docs/SKILL.md) |
| MCP 工具清单、三路合并与离线发布 | [工具与页面层](docs/tools.md) |
| 架构分层与 SQLite 数据模型 | [设计与数据结构](docs/design.md) |
| 备份、清理、体检与升级回滚 | [日常运维](docs/ops.md) |
| 上下文包段序与预算裁剪 | [上下文包格式](docs/pack-format.md) |
| 路线图与版本策略 | [路线图](docs/roadmap.md) |
| 本地开发、离线自测与贡献约定 | [开发指南](docs/dev.md) |

许可证为 [MIT](LICENSE)。
