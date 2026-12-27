# 开发、测试与贡献

## 环境准备

需要 Git 与 Python 3.10+。运行时包含 5 个轻量依赖（`filelock`、`httpx`、`loguru`、`starlette`、`uvicorn`）；可选依赖见 `pyproject.toml`（`numpy`、`zstandard`）；开发依赖为 `pytest`、`pytest-cov`、`hypothesis`、`ruff`。面板静态测试需要 Node.js 18+（CI 使用 Node.js 20）。

向量默认关闭（`off`）；如需启用，仅支持 OpenAI 兼容 `/embeddings` 接口（设 `WORKSPACE_MEMORY_EMBED=openai`）。离线自测也会显式将向量设为 `off`。

## 本地离线自测

所有自测均在临时目录中隔离运行，不触碰生产库与用户配置。统一入口：

```sh
ruff check src
python -B -m pytest tests/ -v
python -B scripts/run_selftests.py --plugin
python -B scripts/rehearse_prod_db.py
```

最小检查：

```sh
python -B scripts/selftests/selftest_projects.py
```

完整 CI 清单由 `scripts/run_selftests.py` 执行，覆盖导入边界、默认离线后端、存储、Hook、MCP、HTTP 与体验回归。Ubuntu 上运行 Python 3.10 与 3.12 的自测，另有独立的面板检查和发行包检查。发行包检查安装构建好的 wheel，离开源码目录后执行中英文首页的练习命令，并将文档中的 JSON 配置与安装器的产物逐项比对。

Windows 控制台可设置 `PYTHONIOENCODING=utf-8`。

## 离线发行包验收

在独立目录构建源码包与 wheel，并脱离源码目录验收离线 `uvx`、三档工具数、模拟 Hook 与卸载保留：

```sh
uv build --out-dir dist/check
python -B scripts/selftest_wheel.py dist/check
```

## 贡献约定

- **轻量运行依赖**：运行时仅保留 `filelock`、`httpx`、`loguru`、`starlette`、`uvicorn`（禁引入重型外部服务或向量库）；模块边界由 `scripts/check_imports.py` 守护，Python 3.10 兼容路径必须有测试覆盖。
- **环境隔离**：新增测试必须隔离 `HOME`、`USERPROFILE`、`CODEX_HOME`、`DSH_RAG_*` 与 `WORKSPACE_MEMORY_*`，并在 Windows 上显式关闭 SQLite 连接以防临时目录清理失败。
- **安全与隐私**：Hook 默认 Fail-Open；`*.hooks.sqlite3` 禁止持久化原始决策正文、路径、提示词或明文会话 ID；凭证与运行数据绝不入库或提交 Git。

## 发布到官方 MCP Registry

发版打 tag 且确认 PyPI 与 `server.json` 版本一致后，可手动执行：

```sh
mcp-publisher login github
mcp-publisher publish
```
