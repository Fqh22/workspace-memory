# 上下文包格式

`src/card.py` 负责组装 `handoff_pack` 返回的正文。排版按**稳定度从高到低**分层，便于客户端在多轮会话中复用稳定的提示前缀。

## 段序与数据来源

| 顺序 | 段 | 内容与来源 |
| --- | --- | --- |
| 0 | `baseline` | 已发布托管 `HANDOFF.md` 中的稳定基线（缺失看板时取 SQLite） |
| 1 | `facts` | 默认 `auto` 要求绝对工作目录匹配已登记项目或工作区顶层 Git 项目，含关联工作树。只选显式保存、归属非推断、未绑定路径的有效项目决策和踩坑记录。`on` 也包含普通事实和待办，`off` 禁用。 |
| 2 | `card` | 项目根已发布 `HANDOFF.md` 正文（缺失时回退 SQLite 交接记录） |
| 3 | `next` | 无交接卡时，取当前 checkpoint 的下一步列表 |

空段自动省略。手工维护的 `HANDOFF.md` 直接按正文读取；传 `with_meta=true` 时事实标题旁附带记忆 ID。

## 预算裁剪与确定性哈希

- **估算口径**：默认预算 `1000` token（`resume` 与 Hook 开场默认 `1000` token），按内容实际 CJK 占比自适应估算（中文约 `1.6` 字符 / token，英文与代码约 `4.0` 字符 / token）。
- **语言开关**：默认英文（`en`），设 `WORKSPACE_MEMORY_LANG=zh` 输出中文标题与新鲜度提示。
- **裁剪优先级**：CLI 可用 `pack --worktree <绝对目录>`。过期、复审逾期或日期无效的记录不进事实段。预算不足时优先保留护栏与决策、踩坑经验，同级优先较新条目，跳过放不下的整条记录，最终按 ID 升序显示。长看板下为这几类记录预留包头后预算的 20%（最多 160 估算 token），再裁剪过长的基线与看板，优先保住当前目标、下一步与验收结果（完整正文随时可用 `handoff_get` 读取）。
- 预算按中文与其他字符的估算成本相加，包含定向摘录。预算小于固定包头时仍保留包头。MCP 和 Hook 在正文外附加的版本、现场诊断和提示另计。
- `guardrailsTotal`、`guardrailsShown`、`guardrailsOmitted` 分别统计符合当前注入策略的强约束总数、事实段展示数与省略数。超出候选上限（默认 40 条）的强约束也计入省略。路径专属规则不进入自动开场。用 `preview` 查看 MCP 和 SessionStart 两个入口的覆盖情况。
- **确定性输出**：相同输入逐字节输出一致，`version` 为正文 SHA-256 前 8 位。

## 响应尾部元数据

`handoff_pack` 在正文末尾追加版本摘要、新鲜度红绿灯、在途打卡（`work_claims`）、`expected_revision`（项目根 `HANDOFF.md` 原文件完整 SHA-256，首次发布为 `missing`），以及当预算截断强约束时附带的按需提示（`guardrailsOmitted > 0`）。

在 `SessionStart` 注入模型上下文时，Hook 会自动剥离运行进程诊断行（如 `server pid=...`），保留新鲜度红绿灯、`expected_revision`、强约束省略提示与交接正文。写入状态时的并发规则见 [看板版本与发布结果](tools.md#看板版本与发布结果)。

### 写入与接手

同一目标与阶段一起提交。例如 `goal="讨论迁移"` 和 `stage="discussion"`，阶段以目标前缀保存。可选阶段为 discussion、decided、authorized、completed。记录授权时写明当时范围。核实当前请求再行动。进展、阻塞和未确认假设留在交接里。

写长期记忆前先用 `recall(record_usage=false)` 查重，保存难从代码恢复的依据、反例和适用条件。明确约束用 `priority=guardrail`，普通经验用 normal。长记录可提供不超过 240 字符的 `summary` 和 `revisit_when`。相同标题和正文不会自动覆盖元数据，核实替代关系后用新正文和 supersedes_id。交接附带的 pin 只写当前项目，索引从 1 开始，失败项见 skipped_pins。

有看板时，已核实目录的 auto 启动包在预算不超过 1000 时优先保留项目约束，只选最新一条符合条件的普通决策或踩坑。普通记录超过 160 估算 token 或总预算五分之一时留给检索。预算仍可能裁剪条目。指定更大预算恢复原筛选范围。需要历史时传 query，长记录放不下时按返回 ID 用 recall 取原文。
