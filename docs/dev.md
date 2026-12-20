# 开发、测试与贡献

## 环境准备

需要 Git 与 Python 3.10+（核心测试零第三方依赖；面板静态测试需要 Node.js 18+，CI 使用 Node.js 20）。

## 本地离线自测

所有自测均在临时目录中隔离运行，不触碰生产库与用户配置。执行时统一设置 `DSH_RAG_EMBED=off`（Windows 控制台加 `PYTHONIOENCODING=utf-8`）：

```sh
python -B scripts/check_imports.py          # 模块边界与零循环依赖守卫
python -B scripts/selftest_contracts.py
python -B scripts/selftest_projects.py
python -B scripts/selftest_store.py
python -B scripts/selftest_update.py        # 离线向量与关键词更新
python -B scripts/selftest_collab.py
python -B scripts/selftest_hooks.py
python -B scripts/selftest_onboarding.py
python -B scripts/selftest_antigravity.py
python -B scripts/selftest_experience.py    # 项目范围、路径改绑、跨端提醒、旧版本冲突与本地计数
python -B scripts/selftest_v121.py          # 统一 HTTP 路由、source_commit、supersedes_id、Stop 草稿、v1.2.0 升级
python -B scripts/selftest_scenarios.py     # 子目录中文路径、空 Git 仓库、1000 条噪声、损坏库 Fail-Open、双 HTTP 错库
python -B scripts/selftest_cleanup_rules.py
node scripts/selftest_plugin.mjs
```

完整 CI 清单见 [.github/workflows/ci.yml](../.github/workflows/ci.yml)。Ubuntu 上运行 Python 3.10 与 3.12 的自测，另有独立的面板检查和发行包检查。发行包检查安装构建好的 wheel，离开源码目录后执行中英文首页的练习命令，并将文档中的 JSON 配置与安装器的产物逐项比对。

## 离线发行包验收

在独立目录构建源码包与 wheel，并脱离源码目录验收离线 `uvx`、三档工具数、模拟 Hook 与卸载保留：

```sh
uv build --out-dir dist/check
python -B scripts/selftest_wheel.py dist/check
```

## 贡献约定

- **零强制依赖**：核心存储、MCP 协议、HTTP 传输、Hook 与 CLI 禁止引入非标准库强依赖；Python 3.10 兼容路径（如无 `tomllib` 时的降级解析）必须有测试覆盖。
- **环境隔离**：新增测试必须隔离 `HOME`、`USERPROFILE`、`CODEX_HOME` 与 `DSH_RAG_*`，并在 Windows 上显式关闭 SQLite 连接以防临时目录清理失败。
- **安全与隐私**：Hook 默认 Fail-Open；`*.hooks.sqlite3` 禁止持久化原始决策正文、路径、提示词或明文会话 ID；凭证与运行数据绝不入库或提交 Git。
