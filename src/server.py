"""dsh-rag MCP server（stdio，newline-delimited JSON-RPC 2.0）。

为什么不装官方 Python SDK：
- DSH 的客户端用 @modelcontextprotocol/client 2.2.0（2026-07-28 协议）；
- 这里只用到 tools 能力，协议面很小，手写反而能精确控制版本回声，
  也不会因为 SDK 与客户端版本漂移而连不上。

铁律：stdout 只能输出协议 JSON，任何日志走 stderr。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import paths
import projects as projects_mod
from store import DB_PATH, Store

SERVER_NAME = "workspace-memory"
SERVER_VERSION = "0.9.1"
DEFAULT_PROTOCOL = "2025-06-18"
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
ACTIVE_TOOL_PROFILE = "full"


def resolve_tool_profile(transport: str) -> str:
    """按传输模式或环境变量决定工具集档位：HTTP 默认 core，stdio 默认 full。"""
    raw = (os.environ.get("DSH_RAG_TOOL_PROFILE") or "").strip().lower()
    if raw in ("core", "full"):
        return raw
    return "core" if transport == "http" else "full"


def _visible_tools() -> list[dict[str, Any]]:
    if ACTIVE_TOOL_PROFILE == "core":
        return [t for t in TOOLS if t.get("name") in CORE_TOOL_NAMES]
    return TOOLS


def _resolve_worktree_dir(project: str, worktree: str | None) -> Path | None:
    if worktree and isinstance(worktree, str) and worktree.strip():
        p = Path(worktree.strip())
        if p.is_absolute() and p.is_dir():
            try:
                return p.resolve(strict=True)
            except (OSError, RuntimeError):
                return None
    return projects_mod.project_dir(project)


def _resolve_project_arg(args: dict[str, Any]) -> str:
    """优先取显式 project；未传时尝试按 worktree 目录自动反推已登记/顶层项目名。"""
    project = (args.get("project") or "").strip()
    if project:
        return project
    wt = (args.get("worktree") or "").strip()
    if wt:
        detected = projects_mod.project_from_cwd(wt)
        if detected:
            return detected
    return ""


def _tracked_files_from_cp(cp_meta: dict[str, Any] | None) -> list[str]:
    if not isinstance(cp_meta, dict):
        return []
    out: list[str] = []
    for item in (cp_meta.get("files") or []):
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
            out.append(item["path"].strip())
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out
HANDOFF_REVISION_SCHEMA = {
    "type": "string",
    "description": "已有托管看板时必填，使用刚读到的 expected_revision",
}


def _code_rev() -> str:
    """这个进程启动时磁盘上是哪个 commit。

    为什么每个返回体都要带：改完代码 ≠ 在跑。stdio MCP 进程不会热重载，
    只改磁盘、不换血，旧进程会一直服务。带 commit 之后，「没换血」会自己露出来，
    不用再去比对进程启动时间。
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(Path(__file__).resolve().parent.parent),
             "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=3,
        )
        return (out.stdout or "").strip() or "?"
    except Exception:  # noqa: BLE001
        return "?"


def _src_digest() -> str:
    """`src/` 的内容摘要——判「进程加载的代码」是否等于「磁盘上的代码」。

    `codeRev`（git HEAD）代表不了这件事：启动时工作区若有未提交改动，
    进程加载的是 HEAD + 改动，而 codeRev 只报 HEAD；commit 间 diff 也会
    因此判成「等价」，把没换血的情况盖住。

    覆盖 src/ 下**所有文件**（不只 .py），只排除缓存与备份
    （__pycache__ / *.pyc / *.bak*）：它们不被进程加载，纳入只会制造噪声。

    与 scripts/session_census.py::_src_digest 必须逐字同口径——
    改一处必须同时改另一处，否则两边摘要永远不相等。
    """
    def _digestable(p: Path) -> bool:
        return not (
            "__pycache__" in p.parts
            or p.suffix == ".pyc"
            or ".bak" in p.name
        )

    try:
        root = Path(__file__).resolve().parent
        if not root.is_dir():
            return "?"
        h = hashlib.sha256()
        files = sorted(p for p in root.rglob("*") if p.is_file() and _digestable(p))
        for p in files:
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
        return h.hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return "?"


CODE_REV = _code_rev()
SRC_DIGEST = _src_digest()
SERVER_PID = os.getpid()
SERVER_STARTED = int(time.time())

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")

store: Store | None = None

_LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "mcp.log"


def log(msg: str) -> None:
    print(f"[dsh-rag] {msg}", file=sys.stderr, flush=True)
    # 同时落盘：桌面端拿不到子进程 stderr，出问题时只能靠这个文件判断有没有被拉起
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{ts}  {msg}\n")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------- tool schemas
TOOLS: list[dict[str, Any]] = [
    {
        "name": "recall",
        "description": (
            "从项目记忆库检索历史信息（关键词 + 语义混合检索）。"
            "用户提到\"之前/上次/以前那个\"或需要跨会话的上下文时主动调用。"
            "默认只返回当前项目、状态为 active 的记忆。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索语句，用自然语言或关键词"},
                "project": {"type": "string", "description": "限定项目名；省略表示不限项目"},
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
            "required": ["query"],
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
]


# --------------------------------------------------------------- formatters
def _fmt_memory(m: Any) -> str:
    return (
        f"### [{m.project}] {m.title}\n"
        f"- 类型: {m.kind} | 状态: {m.status} | 时间: {m.created_at} | id: {m.id}\n"
        f"{m.content}\n"
    )


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


# --------------------------------------------------------------- tool impls
def tool_recall(args: dict[str, Any]) -> dict[str, Any]:
    q = (args.get("query") or "").strip()
    if not q:
        return _err("query 不能为空")
    ms = store.recall(  # type: ignore[union-attr]
        q,
        project=args.get("project") or None,
        limit=int(args.get("limit") or 8),
        kinds=args.get("kinds") or None,
        include_superseded=bool(args.get("include_superseded")),
    )
    if not ms:
        return _ok(f"未检索到与「{q}」相关的记忆。")
    head = f"检索到 {len(ms)} 条相关记忆（query={q}）：\n\n"
    return _ok(head + "\n".join(_fmt_memory(m) for m in ms))


def tool_remember(args: dict[str, Any]) -> dict[str, Any]:
    mid, created = store.remember(  # type: ignore[union-attr]
        project=args.get("project") or "未归类",
        kind=args.get("kind") or "fact",
        title=args.get("title") or "",
        content=args.get("content") or "",
    )
    if not created:
        return _ok(f"已存在相同内容，跳过写入（id={mid}）。")
    # 异步化没必要：单条向量化在 CPU 上是几十毫秒级
    try:
        import embed as embed_mod

        vecs = embed_mod.embed([f"{args.get('title','')}\n{args.get('content','')}"])
        if vecs:
            store.add_vector(mid, vecs[0], embed_mod.MODEL_NAME)  # type: ignore[union-attr]
            return _ok(f"已写入记忆 id={mid}（含向量）。")
        return _ok(f"已写入记忆 id={mid}（向量化不可用，仅关键词可检索：{embed_mod.error()}）。")
    except Exception as exc:  # noqa: BLE001
        # 不能只回一句「失败」就完事：踩过一例——服务是旧代码、库已升过级，
        # 插入 vectors 少了 updated_at，16 条记忆静默无向量，日志里什么都没有。
        log(f"向量化失败 mid={mid}: {type(exc).__name__}: {exc}\n{traceback.format_exc()}"
            "提示：若刚改过 store.py/schema.py，运行中的 MCP 服务仍是旧代码，需重启 DSH。")
        return _ok(f"已写入记忆 id={mid}（向量化失败：{exc}）。")


def tool_handoff_get(args: dict[str, Any]) -> dict[str, Any]:
    project = _resolve_project_arg(args)
    if not project:
        projects = [p["project"] for p in store.projects()]  # type: ignore[union-attr]
        return _err(f"缺少 project（也可传 worktree 自动识别）。已有项目：{', '.join(projects) or '（空）'}")
    published, revision = store.published_handoff(project)  # type: ignore[union-attr]
    if published is not None:
        return {
            **_ok(f"{published}\n\n交接版本（expected_revision）: {revision}"),
            "structuredContent": {"markdown": published, "revision": revision},
        }
    m = store.get_handoff(project)  # type: ignore[union-attr]
    if not m:
        return _ok(f"项目「{project}」还没有交接卡。")
    sess = store.latest_session(store.normalize_project(project))  # type: ignore[union-attr]
    hint = store._resume_hint(project, sess)  # type: ignore[union-attr]
    tail = f"\n\n（更新时间 {m.created_at}，id {m.id}）"
    if hint.get("advice"):
        tail += f"\n（续接建议：{hint['advice']}）"
    return _ok(f"## 项目交接卡：{project}\n\n{m.content}{tail}")


def _publish_result(message: str, publication: dict[str, str]) -> dict[str, Any]:
    status = publication["status"]
    detail = publication["detail"]
    summary = {
        "synced": "看板已同步",
        "manual": "看板由人工维护，文件同步已跳过",
        "conflict": "看板版本已变更，请重新读取后再提交",
        "failed": "看板同步失败",
    }[status]
    result = _err if status in ("failed", "conflict") else _ok
    return {
        **result(f"{message}\n{summary}。{detail}"),
        "structuredContent": {"publication": publication},
    }


def tool_handoff_put(args: dict[str, Any]) -> dict[str, Any]:
    project = (args.get("project") or "").strip()
    content = (args.get("content") or "").strip()
    if not project or not content:
        return _err("project 与 content 都不能为空")
    publication: dict[str, str] = {}
    with store.handoff_update(project, args.get("expected_revision")) as (revision, _):  # type: ignore[union-attr]
        mid = store.put_handoff(  # type: ignore[union-attr]
            project, content, args.get("session_id"), expected_revision=revision, publication=publication,
        )
    if publication.get("status") == "synced":
        try:
            import freshness as freshness_mod

            _, new_rev = store.published_handoff(project)  # type: ignore[union-attr]
            target_dir = _resolve_worktree_dir(project, args.get("worktree"))
            if target_dir is not None and new_rev and new_rev != projects_mod.MISSING_REVISION:
                snap = freshness_mod.capture_snapshot(target_dir, actor=str(args.get("actor") or ""))
                store.save_snapshot(project, new_rev, snap)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            log("handoff_put 保存现场快照失败:\n" + traceback.format_exc())
    try:
        import embed as embed_mod

        vecs = embed_mod.embed([f"项目交接卡 {project}\n{content}"])
        if vecs:
            store.add_vector(mid, vecs[0], embed_mod.MODEL_NAME)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass
    return _publish_result(f"项目「{project}」交接记录已更新并入库（id={mid}）。", publication)


def tool_memory_recent(args: dict[str, Any]) -> dict[str, Any]:
    ms = store.recent(args.get("project") or None, int(args.get("limit") or 20))  # type: ignore[union-attr]
    if not ms:
        return _ok("记忆库为空。")
    return _ok(f"最近 {len(ms)} 条记忆：\n\n" + "\n".join(_fmt_memory(m) for m in ms))


def tool_memory_update(args: dict[str, Any]) -> dict[str, Any]:
    try:
        mid = int(args.get("id") or 0)
    except (TypeError, ValueError):
        return _err("id 必须是整数")
    if not mid:
        return _err("id 必填")
    title = args.get("title")
    content = args.get("content")
    if title is None and content is None:
        return _err("title 和 content 至少要给一个")
    ok, msg = store.update_memory(mid, title, content)  # type: ignore[union-attr]
    if not ok:
        return _err(msg)
    return _ok(f"id={mid}: {msg}")


def tool_memory_stats(_: dict[str, Any]) -> dict[str, Any]:
    s = store.stats()  # type: ignore[union-attr]
    import embed as embed_mod

    err = embed_mod.error()
    lines = [
        f"记忆总数: {s['total']}",
        f"生效中: {s['active']}",
        f"已向量化: {s['vectors']}",
        f"缺向量: {s.get('missing_vectors', 0)}"
        + ("（跑 scripts/backfill_vectors.py 补）" if s.get("missing_vectors") else ""),
        f"项目数: {s['projects']}",
        f"会话台账: {s.get('sessions', 0)}",
        "按类型: " + ("，".join(f"{k}={v}" for k, v in (s.get("kinds") or {}).items()) or "（空）"),
        f"数据库: {DB_PATH}",
        f"结构版本: v{(s.get('schema') or {}).get('version', '?')}"
        + ("（有迁移备份表 _v4_*）" if (s.get("schema") or {}).get("leftovers") else ""),
        f"向量模型: {embed_mod.MODEL_NAME}" + (f"（不可用: {err}）" if err else "（正常）"),
    ]
    return _ok("\n".join(lines))


def tool_archive_sessions(args: dict[str, Any]) -> dict[str, Any]:
    import archive

    return _ok(
        archive.run(
            store=store,
            project_filter=args.get("project") or None,
            limit=int(args.get("limit") or 10),
        )
    )


# ------------------------------------------------------------ v0.5 新增工具
TOOLS.extend([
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
])


def tool_handoff_pack(args: dict[str, Any]) -> dict[str, Any]:
    project = _resolve_project_arg(args)
    if not project:
        return _err("缺少 project（也可传 worktree 绝对路径自动识别）")
    try:
        budget = int(args.get("budget_tokens") or 3000)
    except (TypeError, ValueError):
        budget = 3000
    import card as card_mod

    pack = store.handoff_pack(  # type: ignore[union-attr]
        project, budget_tokens=budget, with_meta=bool(args.get("with_meta"))
    )
    # 元信息放**末尾**：它在 pack 之外，别去污染缓存前缀
    tail = ["", "---", f"（{card_mod.describe_pack_header(pack)}）"]
    # 运行态指纹：改完代码没换血时，这里会显示旧 commit / 旧摘要 / 旧 pid。
    tail.append(
        f"（server pid={SERVER_PID} · codeRev={CODE_REV} · srcDigest={SRC_DIGEST} · "
        f"startedAt={SERVER_STARTED} · "
        f"authority={'on' if pack.get('projectAuthority', True) else 'off'}）")
    if not pack.get("projectAuthority", True):
        # 闸门是自动的，但这句要让人/模型知道「没有 facts 是被拦掉的，不是没有记忆」——
        # 否则它会去 recall(project=...) 找补，而那正是会静默排除记忆的那条路。
        tail.append("（project 归属未校验：facts 段已被闸门拦下，不是没有记忆；"
                    "要查请直接读仓库根的 HANDOFF.md）")
    if pack.get("resume", {}).get("advice"):
        tail.append(f"（续接建议：{pack['resume']['advice']}）")
    if pack.get("handoffRevision"):
        tail.append(f"交接版本（expected_revision）: {pack['handoffRevision']}")
    if not pack["hasHandoff"] and not pack["checkpoint"]:
        tail.append("（这个项目还没有交接卡；先干活，收尾时用 checkpoint_put 写一份）")

    # 多 Agent 新鲜度红绿灯、在途打卡牌与手工白板发胖提醒（固定放尾部，不污染缓存前缀）
    try:
        import freshness as freshness_mod

        rev = pack.get("handoffRevision") or ""
        saved_snap = store.get_snapshot(project, rev) if rev and rev != projects_mod.MISSING_REVISION else None  # type: ignore[union-attr]
        target_dir = _resolve_worktree_dir(project, args.get("worktree"))
        tracked = _tracked_files_from_cp(pack.get("checkpoint"))
        fresh = freshness_mod.evaluate_freshness(saved_snap, target_dir, tracked_files=tracked)
        claims = store.active_claims(project, limit=3)  # type: ignore[union-attr]
        manual_chars = 0
        pub_text, _ = store.published_handoff(project)  # type: ignore[union-attr]
        if pub_text is not None and pub_text.split("\n", 1)[0].strip() != projects_mod.HANDOFF_MARKER:
            manual_chars = len(pub_text)
        tail.extend(freshness_mod.format_tail(
            fresh, claims,
            manual_bloat_chars=manual_chars,
            manual_warn_threshold=card_mod.MANUAL_CARD_WARN_CHARS,
        ))
    except Exception:  # noqa: BLE001
        log("handoff_pack 计算新鲜度失败:\n" + traceback.format_exc())

    body = pack["text"] + "\n".join(tail)
    # 落一份给 census 做**运行态**审计：它读的是这个进程真实组装的产物，
    # 不是「本地 import 新代码」的模拟结果。
    try:
        (Path(DB_PATH).parent / "last_pack.txt").write_text(body, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return _ok(body)


def tool_checkpoint_put(args: dict[str, Any]) -> dict[str, Any]:
    project = _resolve_project_arg(args)
    if not project:
        return _err("缺少 project（也可传 worktree 绝对路径自动识别）")
    patch: dict[str, Any] = {}
    for key in ("baseline", "goal", "done", "doing", "next", "open_questions", "files", "validation", "source_refs"):
        if key in args and args[key] is not None:
            patch[key] = args[key]
    if not patch:
        return _err("至少要提交一个结构化状态字段")

    publication: dict[str, str] = {}
    trim_report: list[str] = []
    with store.handoff_update(project, args.get("expected_revision")) as (revision, file_only):  # type: ignore[union-attr]
        mid, created, card_text = store.checkpoint_put(  # type: ignore[union-attr]
            project, patch, session_id=args.get("session_id"), expected_revision=revision,
            publication=publication, reset_fields=file_only, trim_report=trim_report,
            append=bool(args.get("append")),
        )
    released = 0
    if publication.get("status") == "synced":
        try:
            import freshness as freshness_mod

            _, new_rev = store.published_handoff(project)  # type: ignore[union-attr]
            target_dir = _resolve_worktree_dir(project, args.get("worktree"))
            if target_dir is not None and new_rev and new_rev != projects_mod.MISSING_REVISION:
                cp_obj = store.get_checkpoint(project)  # type: ignore[union-attr]
                tracked = _tracked_files_from_cp(cp_obj.meta if cp_obj else None)
                snap = freshness_mod.capture_snapshot(
                    target_dir, tracked_files=tracked, actor=str(args.get("actor") or ""),
                )
                store.save_snapshot(project, new_rev, snap)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            log("checkpoint_put 保存现场快照失败:\n" + traceback.format_exc())
        claim_id = str(args.get("claim_id") or "").strip()
        if claim_id:
            released = store.release_work(claim_id=claim_id)  # type: ignore[union-attr]

    extras: list[str] = []
    if trim_report:
        extras.append("已防膨胀精简：" + "、".join(trim_report))
    if released:
        extras.append(f"已自动释放打卡 {args.get('claim_id')}")
    extra_s = f"（{'；'.join(extras)}）" if extras else ""
    return _publish_result(
        f"项目「{project}」状态已{'新建' if created else '更新'}（checkpoint id={mid}），"
        f"交接卡已重渲染（{len(card_text)} 字）{extra_s}。", publication,
    )


def tool_work_claim(args: dict[str, Any]) -> dict[str, Any]:
    project = _resolve_project_arg(args)
    actor = (args.get("actor") or "").strip()
    focus = (args.get("focus") or "").strip()
    if not project or not actor or not focus:
        return _err("project（或可识别项目的 worktree）、actor、focus 均为必填")
    try:
        ttl = int(args.get("ttl_minutes") if args.get("ttl_minutes") is not None else 120)
    except (TypeError, ValueError):
        ttl = 120
    files = args.get("files") if isinstance(args.get("files"), list) else None
    claim = store.claim_work(  # type: ignore[union-attr]
        project, actor, focus, files=files, worktree=args.get("worktree"), ttl_minutes=ttl,
    )
    return {
        **_ok(
            f"已登记在途声明 {claim['claim_id']}：[{claim['actor']}] {claim['focus']} "
            f"（项目 {claim['project']}，有效期至 {claim['expires_at']}）"
        ),
        "structuredContent": {"claim": claim},
    }


def tool_work_release(args: dict[str, Any]) -> dict[str, Any]:
    n = store.release_work(  # type: ignore[union-attr]
        claim_id=args.get("claim_id"),
        project=args.get("project"),
        actor=args.get("actor"),
    )
    return {
        **_ok(f"已释放 {n} 条在途声明。"),
        "structuredContent": {"released": n},
    }


def tool_checkpoint_get(args: dict[str, Any]) -> dict[str, Any]:
    from card import source_ref_labels

    project = (args.get("project") or "").strip()
    if not project:
        return _err("缺少 project")
    cp = store.get_checkpoint(project)  # type: ignore[union-attr]
    draft = store.get_draft(project)  # type: ignore[union-attr]
    if not cp and not draft:
        return _ok(f"项目「{project}」没有结构化状态。用 checkpoint_put 写一份。")

    lines: list[str] = []
    if cp:
        lines = [f"## {project} 结构化状态（checkpoint id={cp.id}，更新于 {cp.updated_at}）"]
        meta = cp.meta
        if meta.get("baseline"):
            lines += ["", "### baseline（稳定）", str(meta["baseline"])]
        if meta.get("goal"):
            lines += ["", "### goal", str(meta["goal"])]
        for key in ("done", "doing", "next", "validation", "open_questions"):
            items = meta.get(key) or []
            if items:
                lines += ["", f"### {key}", "\n".join(f"- {x}" for x in items)]
        files = meta.get("files") or []
        if files:
            lines += ["", "### files"]
            for file in files:
                if isinstance(file, dict) and file.get("path"):
                    lines.append(f"- {file['path']}" + (f" —— {file['why']}" if file.get("why") else ""))
                elif isinstance(file, str) and file.strip():
                    lines.append(f"- {file}")
        refs = source_ref_labels(meta.get("source_refs") or [])
        if refs:
            lines += ["", "### source_refs", *(f"- {ref}" for ref in refs)]

    if draft:
        lines += ["", f"## 待确认草稿（id={draft.id}，来自归档，更新于 {draft.updated_at}）"]
        dm = draft.meta
        if dm.get("goal"):
            lines.append(f"- 目标：{dm['goal']}")
        for it in (dm.get("done") or [])[:3]:
            lines.append(f"- 做过：{it}")
        for it in (dm.get("files") or [])[:6]:
            if isinstance(it, dict) and it.get("path"):
                lines.append(f"- 碰过的文件：{it['path']}")
        lines += [f"- 来源：{ref}" for ref in source_ref_labels(dm.get("source_refs") or [])]
        lines += ["", "（确认无误就调 checkpoint_promote 采纳；不想要就丢弃）"]

    return _ok("\n".join(lines))


def tool_cache_stats(args: dict[str, Any]) -> dict[str, Any]:
    import insight

    project = args.get("project") or None
    limit = int(args.get("limit") or 20)

    def resolver(sid: str) -> str | None:
        for s in store.sessions(limit=500):  # type: ignore[union-attr]
            if s["session_id"] == sid:
                return s.get("project")
        return None

    rep = insight.report(limit=limit, project=project, resolver=resolver)
    relay = insight.relay_report(store, project=project)  # type: ignore[arg-type]
    if not rep["sessions"]:
        return _ok("没有可解析的会话日志。")
    return _ok(insight.format_report(rep) + "\n\n" + insight.format_relay(relay))


def tool_doctor(_: dict[str, Any]) -> dict[str, Any]:
    import doctor

    rep = doctor.run(store)  # type: ignore[arg-type]
    return _ok(doctor.format_report(rep))


def tool_cleanup(args: dict[str, Any]) -> dict[str, Any]:
    import cleanup

    plan = cleanup.plan(store)  # type: ignore[arg-type]
    text = cleanup.format_plan(plan)
    if not args.get("apply"):
        return _ok(text + "\n\n（只出了计划。要执行就再调一次 cleanup，apply=true）")
    done = cleanup.apply(store, plan)  # type: ignore[arg-type]
    return _ok(
        f"{text}\n\n已归档 {done['archived']} 条、作废草稿 {done['draftsDropped']} 份"
        f"（备份：{done['backup']}）。用 restore id 可以恢复。"
    )


def tool_checkpoint_promote(args: dict[str, Any]) -> dict[str, Any]:
    project = (args.get("project") or "").strip()
    if not project:
        return _err("缺少 project")
    publication: dict[str, str] = {}
    res = store.promote_draft(project, expected_revision=args.get("expected_revision"),  # type: ignore[union-attr]
                              publication=publication)
    if res is None:
        return _ok(f"项目「{project}」没有待确认的草稿。")
    message = f"草稿内容已写入 checkpoint #{res[0]}。"
    if publication["status"] in ("failed", "conflict"):
        message += "草稿仍待确认，可重新读取版本后重试。"
    return _publish_result(message, publication)


def tool_pages_search(args: dict[str, Any]) -> dict[str, Any]:
    """长文档里的块级检索（页面层）。记忆库查不到细节时用它。"""
    q = (args.get("query") or "").strip()
    if not q:
        return _err("query 不能为空")
    import pages as pages_mod

    # 同一连接会被 startup-archive 线程使用，读也要拿锁
    with store._lock:  # type: ignore[union-attr]
        pages_mod.ensure(store)      # 页面层按需装配
        conn = store._conn
        hits = pages_mod.search_chunks(conn, q, args.get("project") or None,
                                       int(args.get("limit") or 3))
    if not hits:
        return _ok(f"页面层里没检索到与「{q}」相关的段落。")
    lines = []
    for h in hits:
        flag = "（可能过时）" if h["stale"] else ""
        lines.append(f"【{h['title']}{flag}】score={h['score']}\n{h['text']}")
    return _ok("\n\n".join(lines))


def tool_pages_index(args: dict[str, Any]) -> dict[str, Any]:
    """长文档的目录：标题 + 摘要 + 是否过期。比全文便宜得多。"""
    import pages as pages_mod

    with store._lock:  # type: ignore[union-attr]
        pages_mod.ensure(store)      # 页面层按需装配
        conn = store._conn
        rows = pages_mod.index_list(conn, args.get("project") or None,
                                    int(args.get("limit") or 40))
    if not rows:
        return _ok("页面层还是空的（用 `cli.py pages --dir <目录> --project <项目>` 灌）。")
    return _ok(pages_mod.render_index(rows))


HANDLERS = {
    "recall": tool_recall,
    "pages_search": tool_pages_search,
    "pages_index": tool_pages_index,
    "remember": tool_remember,
    "handoff_get": tool_handoff_get,
    "handoff_put": tool_handoff_put,
    "handoff_pack": tool_handoff_pack,
    "checkpoint_put": tool_checkpoint_put,
    "checkpoint_get": tool_checkpoint_get,
    "checkpoint_promote": tool_checkpoint_promote,
    "work_claim": tool_work_claim,
    "work_release": tool_work_release,
    "memory_update": tool_memory_update,
    "memory_recent": tool_memory_recent,
    "memory_stats": tool_memory_stats,
    "cache_stats": tool_cache_stats,
    "doctor": tool_doctor,
    "cleanup": tool_cleanup,
    "archive_sessions": tool_archive_sessions,
}


# --------------------------------------------------------------- JSON-RPC
def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def dispatch(req: dict[str, Any]) -> dict[str, Any] | None:
    """处理一条 JSON-RPC 请求，返回响应对象；通知返回 None。

    传输层（stdio / HTTP）只负责读写，协议分派全在这里——两条通道共用同一份逻辑，
    否则迟早会出现「stdio 能跑、HTTP 少个分支」。
    """
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        client_version = params.get("protocolVersion") or DEFAULT_PROTOCOL
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": client_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "跨平台工作区记忆与多 Agent 协作交接服务。开场、准备动手改文件前及中断恢复时，"
                    "调用 handoff_pack(project, worktree?) 核对交接新鲜度红绿灯与在途声明；"
                    "准备修改核心代码前可调 work_claim 打卡防撞车；"
                    "交付收尾时调 checkpoint_put 写入已确认状态（附 expected_revision、worktree、actor 与 claim_id）。"
                    "如遇版本冲突，请重读看板并合并保留对方刚提交的 validation / done 条目后再提交。"
                ),
            },
        }

    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": _visible_tools()}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if ACTIVE_TOOL_PROFILE == "core" and name not in CORE_TOOL_NAMES:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"工具在当前模式({ACTIVE_TOOL_PROFILE})未启用: {name}"}}
        handler = HANDLERS.get(name)
        if handler is None:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"未知工具: {name}"}}
        try:
            result = handler(args)
        except projects_mod.HandoffConflict as exc:
            cur_rev = ""
            proj = str(args.get("project") or "").strip()
            if proj and store is not None:
                try:
                    _, cur_rev = store.published_handoff(proj)
                except Exception:  # noqa: BLE001
                    cur_rev = ""
            hint = (
                f"{exc}\n冲突合并提示：请先重读看板（当前 expected_revision={cur_rev or '请重读'}），"
                "务必合并保留另一位 Agent 刚写入的 validation / done 条目，不要整段覆盖后重试。"
            )
            result = {
                **_err(hint),
                "structuredContent": {
                    "publication": {"status": "conflict", "current_revision": cur_rev},
                    "merge_fields": ["validation", "done", "next", "files"],
                },
            }
        except Exception as exc:  # noqa: BLE001
            log(traceback.format_exc())
            result = _err(f"工具执行失败: {type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    # 未识别的方法：有 id 才回错误，通知类静默
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"未实现的方法: {method}"}}
    return None


def handle(req: dict[str, Any]) -> None:
    """stdio 通道：写回一行响应。"""
    resp = dispatch(req)
    if resp is not None:
        send(resp)


# --------------------------------------------------------------- HTTP 通道
def serve_http(host: str, port: int) -> None:
    """stateless HTTP：POST /mcp 收发 JSON-RPC，GET /healthz 探活。

    刻意**不做 SSE**：那需要会话管理与断线重连，先把「远程/多 host 能连上」这张
    门票拿到。传输层本身不鉴权，只提供回环绑定——要暴露到局域网请自己加反代。
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            log("http " + (fmt % args))

        def _json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            # Streamable HTTP MCP 客户端关闭会话时可能发 DELETE /mcp
            self._json(200, {"ok": True})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/healthz":
                self._json(200, {
                    "ok": True,
                    "server": SERVER_NAME,
                    "version": SERVER_VERSION,
                    "profile": ACTIVE_TOOL_PROFILE,
                    "db": str(DB_PATH),
                })
                return
            if self.path.rstrip("/") == "/mcp":
                self.send_response(405)
                self.send_header("Allow", "POST, DELETE, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.rstrip("/") not in ("/mcp", ""):
                self._json(404, {"ok": False, "error": "not found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(n) if n else b""
            try:
                req = json.loads(raw or b"null")
            except json.JSONDecodeError:
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "Parse error"}})
                return
            if not isinstance(req, (dict, list)):
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
                return
            if isinstance(req, list) and not all(isinstance(x, dict) for x in req):
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
                return
            try:
                if isinstance(req, list):
                    out = [r for r in (dispatch(x) for x in req) if r is not None]
                    if out:
                        self._json(200, out)
                    else:
                        self._accepted()
                else:
                    resp = dispatch(req)
                    if resp is None:
                        self._accepted()
                    else:
                        self._json(200, resp)
            except Exception as exc:  # noqa: BLE001
                log(traceback.format_exc())
                self._json(500, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32603, "message": str(exc)}})

        def _accepted(self) -> None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer((host, port), Handler)
    log(f"http ready on http://{host}:{port}/mcp")
    srv.serve_forever()


def _startup_archive() -> None:
    """启动时补一次会话归档。

    MCP server 在 DSH 启动时拉起，正好是「上一个会话已经结束」的时刻。
    这样不用装常驻守护也能保证记忆库不落后；失败只记日志，绝不影响工具服务。
    """
    import threading
    import time as _time

    def work() -> None:
        _time.sleep(8)  # 别和 DSH 启动抢 IO
        try:
            import archive

            state = paths.WATCH_STATE
            cutoff = None
            if state.is_file():
                try:
                    cutoff = float(json.loads(state.read_text(encoding="utf-8"))["archive_from"])
                except Exception:  # noqa: BLE001
                    cutoff = None
            msg = archive.run(store=store, limit=10, min_mtime=cutoff)
            log(f"startup archive: {msg}")
        except Exception:  # noqa: BLE001
            log("startup archive failed: " + traceback.format_exc().replace("\n", " | "))

    threading.Thread(target=work, name="dsh-rag-startup-archive", daemon=True).start()


def _warn_missing_vectors() -> None:
    """启动自检：有记忆没向量，语义检索会静默漏召回。只告警，不在这里补
    （补要联网调 embedding，会把启动拖慢；交给 scripts/backfill_vectors.py）。"""
    try:
        import embed as embed_mod

        miss = store.missing_vectors(embed_mod.MODEL_NAME)  # type: ignore[union-attr]
        if miss:
            log(
                f"警告：{len(miss)} 条生效记忆没有 {embed_mod.MODEL_NAME} 的向量，"
                "语义检索会漏召回；修复：.venv/Scripts/python.exe scripts/backfill_vectors.py"
            )
    except Exception:  # noqa: BLE001
        log("缺向量自检失败:\n" + traceback.format_exc())


def _http_addr(argv: list[str]) -> str | None:
    """只认 `--http host:port` / `--http=host:port`，其余参数忽略（stdio 模式不读参数）。"""
    for i, a in enumerate(argv):
        if a == "--http" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--http="):
            return a.split("=", 1)[1]
    return None


def main() -> None:
    global store, ACTIVE_TOOL_PROFILE
    import os

    log(f"process start pid={os.getpid()} cwd={os.getcwd()}")
    try:
        store = Store()
    except Exception as exc:  # noqa: BLE001
        log(f"Store 初始化失败: {exc}")
        raise
    log(f"ready, db={DB_PATH}")
    _warn_missing_vectors()
    # 默认关闭 DSH 启动自动归档（平台无关模式）；仅在显式设 DSH_RAG_STARTUP_ARCHIVE=1 时开启
    if (os.environ.get("DSH_RAG_STARTUP_ARCHIVE") or "0") == "1":
        _startup_archive()

    addr = _http_addr(sys.argv[1:])
    if addr:
        ACTIVE_TOOL_PROFILE = resolve_tool_profile("http")
        host, _, port_s = addr.rpartition(":")
        try:
            port = int(port_s)
        except ValueError:
            log(f"非法 --http 地址：{addr}（示例：--http 127.0.0.1:8765）")
            raise SystemExit(2)
        host = host or "127.0.0.1"
        if host not in ("127.0.0.1", "localhost", "::1"):
            log(f"警告：HTTP 绑定到非回环地址 {host}，传输层没有鉴权，建议自己套反向代理")
        serve_http(host, port)
        return

    ACTIVE_TOOL_PROFILE = resolve_tool_profile("stdio")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            log(f"非法 JSON: {line[:200]}")
            continue
        try:
            if isinstance(req, list):
                for r in req:
                    handle(r)
            else:
                if req.get("method") == "initialize":
                    log("received initialize")
                handle(req)
        except Exception:  # noqa: BLE001
            log(traceback.format_exc())
            # 任何工具调用抛异常都可能留下未提交的写事务，堵住其它进程；这里统一退掉。
            if store is not None:
                store.rollback()


if __name__ == "__main__":
    main()
