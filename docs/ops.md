# 日常运维与排障

日常操作可使用安装版 `uvx workspace-memory`。标注源码路径的维护命令请在对应版本的源码根目录运行。

## 体检与状态观测

```sh
# 查看项目集成、客户端 MCP 路由、store_id 同库一致性、重复/冲突告警与数据库健康
uvx workspace-memory doctor --plain

# 查看交接新鲜度红绿灯、在途打卡与本地 Hook 触发/送达/去重统计
uvx workspace-memory status --stats --plain

# 查看人类精简交接视图、按路径只读预览或完整机器视图
uvx workspace-memory resume
uvx workspace-memory resume --path src/pay.py
uvx workspace-memory resume --full
```

`doctor --plain` 会区分以下状态，便于快速定位：
- **配置与事件**：区分“已配置但尚未观测到事件”、“已观测到最近事件”、“已禁用（如 Codex `enabled = false`）”与“配置冲突（如 Antigravity 项目/全局指向不同目标）”。
- **v8 一致性与日志分级**：`doctor` 检查活跃状态唯一性（`Active singletons`）、失效交接卡堆积（`Superseded handoffs`）、交接快照对齐（`Snapshot coverage`）及 7 天内到期复审提醒（`Expiring memories`）；异常警告/错误独立写入 `logs/errors.log`（2 MB 轮转，保留 3 份），避免混入常规访问日志。
- **跨端同库校验**：同时打印 CLI 与可达 HTTP 端点的 `store_id` 简称；若 HTTP 不可达会报告无法核实（不以地址冒充已验证身份），若 CLI 与 HTTP 或两个 HTTP 端点指向不同库会显式告警。
- `status --stats --plain` 统计今天及前六个 UTC 自然日内的 MCP `checkpoint_put` 与 `handoff_put`。已同步数包含成功的自动合并，冲突数只计被拒绝的写入。手工改文件、`init`、普通草稿和历史版本未记录的操作均不计入。JSON 对应 `mcp_7d`。
- Hook 事件为累计次数，区分排队、已返回、重复、超容量与草稿。返回上下文只能证明 Hook 产生了结果。计数表保留项目名、日期或时间和数量，不保存提示词、补丁或原始会话 ID。

源码仓库环境下也可用以下 CLI 做深度检查：

```sh
python src/cli.py doctor
python src/cli.py status --stats
python src/cli.py preview
```

## 常见排障

1. **清空 `uv` 缓存或换机器后离线 Hook 失败**：托管 Hook 使用 `uvx --offline` 提速，空缓存下会在进入 Python 前失败。运行一次 `uvx --refresh workspace-memory --help` 刷新缓存，重启客户端后再执行 `uvx workspace-memory doctor --plain`。
2. **Antigravity 提示重复注册或冲突**：
   - 同名且同为托管 stdio 项：运行 `uvx workspace-memory setup antigravity --dry-run` 预览收敛计划，确认后执行 `setup antigravity` 移除有安装记录、未改写的冗余项目项。
   - 项目与全局目标不同（冲突）：Hook 会 Fail-Open 返回 `{}`；按 `doctor --plain` 提示的两个文件手动保留其一后再复验。
3. **本机 HTTP 服务临时停机**：Hook 不会阻塞文件编辑，也不会静默回退去读另一套本地库。重启 `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`，检查 `GET http://127.0.0.1:8765/healthz` 后再跑 `doctor --plain`。
4. **Codex Hook 静默无输出**：检查项目 `.codex/config.toml` 与全局 `CODEX_HOME/config.toml` 是否设置了 `enabled = false`；禁用状态下 Hook 会主动跳过。

## 清理、过期路径巡检与数据退场

**不要直接盲删整个数据目录（`~/.workspace-memory/`）**——该目录可能同时包含多个项目的记忆库、导出交接卡与安装收据（`integrations/`）。请按影响范围分三步操作：

1. **仅撤销当前项目集成**（保留 `HANDOFF.md` 与 SQLite 记忆库）：
   ```sh
   uvx workspace-memory uninstall --dry-run
   uvx workspace-memory uninstall
   ```
2. **清理或恢复过期记忆**（默认仅预览，`--apply` 为软归档，可随时 `restore`）：
   ```sh
   uvx workspace-memory cleanup                  # 预览常规清理、neverUsedOld.items 低频清单与失效路径/负向反馈提醒
   uvx workspace-memory cleanup --stale-paths    # 将路径已全部不存在的决策纳入候选
   uvx workspace-memory cleanup --stale-feedback # 将 stale > helpful 的记忆纳入候选
   uvx workspace-memory cleanup --apply          # 确认后软归档
   uvx workspace-memory restore --id 123         # 按 ID 恢复
   ```
3. **删除单个项目记忆或清空全部数据**：
   - 删除单项目记忆：`uvx workspace-memory prune --project <项目名> --confirm`（执行物理删除或 `--purge` 前会自动生成一份 SQLite 快照备份）。
   - 清空全部本机数据：先在各接入仓库执行 `uninstall`，核对 `~/.workspace-memory/` 内涉及的所有项目与备份位置后，再决定是否移除。

## 备份与恢复

- **数据文件清单**：`memory.db`（主 SQLite 库）、`*.hooks.sqlite3`（Hook 去重与计数状态）、可选的 `last_pack.txt`（库旁的交接包全文，由 `WORKSPACE_MEMORY_SAVE_LAST_PACK` 控制，兼容旧名 `DSH_RAG_SAVE_LAST_PACK`，安装版默认关闭，源码默认开启）、`integrations/`（安装收据）、`handoffs/`（无项目根时的导出目录），以及各项目根的 `HANDOFF.md`。
- **WAL 一致性**：服务启用 SQLite WAL 模式，建议在停写后复制文件，或使用 SQLite 在线备份 API 取一致快照。
- **恢复校验**：恢复前先保留旧库副本；替换后运行 `uvx workspace-memory doctor --plain` 与 `uvx workspace-memory resume` 核对可读性。
- `backup` 通过 SQLite 在线备份创建一致快照，并附上已有的项目注册表和别名文件。各项目的 `HANDOFF.md`、Hook 状态和客户端配置需另存。下文给出备份、校验和恢复命令。

## 旧库索引维护

**按需执行一次。** v1.5.2 沿用数据库结构 v8。新写入和更新的记录直接使用新分词，打开旧库不会批量重建。需要用 `server` 查到历史记录中的 `HTTPServerError`，或者 `doctor` 报项目索引缺失、全文索引有缺行或多余行时，再安排维护。其他库可跳过。

**1. 确认目标。** 安装版用户在原项目目录运行 `uvx workspace-memory doctor`，核对 JSON 中的 `db`。共享 HTTP 服务以目标实例的 `/healthz` 为准。在[对应版本源码](https://github.com/Fqh22/workspace-memory/tree/v1.5.2)根目录，用已装好 `requirements.txt` 的 Python 环境操作。维护脚本随源码提供。源码与安装版默认数据目录不同。

在临时终端中选择一组命令，先把示例路径换成实际路径。`WORKSPACE_MEMORY_DATA` 指向原项目注册表所在目录，`WORKSPACE_MEMORY_DB` 指向已有数据库。自定义库名或目录时，直接指定数据库绝对路径。

```powershell
$env:WORKSPACE_MEMORY_DATA = 'C:\private\wm'
$env:WORKSPACE_MEMORY_DB = Join-Path $env:WORKSPACE_MEMORY_DATA 'memory.db'
```

```sh
export WORKSPACE_MEMORY_DATA="/private/wm"
export WORKSPACE_MEMORY_DB="$WORKSPACE_MEMORY_DATA/memory.db"
```

**2. 只读预检。** 逐条运行。确认首条命令输出的路径正确且结构版本为 `8`。其他版本先单独备份并核对迁移方案。`--dry-run` 只统计记录、提示缺失的项目索引，不验证结构版本或分词新旧。路径不符、条数异常或任一步失败时停止。

```sh
python -B -c "import os, pathlib, sqlite3; p=pathlib.Path(os.environ['WORKSPACE_MEMORY_DB']).resolve(); c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True); print(p, c.execute('PRAGMA user_version').fetchone()[0]); c.close()"
python -B scripts/rebuild_fts.py --dry-run
```

**3. 暂停写入并备份。** `--keep 0` 保留原有快照。记下返回的 `path`，并确认 `quickCheck` 为 `ok`。

```sh
python -B src/cli.py backup --keep 0
```

将 `SNAPSHOT_PATH` 替换成该 `path` 指向的快照目录，内含 `manifest.json`。仅在 `verified` 为 `true` 时继续。

```sh
python -B src/cli.py backup-restore --snapshot "SNAPSHOT_PATH" --verify-only
```

**4. 重建并复核。** 脚本在同一事务中重建全文索引、补齐缺失的项目索引，保留原文、状态和使用计数。其他写入可能等待，失败时事务回滚。

```sh
python -B scripts/rebuild_fts.py
python -B src/cli.py doctor
```

重建条数应与预检一致。`doctor` 应指向同一库，全文索引缺失和多余均为 0，项目索引告警消失。恢复写入前，用已知历史标识符的子词复查一条记录。可在同库 MCP 的 `recall` 中指定项目和 `record_usage=false`，避免增加计数。

**需要恢复时**，先停止所有使用该库的进程，保留当前副本。把上文校验命令中的 `--verify-only` 换成 `--dry-run` 预演，核对目标和快照后才换成 `--apply`。恢复会覆盖快照之后的变更。完成后重新执行 `doctor`，关闭临时终端。

## 升级与回滚

- **uvx 安装版升级**：运行 `uvx --refresh workspace-memory --help` 与 `uvx workspace-memory --version` 核对版本；若 Antigravity 原先使用旧版托管 Hook，重跑 `uvx workspace-memory setup antigravity` 即可自动升级并保留手工改动。
- **常驻 HTTP 服务升级**：更新包或代码后重启 `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`，调用 `GET http://127.0.0.1:8765/healthz` 核对 `version` 与 `store_id`，再跑 `doctor --plain`。
- **回滚**：先停写进程，恢复配套版本的代码、数据库快照与配置，重启后验证 `doctor --plain`。
