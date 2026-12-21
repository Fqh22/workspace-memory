# 上下文包格式

`src/card.py` 负责组装 `handoff_pack` 返回的正文。排版按**稳定度从高到低**分层，便于客户端在多轮会话中复用稳定的提示前缀。

## 段序与数据来源

| 顺序 | 段 | 内容与来源 |
| --- | --- | --- |
| 0 | `baseline` | 已发布托管 `HANDOFF.md` 中的稳定基线（缺失看板时取 SQLite） |
| 1 | `facts` | 开启项目归属开关时，按 ID 升序输出 active 的 `decision`/`pitfall`/`fact`/`todo`（默认关闭以防跨项目污染） |
| 2 | `card` | 项目根已发布 `HANDOFF.md` 正文（缺失时回退 SQLite 交接记录） |
| 3 | `next` | 无交接卡时，取当前 checkpoint 的下一步列表 |

空段自动省略。手工维护的 `HANDOFF.md` 直接按正文读取；传 `with_meta=true` 时事实标题旁附带记忆 ID。

## 预算裁剪与确定性哈希

- **估算口径**：默认预算 `3000` token（`resume` 与 Hook 开场默认 `1000` token），按内容实际 CJK 占比自适应估算（中文约 `1.6` 字符 / token，英文与代码约 `4.0` 字符 / token）。
- **语言开关**：默认英文（`en`），设 `WORKSPACE_MEMORY_LANG=zh` 输出中文标题与新鲜度提示。
- **裁剪优先级**：超预算时先按条目边界移除最早的 `facts`，再视情况裁剪过长 `baseline`，优先保住当前目标、下一步与验收结果（完整正文随时可用 `handoff_get` 读取）。
- **确定性输出**：相同输入逐字节输出一致，`version` 为正文 SHA-256 前 8 位。

## 响应尾部元数据

`handoff_pack` 在正文末尾追加版本摘要、新鲜度红绿灯、在途打卡（`work_claims`）与 `expected_revision`（项目根 `HANDOFF.md` 原文件完整 SHA-256，首次发布为 `missing`）。

在 `SessionStart` 注入模型上下文时，Hook 会自动剥离运行进程诊断行（如 `server pid=...`），保留新鲜度红绿灯、`expected_revision` 与交接正文。写入状态时的并发规则见 [看板版本与发布结果](tools.md#看板版本与发布结果)。
