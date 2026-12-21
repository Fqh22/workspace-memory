# Workspace Memory 贡献约定

- 从 [README](README.md) 了解入口。接手前用 `git status -sb` 检查分支和工作树，保留已有改动。[HANDOFF.md](HANDOFF.md) 记录当前交接状态与仍待验证的事项。
- 测试使用临时数据库、项目根和交接导出目录。按 [开发指南](docs/dev.md) 隔离归档状态，保持向量后端关闭（默认 `off`；可选仅支持 OpenAI 兼容 `/embeddings`），避免连接生产数据库或改动正在运行的客户端配置。
- 最小检查为 `python -B scripts/selftest_projects.py`。完整离线矩阵用 `python -B scripts/run_selftests.py --plugin`。Windows 控制台可设置 `PYTHONIOENCODING=utf-8`。
- 发布交接正文前，审阅项目路径、会话指针和数据披露范围，保留已有手工看板。
- 环境变量优先使用 `WORKSPACE_MEMORY_*`；旧名 `DSH_RAG_*` 继续有效。
