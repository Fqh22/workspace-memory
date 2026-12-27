"""MCP tool handlers decoupled from the JSON-RPC transport layer."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import envcfg
import mcp_protocol as _mcp_protocol
import projects as projects_mod
from mcp_handoff_tools import (  # noqa: F401 (re-exported public helpers)
    _resolve_project_checked,
    _t,
    err,
    make_handoff_handlers,
    ok,
    orphan_project_hint,
    publish_result,
    resolve_project_arg,
    resolve_worktree_dir,
    tracked_files_from_cp,
)

RESOURCE_URI_PREFIX = _mcp_protocol.RESOURCE_URI_PREFIX
RESOURCE_KINDS = _mcp_protocol.RESOURCE_KINDS
_default_stdio_project = _mcp_protocol._default_stdio_project
_text_of = _mcp_protocol._text_of


def fmt_memory(m: Any) -> str:
    bind = ""
    meta = getattr(m, "meta", None)
    if isinstance(meta, dict):
        history = meta.get("resolution_history")
        if isinstance(history, list) and history and isinstance(history[-1], dict):
            last = history[-1]
            bind += f" | resolution: {last.get('action')} @ {last.get('at')} | {last.get('evidence')}"
        if meta.get("paths"):
            bind += f" | paths: {', '.join(str(x) for x in meta['paths'])}"
        if meta.get("source_commit"):
            bind += f" | commit: {str(meta['source_commit'])[:7]}"
        exp_raw = meta.get("expires_at") or meta.get("review_by")
        if isinstance(exp_raw, str) and exp_raw.strip():
            from datetime import datetime as _dt

            exp_s = exp_raw.strip()[:10]
            flag = ""
            try:
                if _dt.strptime(exp_s, "%Y-%m-%d").date() < _dt.now().astimezone().date():
                    flag = " (expired)"
            except ValueError:
                pass
            bind += f" | expires: {exp_s}{flag}"
        if isinstance(meta.get("revisit_when"), str) and meta["revisit_when"].strip():
            bind += f" | revisit: {meta['revisit_when'].strip()[:120]}"
        if meta.get("scope") == "workspace":
            bind += " | scope: workspace"
        if meta.get("priority") == "guardrail":
            bind += " | priority: guardrail"
    meta_line = (
        f"- 类型: {m.kind} | 状态: {m.status} | 时间: {m.created_at} | id: {m.id}{bind}\n"
        if envcfg.lang() == "zh"
        else f"- kind: {m.kind} | status: {m.status} | time: {m.created_at} | id: {m.id}{bind}\n"
    )
    return f"### [{m.project}] {m.title}\n{meta_line}{m.content}\n"


def make_handlers(
    *,
    get_store: Callable[[], Any],
    get_runtime: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """Build tool-name -> handler map with injected runtime getters."""

    def tool_recall(args: dict[str, Any]) -> dict[str, Any]:
        project = (args.get("project") or "").strip() or None
        if args.get("all_projects") is True:
            if project:
                return err(_t(
                    "Choose either project or all_projects=true, not both.",
                    "请在 project 和 all_projects 中选择一项。",
                ))
        elif not project:
            if get_runtime().get("transport") == "stdio":
                cwd = Path.cwd().resolve()
                project = projects_mod.project_from_cwd(str(cwd))
                root = projects_mod.project_dir(project) if project else None
                git = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
                if not root or (git and git != root and git.is_relative_to(root)):
                    project = None
            if not project:
                return err(_t(
                    "Unable to determine project; pass project explicitly or set all_projects=true for cross-project search.",
                    "无法确定当前项目，请传 project。跨项目检索需显式设置 all_projects=true。",
                ))
        raw_ids = args.get("ids")
        if isinstance(raw_ids, list) and raw_ids:
            clean_ids = [
                int(x) for x in raw_ids if isinstance(x, int) and not isinstance(x, bool) and x > 0
            ][:50]
            if not clean_ids:
                return err(_t("ids must be a list of positive integers.", "ids 必须是正整数数组"))
            ms = get_store().get_memories_by_ids(
                project,
                clean_ids,
                active_only=not bool(args.get("include_superseded")),
                include_workspace=bool(args.get("include_workspace")),
            )
            if ms and args.get("record_usage") is not False:
                get_store()._touch_usage([m.id for m in ms])
            if not ms:
                return ok(_t("No matching active memories found.", "未检索到匹配的生效记忆。"))
            head = _t(
                f"Found {len(ms)} matching memories (ids={clean_ids}):\n\n",
                f"检索到 {len(ms)} 条相关记忆（ids={clean_ids}）：\n\n",
            )
            return ok(head + "\n".join(fmt_memory(m) for m in ms))
        q = (args.get("query") or "").strip()
        target_path = (args.get("path") or "").strip() or None
        if not q and not target_path:
            return err(_t("query and path cannot both be empty.", "query 与 path 不能同时为空"))
        ms = get_store().recall(
            q,
            project=project,
            limit=int(args.get("limit") or 8),
            kinds=args.get("kinds") or None,
            include_superseded=bool(args.get("include_superseded")),
            path=target_path,
            record_usage=args.get("record_usage") is not False,
            include_workspace=bool(args.get("include_workspace")),
            workspace_path=(args.get("workspace_path") or "").strip() or None,
        )
        label = f"query={q}" if q else ""
        if target_path:
            label = f"{label}, path={target_path}" if label else f"path={target_path}"
        if not ms:
            return ok(_t(
                f"No memories found matching '{label}'.",
                f"未检索到与「{label}」相关的记忆。",
            ))
        head = _t(
            f"Found {len(ms)} matching memories ({label}):\n\n",
            f"检索到 {len(ms)} 条相关记忆（{label}）：\n\n",
        )
        return ok(head + "\n".join(fmt_memory(m) for m in ms))

    def tool_remember(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        default_proj = "未归类" if envcfg.lang() == "zh" else "uncategorized"
        scope_arg = (args.get("scope") or "").strip().lower()
        if scope_arg and scope_arg not in ("project", "workspace"):
            return err(_t("scope must be 'project' or 'workspace'.", "scope 只能是 project 或 workspace"))
        prio_arg = (args.get("priority") or "").strip().lower()
        if prio_arg and prio_arg not in ("normal", "guardrail"):
            return err(_t("priority must be 'normal' or 'guardrail'.", "priority 只能是 normal 或 guardrail"))
        raw_proj = (args.get("project") or "").strip()
        if scope_arg == "workspace" and raw_proj not in ("工作区", "workspace"):
            project = "工作区" if envcfg.lang() == "zh" else "workspace"
        else:
            project = raw_proj or default_proj
        raw_paths = args.get("paths")
        replace_paths = args.get("replace_paths") is True
        if replace_paths and (not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= 12
                              or any(not isinstance(p, str) or not p.strip() for p in raw_paths)):
            return err(_t(
                "replace_paths requires a complete paths list of 1 to 12 project-relative paths.",
                "重绑需要提供完整的 paths 列表，包含 1 至 12 个项目相对路径。",
            ))
        clean_paths = (
            [str(p).strip() for p in raw_paths if str(p).strip()][:12]
            if isinstance(raw_paths, list) else []
        )
        meta: dict[str, Any] = {}
        if clean_paths:
            meta["paths"] = clean_paths
        if scope_arg:
            meta["scope"] = scope_arg
        if prio_arg:
            meta["priority"] = prio_arg
        revisit_when = str(args.get("revisit_when") or "").strip()
        if revisit_when:
            meta["revisit_when"] = revisit_when[:240]
        raw_exp = args.get("expires_at")
        if raw_exp is None:
            raw_exp = args.get("review_by")
        if raw_exp is not None and str(raw_exp).strip() != "":
            from store import _parse_expiry_date

            try:
                meta["expires_at"] = _parse_expiry_date(str(raw_exp))
            except ValueError as exc:
                return err(str(exc))
        raw_sup = args.get("supersedes_id")
        sup_id = (
            int(raw_sup)
            if (isinstance(raw_sup, int) and not isinstance(raw_sup, bool))
            or (isinstance(raw_sup, str) and raw_sup.isdigit())
            else None
        )
        mid, created = store.remember(
            project=project,
            kind=args.get("kind") or "fact",
            title=args.get("title") or "",
            content=args.get("content") or "",
            meta=meta or None,
            supersedes_id=sup_id,
            replace_paths=replace_paths,
        )
        hint = orphan_project_hint(project)
        if not created:
            existing = store.get_memory(mid)
            bound = existing.meta.get("paths", []) if existing else []
            if replace_paths:
                return ok(_t(
                    f"Updated path bindings for memory id={mid} ({', '.join(bound)}).{hint}",
                    f"已更新记忆 id={mid} 的路径绑定（{', '.join(bound)}）。{hint}",
                ))
            if existing and existing.status != "active":
                return ok(_t(
                    f"Identical content already exists (id={mid}, status={existing.status}); not reactivated.{hint}",
                    f"相同内容已存在（id={mid}，状态 {existing.status}），未重新启用。{hint}",
                ))
            note = ""
            if clean_paths and clean_paths != bound:
                note = _t(
                    " Paths unchanged. Pass the complete paths list with replace_paths=true to rebind.",
                    "路径未改变。确认替换时请提供完整的 paths 并设置 replace_paths=true。",
                )
            return ok(_t(
                f"Identical content already exists (id={mid}).{note}{hint}",
                f"已存在相同内容（id={mid}）。{note}{hint}",
            ))
        path_note = _t(
            f" (paths: {', '.join(clean_paths)})" if clean_paths else "",
            f"（已绑定路径：{', '.join(clean_paths)}）" if clean_paths else "",
        )
        return ok(_t(
            f"Saved memory id={mid} (local search){path_note}.{hint}",
            f"已写入记忆 id={mid}（本地检索）{path_note}。{hint}",
        ))

    def tool_memory_recent(args: dict[str, Any]) -> dict[str, Any]:
        ms = get_store().recent(args.get("project") or None, int(args.get("limit") or 20))
        if not ms:
            return ok(_t("Memory database is empty.", "记忆库为空。"))
        head = _t(f"Recent {len(ms)} memories:\n\n", f"最近 {len(ms)} 条记忆：\n\n")
        return ok(head + "\n".join(fmt_memory(m) for m in ms))

    def tool_memory_update(args: dict[str, Any]) -> dict[str, Any]:
        try:
            mid = int(args.get("id") or 0)
        except (TypeError, ValueError):
            return err(_t("id must be an integer.", "id 必须是整数"))
        if not mid:
            return err(_t("id is required.", "id 必填"))
        title = args.get("title")
        content = args.get("content")
        if "resolution" in args or "evidence" in args:
            if set(args) - {"project", "id", "resolution", "evidence"} or type(args.get("id")) is not int:
                return err("Use a separate resolution request with project and integer id.")
            success, message = get_store().resolve_pitfall(
                args.get("project"), mid, args.get("resolution"), args.get("evidence")
            )
            return ok(f"id={mid}: {message}") if success else err(message)
        exp_arg = args.get("expires_at") if "expires_at" in args else args.get("review_by")
        fb_arg = args.get("feedback")
        if title is None and content is None and exp_arg is None and fb_arg is None:
            return err(_t(
                "Provide at least one of title, content, expires_at, or feedback.",
                "title、content、expires_at、feedback 至少要给一个",
            ))
        ok_flag, msg = get_store().update_memory(
            mid, title, content, expires_at=exp_arg, feedback=fb_arg,
        )
        if not ok_flag:
            return err(msg)
        return ok(f"id={mid}: {msg}")

    def tool_memory_stats(_: dict[str, Any]) -> dict[str, Any]:
        rt = get_runtime()
        s = get_store().stats()
        if envcfg.lang() == "zh":
            lines = [
                f"记忆总数: {s['total']}",
                f"生效中: {s['active']}",
                f"项目数: {s['projects']}",
                f"会话台账: {s.get('sessions', 0)}",
                "按类型: " + ("，".join(f"{k}={v}" for k, v in (s.get("kinds") or {}).items()) or "（空）"),
                f"数据库: {rt['db_path']}",
                f"结构版本: v{(s.get('schema') or {}).get('version', '?')}"
                + ("（有迁移备份表 _v4_*）" if (s.get("schema") or {}).get("leftovers") else ""),
                "检索模式: 本地 FTS5 + 路径匹配",
            ]
        else:
            lines = [
                f"Total memories: {s['total']}",
                f"Active: {s['active']}",
                f"Projects: {s['projects']}",
                f"Sessions: {s.get('sessions', 0)}",
                "By kind: " + (", ".join(f"{k}={v}" for k, v in (s.get("kinds") or {}).items()) or "(empty)"),
                f"Database: {rt['db_path']}",
                f"Schema version: v{(s.get('schema') or {}).get('version', '?')}"
                + (" (legacy _v4_* backup tables present)" if (s.get("schema") or {}).get("leftovers") else ""),
                "Retrieval: local FTS5 + path matching",
            ]
        return ok("\n".join(lines))

    def tool_doctor(_: dict[str, Any]) -> dict[str, Any]:
        import doctor

        rep = doctor.run(get_store())
        return ok(doctor.format_report(rep))

    def tool_cleanup(args: dict[str, Any]) -> dict[str, Any]:
        import cleanup

        store = get_store()
        plan = cleanup.plan(store)
        text = cleanup.format_plan(plan)
        if not args.get("apply"):
            return ok(text + _t(
                "\n\n(Dry-run plan only. Call cleanup again with apply=true to soft-archive.)",
                "\n\n（只出了计划。要执行就再调一次 cleanup，apply=true）",
            ))
        done = cleanup.apply(store, plan)
        return ok(text + _t(
            f"\n\nArchived {done['archived']} item(s), dropped {done['draftsDropped']} draft(s) "
            f"(backup: {done['backup']}). Use restore to recover.",
            f"\n\n已归档 {done['archived']} 条、作废草稿 {done['draftsDropped']} 份"
            f"（备份：{done['backup']}）。用 restore id 可以恢复。",
        ))

    out = make_handoff_handlers(
        get_store=get_store,
        get_runtime=get_runtime,
        log_fn=log_fn,
    )
    out.update({
        "recall": tool_recall,
        "remember": tool_remember,
        "memory_recent": tool_memory_recent,
        "memory_update": tool_memory_update,
        "memory_stats": tool_memory_stats,
        "doctor": tool_doctor,
        "cleanup": tool_cleanup,
    })
    return out


def make_protocol_handlers(
    *,
    get_store: Callable[[], Any],
    get_runtime: Callable[[], dict[str, Any]],
    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
) -> dict[str, Callable[..., Any]]:
    """Build MCP prompts/* and resources/* handlers reusing existing tool logic."""
    return _mcp_protocol.make_protocol_handlers(
        get_store=get_store,
        get_runtime=get_runtime,
        handlers=handlers,
        fmt_memory_fn=fmt_memory,
    )
