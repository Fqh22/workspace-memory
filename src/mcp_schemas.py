"""MCP 工具声明清单与工具集档位（纯声明层，零内部模块依赖）。"""
from __future__ import annotations

import os
from typing import Any

SERVER_NAME = "workspace-memory"
SERVER_VERSION = "1.3.0"
DEFAULT_PROTOCOL = "2025-06-18"

SERVER_INSTRUCTIONS = (
    "跨平台工作区记忆与多 Agent 协作交接服务。开场、准备动手改文件前及中断恢复时，"
    "调用 handoff_pack(project, worktree?) 核对交接新鲜度红绿灯与在途声明；"
    "准备修改核心代码前可调 work_claim 打卡防撞车；"
    "交付收尾时调 checkpoint_put 写入已确认状态（附 expected_revision、worktree、actor 与 claim_id）。"
    "如遇版本冲突，请重读看板并合并保留对方刚提交的 validation / done 条目后再提交。"
)

LITE_TOOL_NAMES = frozenset({"handoff_pack", "checkpoint_put", "remember", "recall", "doctor"})

CORE_TOOL_NAMES = frozenset({
    "handoff_pack",
    "handoff_get",
    "handoff_put",
    "checkpoint_get",
    "checkpoint_put",
    "work_claim",
    "work_release",
    "recall",
    "remember",
    "memory_update",
    "memory_recent",
    "memory_stats",
    "doctor",
})

HANDOFF_REVISION_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "已有托管看板时必填，使用刚读到的 expected_revision",
}


def resolve_tool_profile(transport: str) -> str:
    """按传输模式或环境变量决定工具集档位：HTTP 默认 core，stdio 默认 full。"""
    raw = (os.environ.get("DSH_RAG_TOOL_PROFILE") or "").strip().lower()
    if raw in ("lite", "core", "full"):
        return raw
    return "core" if transport == "http" else "full"


def visible_tools(profile: str, tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    source = TOOLS if tools is None else tools
    if profile == "lite":
        return [t for t in source if t.get("name") in LITE_TOOL_NAMES]
    if profile == "core":
        return [t for t in source if t.get("name") in CORE_TOOL_NAMES]
    return source


TOOLS: list[dict[str, Any]] = [
    {
        "name": "recall",
        "description": (
            "从项目记忆库检索历史信息（关键词 + 语义混合检索）。"
            "用户提到\"之前/上次/以前那个\"或需要跨会话的上下文时主动调用。"
            "提供 query、path 或 ids。默认检索当前项目的 active 记忆。HTTP 或无法识别项目时必须指定 project。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索语句，用自然语言或关键词（按 path 查时可留空）"},
                "project": {"type": "string", "description": "项目名，省略时使用 stdio 启动目录所属项目"},
                "all_projects": {"type": "boolean", "description": "仅在明确需要跨项目检索时开启，不能与 project 同传"},
                "path": {"type": "string", "description": "可选：按代码文件或目录路径精准召回绑定的决策与踩坑"},
                "ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "可选：按记忆 id 列表精确批量读取并校验生效状态",
                },
                "limit": {"type": "integer", "description": "返回条数，默认 8，最大 50"},
                "kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "限定类型：handoff/decision/fact/todo/session 等",
                },
                "include_superseded": {
                    "type": "boolean",
                    "description": "是否包含已失效的旧记录，默认 false",
                },
            },
        },
    },
    {
        "name": "pages_search",
        "description": (
            "在长文档（页面层）里做段落级检索。记忆库里的 recall 适合「事实/结论」，"
            "要查文档里的具体段落、命令、步骤时用这个。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要查的内容，自然语言"},
                "project": {"type": "string", "description": "限定项目；省略表示不限"},
                "limit": {"type": "integer", "description": "返回几段，默认 3"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "pages_index",
        "description": (
            "长文档的目录：标题 + 摘要 + 是否过期。想知道某个项目有哪些文档、"
            "每篇讲什么时用；比把全文读进来便宜得多。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "限定项目；省略表示不限"},
                "limit": {"type": "integer", "description": "最多几篇，默认 40"},
            },
        },
    },
    {
        "name": "remember",
        "description": (
            "把一条值得跨会话保留的信息写入项目记忆库。"
            "适合：已确认的决策、踩过的坑、环境事实、进行中的计划。"
            "不适合：临时调试细节、一次性命令输出。内容相同会自动去重。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名，与 Projects 下的目录名对齐"},
                "kind": {
                    "type": "string",
                    "description": "类型：decision（决策）/ fact（事实）/ todo（待办）/ pitfall（坑）",
                },
                "title": {"type": "string", "description": "一句话标题"},
                "content": {"type": "string", "description": "正文，写清背景、结论、影响"},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：绑定代码文件或目录通配符（如 src/store.py、app_core/*），后续按路径精准召回",
                },
                "replace_paths": {
                    "type": "boolean",
                    "description": "仅在确认要重绑同项目、同类型、同标题和正文的生效记忆时设为 true，paths 传入完整的新列表",
                },
                "supersedes_id": {
                    "type": "integer",
                    "description": "可选：若新决策替代某条旧记忆，传入旧记忆 id 将其自动标为 superseded",
                },
            },
            "required": ["project", "kind", "title", "content"],
        },
    },
    {
        "name": "handoff_get",
        "description": "读取指定项目的交接卡（当前状态、关键决策、下一步）。新会话开局应优先调用。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string", "description": "项目名"}},
            "required": ["project"],
        },
    },
    {
        "name": "handoff_put",
        "description": "写入/更新项目交接卡（会覆盖该项目的旧交接卡）。建议在会话收尾时调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名"},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
                "content": {
                    "type": "string",
                    "description": "交接卡正文，建议含：当前进展 / 关键决策 / 下一步 / 已知问题",
                },
                "session_id": {"type": "string", "description": "可选，来源会话 id"},
            },
            "required": ["project", "content"],
        },
    },
    {
        "name": "memory_update",
        "description": (
            "修改一条已存在的记忆（按 id）。用于纠正过时或写错的内容——"
            "比「新增一条再把旧的标记失效」更干净，也不会留下两条互相矛盾的记录。"
            "不传的字段保持不变。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "记忆 id（recall / memory_recent 会返回）"},
                "title": {"type": "string", "description": "新标题，省略则不改"},
                "content": {"type": "string", "description": "新正文，省略则不改"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_recent",
        "description": "列出最近写入的记忆，用于快速确认记忆库里有什么。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "限定项目；省略表示全部"},
                "limit": {"type": "integer", "description": "条数，默认 20"},
            },
        },
    },
    {
        "name": "memory_stats",
        "description": "查看记忆库统计：记忆条数、向量条数、项目数。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "archive_sessions",
        "description": (
            "扫描 DSH 会话归档，把尚未入库的历史会话抽取成摘要写入记忆库。"
            "用于补录或定期归档。可指定项目过滤。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "仅归档指定项目；省略表示全部"},
                "limit": {"type": "integer", "description": "本次最多处理多少个会话，默认 10"},
            },
        },
    },
    {
        "name": "handoff_pack",
        "description": (
            "取项目上下文包：基线 + 长期事实 + 当前状态 + 下一步，按固定顺序渲染。"
            "**新会话开场优先用它**，而不是 handoff_get——包的分层顺序是为前缀缓存优化的"
            "（稳定内容在前，易变内容在后）。输出末尾附读取提示，不参与缓存前缀。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名（省略时可传 worktree 自动识别）"},
                "budget_tokens": {"type": "integer", "description": "预算 token，默认 3000"},
                "with_meta": {
                    "type": "boolean",
                    "description": "是否在事实里带 id/类型（默认关闭，保持字节稳定）",
                },
                "worktree": {
                    "type": "string",
                    "description": "可选：调用方当前工作目录/工作树绝对路径，用于自动识别项目与多工作树红绿灯比对",
                },
            },
        },
    },
    {
        "name": "checkpoint_put",
        "description": (
            "写入/合并项目的结构化状态（目标、下一步、验收结果、现场文件和会话事件）。"
            "会自动重渲染交接卡。baseline 字段是**稳定基线**（技术栈/目录/红线），"
            "只在真的变化时才改——它是跨会话复用缓存前缀的地基。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名"},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
                "baseline": {"type": "string", "description": "项目基线（稳定，少改）"},
                "goal": {"type": "string", "description": "当前目标"},
                "done": {"type": "array", "items": {"type": "string"}, "description": "已完成"},
                "doing": {"type": "array", "items": {"type": "string"}, "description": "进行中"},
                "next": {"type": "array", "items": {"type": "string"}, "description": "下一步"},
                "validation": {"type": "array", "items": {"type": "string"}, "description": "已执行的检查和结果"},
                "open_questions": {
                    "type": "array", "items": {"type": "string"}, "description": "未决问题",
                },
                "files": {
                    "type": "array",
                    "description": "现场文件：[{path, why}]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "why": {"type": "string"},
                        },
                        "additionalProperties": True,
                    },
                },
                "session_id": {"type": "string"},
                "worktree": {"type": "string", "description": "可选：当前工作树绝对路径，用于自动识别项目与锚定现场快照"},
                "actor": {"type": "string", "description": "可选：写入者标识（如 codex / antigravity / grok）"},
                "claim_id": {"type": "string", "description": "可选：发布 synced 后自动释放的在途声明 ID"},
                "append": {
                    "type": "boolean",
                    "description": "增量追加模式（默认 false）：为 true 时将传入的 done/validation/next/files 等列表去重追加到现有条目后，不覆盖另一位 Agent 的成果",
                },
                "source_refs": {
                    "type": "array",
                    "description": "从会话原文核对过的事件指针",
                    "items": {
                        "type": "object",
                        "properties": {"session_id": {"type": "string"}, "seq": {"type": "integer", "minimum": 0}},
                        "required": ["session_id", "seq"],
                    },
                },
            },
            "required": [],
        },
    },
    {
        "name": "work_claim",
        "description": (
            "多 Agent 协作开工打卡：声明自己正在处理项目的哪块工作，避免与其他 Agent 撞车。"
            "默认 2 小时后自动过期，收尾时传 claim_id 给 checkpoint_put 可自动撤卡。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名（省略时可传 worktree 自动识别）"},
                "actor": {"type": "string", "description": "代理标识（如 codex / antigravity / grok / workbuddy）"},
                "focus": {"type": "string", "description": "简短说明正在做什么"},
                "files": {"type": "array", "items": {"type": "string"}, "description": "预计涉及的文件或模块"},
                "worktree": {"type": "string", "description": "可选：当前工作树绝对路径"},
                "ttl_minutes": {"type": "integer", "description": "有效期（分钟），默认 120"},
            },
            "required": ["actor", "focus"],
        },
    },
    {
        "name": "work_release",
        "description": "主动撤销一条或多条在途工作声明（按 claim_id，或按 project + actor）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "claim_id": {"type": "string", "description": "要释放的声明 ID"},
                "project": {"type": "string", "description": "可选：按项目释放"},
                "actor": {"type": "string", "description": "可选：配合 project 按代理释放"},
            },
        },
    },
    {
        "name": "checkpoint_get",
        "description": "读项目的结构化状态（checkpoint 原始字段，不是渲染后的卡）。",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "cache_stats",
        "description": (
            "统计 DSH 会话的上下文缓存命中率与压缩事件（解析 ~/.dsh/sessions 里的 usage）。"
            "想知道「缓存到底有没有变好」时用这个，别猜。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "限定项目；省略=全部"},
                "limit": {"type": "integer", "description": "最近多少个会话，默认 20"},
            },
        },
    },
    {
        "name": "doctor",
        "description": (
            "体检：结构版本、FTS/向量一致性、会话日志能否解析、孤儿项目、草稿积压。"
            "升级 DSH 或迁移库之后跑一次——格式漂移不会报错，只会静默少记。"
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cleanup",
        "description": (
            "列出（并可选执行）低价值信息的清理计划：过期会话摘要、多余的失效交接卡、"
            "没人确认的草稿。默认只出计划；执行是软删除（status=archived），可以 restore。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "apply": {"type": "boolean", "description": "真的执行（默认 false，只出计划）"},
            },
        },
    },
    {
        "name": "checkpoint_promote",
        "description": (
            "把归档自动生成的状态草稿并入生效 checkpoint。"
            "会话收尾没写状态时，草稿里有目标/已完成/改过的文件，先看一眼再采纳。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
            },
            "required": ["project"],
        },
    },
]
