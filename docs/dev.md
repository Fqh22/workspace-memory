# 开发、测试与贡献

按 [安装指南](install.md) 创建 Python 3.10+ 虚拟环境并安装依赖。执行自测时，在仓库根使用该环境的 `python`。面板检查需要 Node.js，CI 使用 Node.js 20。

## 本地验证

为每套测试选择独立的临时目录，隔离 `DSH_RAG_DATA`、`DSH_RAG_DB`、`DSH_RAG_PROJECTS_ROOT` 和 `DSH_RAG_HANDOFFS_ROOT`。自测可在目标临时目录中继续创建夹具。设置 `DSH_RAG_EMBED=off` 和 `DSH_RAG_STARTUP_ARCHIVE=0`，避免使用云向量和启动归档。Windows 控制台可设置 `PYTHONIOENCODING=utf-8`。

```bash
python -B scripts/check_imports.py
python -B scripts/selftest_projects.py
python -B scripts/selftest_store.py
python -B scripts/selftest_pack.py
python -B scripts/selftest_archive.py
python -B scripts/selftest_collab.py
python -B scripts/selftest_v1.py
python -B scripts/selftest_hooks.py
python -B scripts/selftest_onboarding.py
python -B scripts/selftest_mcp.py
python -B scripts/selftest_http.py
node scripts/selftest_plugin.mjs
```

[GitHub Actions 工作流](../.github/workflows/ci.yml) 维护完整检查列表，在 Linux 上使用 Python 3.10 和 3.12，并单独运行面板自测。HTTP 自测使用回环临时端口，涵盖读写版本、并发冲突、手工看板保护、离线发布，以及跨站写入和 DNS 重绑定拒绝。

## 离线安装包验收

准备好 Git、uv 和 Python 后执行以下命令。目标目录应只包含同一版本的一组发行包。

```sh
uv build --out-dir dist/check
python -B scripts/selftest_wheel.py dist/check
```

脚本在 `build/wheel-tests/` 下创建独立的 uv 缓存、工具目录、临时数据库、仓库和第二棵工作树。它从本地 wheel 安装，禁用网络索引，执行生成的命令，检查三档工具数量、两种客户端的模拟事件及卸载保留行为。人工接力验收见[路线图](roadmap.md)。

## 贡献约定

- 保持存储操作经现有仓储或 `Store` 接口完成，页面层沿用自己的事务。
- 改到 MCP 工具时检查正常入口、约束和错误响应；改到文件写入时验证旧数据、并发和失败后的可读性。
- 测试结果来自临时环境。验收部署版本时，需要单独确认实际运行的进程及其加载的源码。
- 提交前检查忽略规则和 diff，运行数据、凭证、会话原文留在本地。
