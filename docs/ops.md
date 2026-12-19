# 日常运维

## 体检与状态观测

```sh
# 查看项目集成、客户端 MCP 路由、store_id 同库一致性与数据库健康
workspace-memory doctor --plain

# 查看交接新鲜度红绿灯、在途打卡与本地 Hook 命中/去重统计
workspace-memory status --stats --plain
```

源码仓库环境下也可用以下 CLI 做深度检查：

```sh
python src/cli.py doctor
python src/cli.py cache --limit 20
python src/cli.py relay --limit 100
python src/cli.py ingest --dry-run
```

## 清理、过期路径巡检与恢复

默认仅预览不修改，执行 `--apply` 也是软归档（可随时 `restore` 恢复）：

```sh
# 1. 预览常规清理计划（同时输出绑定路径已全部不存在的决策提醒）
python src/cli.py cleanup

# 2. 将路径已全部不存在的决策/踩坑纳入归档候选（混合 glob 或无法确定路径保守保留）
python src/cli.py cleanup --stale-paths

# 3. 确认后执行软归档，或按 ID 恢复
python src/cli.py cleanup --apply
python src/cli.py restore --id 123
```

如需物理硬删历史归档记录（`--purge`）或删除整个项目记忆（`prune --confirm`），程序会自动先生成一份 SQLite 快照备份。

## 备份与恢复

- **备份范围**：SQLite 数据库（`memory.db`）、各项目根 `HANDOFF.md`（通常已随项目 Git 托管）及导出目录。
- **WAL 一致性**：服务启用 SQLite WAL 模式，建议在停写后复制文件，或使用 SQLite 在线备份 API 取一致快照。
- **恢复校验**：恢复前先保留旧库副本；替换后运行 `doctor --plain` 与一次 `resume` 核对可读性。

## 可选向量索引维护

默认 `DSH_RAG_EMBED=off` 无需维护向量。若启用了 `zhipu` 或 `local` 向量后端：

```sh
python scripts/backfill_vectors.py   # 补齐当前模型缺失向量
python scripts/reembed.py            # 切换模型后全量重算并清理旧模型向量
```

## 升级与回滚

- **uvx 安装版升级**：运行 `uvx --refresh workspace-memory --help` 刷新离线缓存；若 Antigravity 原先使用 `v1.2.0` 托管 Hook，重跑 `uvx workspace-memory setup antigravity` 即可自动升级并保留手工改动。
- **常驻 HTTP 服务升级**：更新代码或包后重启本地 HTTP 进程，调用 `GET http://127.0.0.1:8765/healthz` 核对 `version` 与 `store_id`，再跑 `doctor --plain`。
- **回滚**：先停写进程，恢复配套版本的代码、数据库快照与配置，重启后验证 `doctor --plain`。
