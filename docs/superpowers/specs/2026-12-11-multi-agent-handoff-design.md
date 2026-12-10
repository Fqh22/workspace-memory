# dsh-rag 多 Agent 协作与交接升级设计

- **日期**：2026-12-11
- **状态**：待确认
- **目标读者**：项目维护者与后续实施者

## 1. 背景与目标

当前工作区已从单客户端 DSH 演进为以 **Paseo 编排 Antigravity (Gemini) / Codex (GPT) / Grok** 为主力、偶尔使用 **DSH** 与 **WorkBuddy** 的多客户端协作模式；项目形态也扩展到非顶层子目录（如 `_drafts/network-proxy`、`art-studio/video/gardenia-greenfield`）及并行 Git worktree。

### 核心痛点
1. 同一个项目同时交给多个 Agent（如 GPT 与 Gemini）时，交接更新不及时，后来者基于过时看板做无用功或重复工作。
2. 缺乏客观机制判断某个交接版本是否仍然“新鲜”，以及在多 worktree 并行时容易出现“假绿灯”。
3. 交接板长期迭代可能越写越长，拖慢上下文并稀释当前重点。
4. 现有服务只扫描工作区顶层目录，导致真实在用的子目录项目无法对应 `HANDOFF.md`。

### 目标（Goals）
1. **客观新鲜度红绿灯**：每次读取交接时，对照项目真实工作区现场给出明确状态（🟢 一致 / 🔴 已过期并附精炼变动摘要 / ⚪ 无法比对）。
2. **轻量多 Agent 联动**：提供可选的“开工在途声明（打卡牌）”与冲突合并提示，减少多 Agent 撞车与收尾互相覆盖。
3. **防膨胀与上下文净减负**：写入侧限制托管看板快照条目数与长度；红绿灯与打卡牌固定追加在响应尾部并严格限重；HTTP 通用模式隐藏 DSH 专属旧工具，整体上下文不增反减。
4. **全客户端低摩擦兼容**：Antigravity / Codex / Grok / WorkBuddy 共享精简 HTTP MCP 服务；DSH 继续通过 stdio 保留完整旧工具，全客户端共用同一份 SQLite 与 `HANDOFF.md` 文件锁。
5. **非顶层项目纳管**：支持显式登记项目路径映射，使 `_drafts/*`、子作品目录等能正规对应各自看板与现场检测。

### 非目标（Non-Goals）
- 不推倒重写整个 `dsh-rag` 服务（保留已验证的文件锁、revision 冲突校验、手工看板保护与预算裁剪）。
- 不做后台爬虫监听各客户端私有聊天日志，也不自建独立网页总控台（由 Paseo 承担编排界面）。
- 不在本次升级中自动批量删除历史孤儿项目数据（单独列清单处理，避免误删有用历史）。
- 不自动篡改手工看板（如 `art-studio/HANDOFF.md`），仅在超长时给出轻提醒。

### 反目标（Anti-Goals）
- **绝不给出“假绿灯”**：工作树不一致、非 Git 目录不可比对、或已发布文件版本与记录指纹不匹配时，必须诚实标示 `unknown`（⚪ 无法比对），而非绿色。
- **绝不破坏提示缓存前缀**：红绿灯与打卡牌不得插在 `build_pack` 稳定正文前部，也不得动态挤占正文预算。
- **绝不破坏 DSH 旧入口**：偶尔使用 DSH 时，其原有工具与面板必须继续正常工作。

---

## 2. 方案对比与选型

| 方案 | 核心做法 | 取舍与结论 |
| --- | --- | --- |
| **方案一：原地渐进升级协作层（选定）** | 在现有 `workspace-memory` 服务上新增项目路径映射、现场指纹红绿灯、轻量在途声明、写入防膨胀护栏，并按传输模式分流工具集。 | **选定**。沿用成熟的文件锁、手工看板保护与离线 Markdown 兼容；零客户端重装成本；吸收 Codex 独立审阅意见后可直击“多 worktree 假绿灯、漏打卡、收尾覆盖”等真坑。 |
| 方案二：方案一 + 自动补交接草稿 | 检测到滞后后自动按 Git diff 生成待确认草稿。 | 暂缓。自动草稿缺少决策意图且增加草稿清理负担；先用红绿灯里的精炼变动摘要覆盖 80% 收益，后续可平滑追加。 |
| 方案三：另起炉灶重做轻量新服务 | 抛弃 `dsh-rag`，新建纯多 Agent 协作 MCP。 | 放弃。需重验并发发布、手工改卡、失败恢复等易错逻辑，过渡期双写同一 `HANDOFF.md` 风险高。 |

---

## 3. 核心设计

### 3.1 项目路径映射与工作树解析（`src/projects.py`）
- 新增可选注册表文件 `data/project-registry.json`（与 `project-aliases.json` 同目录），格式：
  ```json
  {
    "network-proxy": "_drafts/network-proxy",
    "gardenia-greenfield": "art-studio/video/gardenia-greenfield"
  }
  ```
- 路径可以是相对 `PROJECTS_ROOT` 的路径或绝对路径，必须通过 `resolve()` 真实路径与允许根目录校验（拒绝符号链接逃逸，兼容显式登记的非顶层目录）。
- `project_from_cwd(cwd)` 改为**最长已登记路径优先匹配**，再回退到顶层目录匹配。
- **共享看板位置 vs 调用方工作树分离**：
  - 共享看板（`HANDOFF.md`）始终锚定在已登记项目的主目录（保证跨 worktree 唯一真相源）；
  - `handoff_pack`、`checkpoint_put`、`work_claim` 新增可选参数 `worktree`（调用方当前工作目录路径，默认为项目主目录），用于在并行 Git worktree 场景下准确识别“调用方所在现场”。

### 3.2 现场指纹与“过期红绿灯”（新增 `src/freshness.py`）
- **绑定已发布版本（而非仅绑库记录）**：
  - 新增 SQLite 表（schema v6 → v7，纯加法迁移，迁移前自动备份）：
    - `handoff_snapshots(project, revision, worktree, branch, head_commit, dirty_digest, tracked_files_json, captured_at, actor)`
    - `work_claims(claim_id, project, actor, worktree, focus, files_json, created_at, updated_at, expires_at, status)`
  - 仅当 `checkpoint_put` / `handoff_put` 发布结果为 `synced` 时，将采集到的现场指纹绑定到本次产出的精确 `revision`（已发布文件 SHA-256）。发布失败或手工改卡导致 `revision` 变化时，不会错误复用旧指纹。
- **现场采集规则（防自触发、防超时）**：
  - 严格排除看板自身（`HANDOFF.md`）及常见生成物/锁文件；所有外部 `git` 命令设硬超时（如 2 秒）。
  - **Git 仓库**：记录当前 `worktree` 规范路径、分支名、`HEAD` commit hash、以及工作区脏文件列表（对任务 `files` 关注的少量脏文件额外计算内容短哈希，防止“同一文件改两次看不出变化”）。
  - **非 Git 目录**：仅记录一级及关键子路径文件数与最新 mtime 摘要，标记为弱信号（`weak_fs`）。
- **读取时三态判定（`fresh` / `stale` / `unknown`）**：
  - 🟢 `fresh`（一致）：当前 `revision` 存在对应快照、且与调用方当前 `worktree` 属于同一可比较现场、`HEAD` 未前进且脏文件摘要一致。
  - 🔴 `stale`（已过期）：
    - 同一提交历史上 `HEAD` 领先于快照（报告“落后 N 个提交”+ 最多前 5 条 commit 标题），或
    - 出现新增/变化的脏文件（报告“新增/变化 M 个文件”+ 最多前 5 个路径，优先显示与当前任务 `files` 重合的文件）。
  - ⚪ `unknown`（无法比对）：
    - 缺少匹配当前 `revision` 的快照（如老看板或人工编辑过 `HANDOFF.md`）；
    - 调用方 `worktree` 与上次发布 `worktree` 不同且提交历史分叉/未合入；
    - 非 Git 目录仅检测到弱信号变动或 `git` 超时/不可访问。
  - 永远不给假绿灯。

### 3.3 轻量多 Agent 打卡牌（`work_claim` / `work_release`）
- 新增两个轻量 MCP 工具：
  - `work_claim(project, actor, focus, files?, worktree?, ttl_minutes?)`：声明某个 Agent（如 `codex`、`antigravity`、`grok`、`workbuddy`）正在处理某块工作，默认 `ttl_minutes=120`（2 小时自动过期），返回 `claim_id`。
  - `work_release(claim_id?, project?, actor?)`：主动撤卡。
- **自动释放规则**：`checkpoint_put` 新增可选参数 `claim_id` 与 `actor`；**仅当发布结果为 `synced` 且本次调用显式携带有效 `claim_id` 时**自动释放该条声明（不靠隐式 `session_id` 猜测，避免误撤他人打卡）。
- **语义边界**：打卡列表为空只表示“无人声明”，TTL 到期自动不展示，绝不代表“文件可放心覆盖”。
- **冲突合并增强**：当 `checkpoint_put` 触发 `conflict` 时，错误与结构化结果中明确返回当前已发布看板的 `expected_revision` 及需重点核对合并的字段提示（特别是 `validation` 与 `done`），避免后写方重读后整段覆盖前一方刚提交的验收结果。

### 3.4 防膨胀护栏与缓存前缀保护（`src/card.py`、`src/store.py`）
- **写入侧硬上限（只留当下快照）**：
  - `checkpoint_put` 对合并后的托管快照执行条目上限控制（默认：`done <= 6`、`next <= 5`、`validation <= 5`、`doing <= 4`、`files <= 10`、`open_questions <= 5`；总渲染正文软上限约 2200 字符）。
  - 超限时优先保住 `goal`、`next`、`validation`，在 `done` / `files` 尾部裁剪旧条目，并在返回值中显式提示被精简的字段（历史版本仍保留在 SQLite `superseded` 交接记录中可查）。
- **手工看板发胖提醒**：
  - 读取手工看板（如 `art-studio/HANDOFF.md`）时，若正文超过 4000 字符（约 2500 token），在响应尾部附一行轻提醒，不修改原文件。
- **固定尾部预算（保护提示缓存）**：
  - 红绿灯与打卡牌统一追加在 `handoff_pack` 的**响应尾部**（与现有 `expected_revision` 同区），不改动 `build_pack` 前缀正文，也不挤占正文 `budget_tokens`。
  - 正常态（🟢 且无活跃打卡）严格仅占 **1 行**；异常态（🔴/⚪ 或有活跃打卡）最多列出 5 条关键变动与 3 条活跃声明，严格限重。

### 3.5 多客户端工具集分流（`src/server.py`）
- 新增工具档位 `DSH_RAG_TOOL_PROFILE`（支持 `core` / `full`）：
  - **HTTP 模式默认 `core`**（服务 Antigravity / Codex / Grok / WorkBuddy）：暴露 13 个通用协作与记忆核心工具（`handoff_pack`、`handoff_get`、`handoff_put`、`checkpoint_get`、`checkpoint_put`、`work_claim`、`work_release`、`recall`、`remember`、`memory_update`、`memory_recent`、`memory_stats`、`doctor`），隐藏 DSH 专属或低频重工具（`archive_sessions`、`cache_stats`、`checkpoint_promote`、`pages_index`、`pages_search`、`cleanup`）。
  - **stdio 模式默认 `full`**（服务 DSH）：保留全部工具（含新增 `work_claim` / `work_release`），保证偶尔使用 DSH 时完全不断裂。
  - `tools/list` 与 `tools/call` 共用同一过滤集合，禁用工具明确返回未启用错误。
- 更新 MCP `initialize.instructions` 与工作区 `AGENTS.md` 中的协作习惯：建议在**准备动手改文件前**与**中断恢复干活时**复核一次 `handoff_pack`，形成真正的多 Agent 触发闭环。

---

## 4. 验收标准

1. **隔离单元与集成自测全绿**：覆盖路径映射（`_drafts/*`、子目录）、Git 三态红绿灯（含排除 `HANDOFF.md` 自触发、跨 worktree 返回 `unknown`）、非 Git 弱信号、打卡 TTL 与显式 `claim_id` 释放、写入防膨胀截断、以及 `core` vs `full` 工具集分流。
2. **上下文净减负实测**：对比升级前后 HTTP 模式 `tools/list` schema 字节数，以及正常态 `handoff_pack` 完整响应长度，确认净减负且前缀哈希稳定。
3. **双 Agent 真实接力验收**：在隔离测试仓库用两个 Git worktree 模拟 Antigravity + Codex 协作——一方提交发布后另一方恢复能看到准确状态提示，双方先后收尾均保留各自验收，模拟发布失败时旧快照与活跃打卡保持一致。
4. **DSH 兼容核对**：stdio 模式 `tools/list` 仍包含 `archive_sessions`、`cache_stats` 等全部旧工具，无破坏性回归。

## 5. 留给实施者的自主决定项
- `handoff_snapshots` 与 `work_claims` 的具体索引与 SQL 清理策略（如旧快照只保留最近 20 条/项目）。
- 仓库根目录遗留测试文件（`dshrag-http-*`、`dshrag_test.db` 等）与 `src/*.bak-20261106` 的清理时机（实施前或收尾时征求用户确认后再删，不混入功能提交）。
