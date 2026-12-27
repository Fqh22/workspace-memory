"""MCP prompts/* and resources/* protocol handlers."""
from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any, Callable

import envcfg
import projects as projects_mod
from mcp_handoff_tools import _t

RESOURCE_URI_PREFIX = "workspace-memory://projects/"
RESOURCE_KINDS = ("handoff", "pack", "decisions")


def _default_stdio_project(get_runtime: Callable[[], dict[str, Any]]) -> str:
    if get_runtime().get("transport") != "stdio":
        return ""
    cwd = Path.cwd().resolve()
    project = projects_mod.project_from_cwd(str(cwd))
    root = projects_mod.project_dir(project) if project else None
    if root is not None:
        root = root.resolve()
    git = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
    if git is not None:
        git = git.resolve()
    if not root or (git and git != root and git.is_relative_to(root)):
        return ""
    return project or ""


def _text_of(result: dict[str, Any]) -> str:
    return "\n".join(
        c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"
    )


def make_protocol_handlers(
    *,
    get_store: Callable[[], Any],
    get_runtime: Callable[[], dict[str, Any]],
    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
    fmt_memory_fn: Callable[[Any], str],
) -> dict[str, Callable[..., Any]]:
    """Build MCP prompts/* and resources/* handlers reusing existing tool logic."""

    def prompts_get(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if name not in ("resume", "handoff", "remember-rule"):
            raise KeyError(name)
        args = arguments or {}
        zh = envcfg.lang() == "zh"
        project = str(args.get("project") or "").strip() or _default_stdio_project(get_runtime)

        if name == "resume":
            raw_budget = args.get("budget_tokens")
            try:
                budget = max(100, min(10000, int(raw_budget))) if raw_budget not in (None, "") else 1000
            except (TypeError, ValueError):
                budget = 1000
            pack_text = ""
            if project:
                try:
                    res = handlers["handoff_pack"]({"project": project, "budget_tokens": budget})
                    if not res.get("isError"):
                        pack_text = _text_of(res)
                except Exception:  # noqa: BLE001
                    pack_text = ""
            target = project or _t("<current project>", "<当前项目>")
            if zh:
                body = (
                    f"请续接项目「{target}」的工作。\n"
                    "1. 核对当前项目名、在途声明和 `expected_revision`。\n"
                    "2. 如果新鲜度为 stale 或 unknown，先核对 `git status` / `git diff` 再采信旧结论。\n"
                    "3. 以当前请求为准。核实现场与授权范围，阶段和 `next` 只描述上次状态，不构成新授权。"
                )
                if pack_text:
                    body += f"\n\n---\n\n{pack_text}"
                else:
                    body += "\n\n（请先调用 `handoff_pack` 读取最新交接包。）"
                desc = "从当前工作区交接包续接任务并核对 Git 新鲜度"
            else:
                body = (
                    f"Resume work for project '{target}'.\n"
                    "1. Confirm the project name, active claims, and `expected_revision`.\n"
                    "2. If freshness is stale or unknown, check `git status` / `git diff` before trusting prior claims.\n"
                    "3. Follow the current request and verify scope. Stage and `next` are history, never new permission."
                )
                if pack_text:
                    body += f"\n\n---\n\n{pack_text}"
                else:
                    body += "\n\n(Call `handoff_pack` first to load the latest context pack.)"
                desc = "Resume work from the current workspace handoff and verify Git freshness."
            return {
                "description": desc,
                "messages": [{"role": "user", "content": {"type": "text", "text": body}}],
            }

        if name == "handoff":
            actor = str(args.get("actor") or "").strip()
            cur_rev = ""
            if project:
                try:
                    _, cur_rev = get_store().published_handoff(project)
                except Exception:  # noqa: BLE001
                    cur_rev = ""
            target = project or _t("<current project>", "<当前项目>")
            actor_note = (
                (f"，`actor=\"{actor}\"`" if zh else f', `actor="{actor}"`')
                if actor
                else ""
            )
            rev_note = (
                (f"（当前检测到的 `expected_revision={cur_rev}`）" if zh else f" (detected `expected_revision={cur_rev}`)")
                if cur_rev
                else ""
            )
            if zh:
                body = (
                    f"请为项目「{target}」发布交接检查点{rev_note}。\n"
                    "1. 先调用 `handoff_pack` 确认最新状态与 `expected_revision`。\n"
                    f"2. 使用 `checkpoint_put`（携带 `expected_revision`{actor_note}）保留已有成果，"
                    "注明目标和阶段 stage、已验证结果及阻塞。下一步只作建议。\n"
                    "3. 报告 `HANDOFF.md` 是否已同步；若遇版本冲突，保留另一位 Agent 的 `done` / `validation` 条目后重试。"
                )
                desc = "在切换 Agent 或结束会话前发布已验证的 HANDOFF.md 检查点"
            else:
                body = (
                    f"Publish a verified checkpoint for project '{target}'{rev_note}.\n"
                    "1. Call `handoff_pack` first to read the latest state and `expected_revision`.\n"
                    f"2. Call `checkpoint_put` (passing `expected_revision`{actor_note}) to preserve existing work, "
                    "record goal, stage, verified results, blockers and a proposed next step.\n"
                    "3. Report whether `HANDOFF.md` synced; on revision conflict, preserve the peer's `done` / `validation` items and retry."
                )
                desc = "Publish a verified checkpoint to HANDOFF.md before switching agents or ending the session."
            return {
                "description": desc,
                "messages": [{"role": "user", "content": {"type": "text", "text": body}}],
            }

        target = project or _t("<current project>", "<当前项目>")
        path_arg = str(args.get("path") or "").strip()
        topic_arg = str(args.get("topic") or "").strip()
        if zh:
            details = []
            if path_arg:
                details.append(f"路径：`paths=[\"{path_arg}\"]`")
            if topic_arg:
                details.append(f"主题：{topic_arg}")
            extra = ("\n" + "；".join(details) + "。") if details else ""
            body = (
                f"请为项目「{target}」记录一条持久的、绑定文件路径的决策或踩坑提醒。{extra}\n"
                "调用 `remember(project=..., kind=\"decision\"|\"pitfall\", title=..., content=..., paths=[...], supersedes_id=...)`。\n"
                "先 recall 查重。只保存项目现场难以还原的依据、条件和防坑经验。用户明确约束才用 guardrail，临时进度留在交接。替代旧规则请传入 `supersedes_id`。"
            )
            desc = "保存一条绑定文件路径的持久决策或防坑提醒"
        else:
            details = []
            if path_arg:
                details.append(f'Path: `paths=["{path_arg}"]`')
            if topic_arg:
                details.append(f"Topic: {topic_arg}")
            extra = ("\n" + "; ".join(details) + ".") if details else ""
            body = (
                f"Save a durable, path-scoped decision or pitfall for project '{target}'.{extra}\n"
                'Call `remember(project=..., kind="decision"|"pitfall", title=..., content=..., paths=[...], supersedes_id=...)`.\n'
                "Check recall first. Keep non-obvious evidence and limits. Reserve guardrail for explicit constraints; "
                "pass `supersedes_id` when replacing an obsolete rule."
            )
            desc = "Save a durable path-scoped decision or pitfall so future edits automatically surface it."
        return {
            "description": desc,
            "messages": [{"role": "user", "content": {"type": "text", "text": body}}],
        }

    def resources_list() -> list[dict[str, Any]]:
        seen: set[str] = set()
        projects: list[str] = []
        cur = _default_stdio_project(get_runtime)
        if cur:
            seen.add(cur)
            projects.append(cur)
        for p in get_store().projects():
            name = str(p.get("project") or "").strip()
            if name and name not in seen:
                seen.add(name)
                projects.append(name)
            if len(projects) >= 30:
                break
        items: list[dict[str, Any]] = []
        for proj in projects:
            enc = urllib.parse.quote(proj, safe="")
            for kind, title, desc in (
                ("handoff", f"{proj} HANDOFF.md", f"Published HANDOFF.md markdown for {proj}."),
                ("pack", f"{proj} Context Pack", f"Layered context pack with Git freshness and claims for {proj}."),
                ("decisions", f"{proj} Decisions & Pitfalls", f"Active path-scoped decisions and pitfalls for {proj}."),
            ):
                items.append({
                    "uri": f"{RESOURCE_URI_PREFIX}{enc}/{kind}",
                    "name": f"{proj}-{kind}",
                    "title": title,
                    "description": desc,
                    "mimeType": "text/markdown",
                })
        return items

    def resources_read(uri: str) -> dict[str, Any]:
        if not isinstance(uri, str) or not uri.startswith(RESOURCE_URI_PREFIX):
            raise ValueError("Invalid resource URI; expected workspace-memory://projects/{project}/{kind}.")
        rest = uri[len(RESOURCE_URI_PREFIX):]
        parts = rest.split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError("Invalid resource URI; expected workspace-memory://projects/{project}/{kind}.")
        project = urllib.parse.unquote(parts[0]).strip()
        kind = parts[1].strip()
        if not project or kind not in RESOURCE_KINDS:
            raise LookupError(f"Resource not found: {uri}")
        store = get_store()
        if kind == "handoff":
            published, _ = store.published_handoff(project)
            if published is not None:
                text = published
            else:
                m = store.get_handoff(project)
                if m:
                    text = f"# {project}\n\n{m.content}"
                else:
                    text = _t(
                        f"# {project}\n\nNo handoff published yet.",
                        f"# {project}\n\n尚未发布交接卡。",
                    )
        elif kind == "pack":
            res = handlers["handoff_pack"]({"project": project})
            text = _text_of(res)
        else:
            records = store.recent_by_kinds(project, ("decision", "pitfall"), limit=50)
            if not records:
                text = _t(
                    f"# {project} Decisions & Pitfalls\n\nNo active decisions or pitfalls recorded yet.",
                    f"# {project} 决策与踩坑\n\n暂无生效中的决策或踩坑记录。",
                )
            else:
                heading = _t(f"# {project} Decisions & Pitfalls\n\n", f"# {project} 决策与踩坑\n\n")
                text = heading + "\n".join(fmt_memory_fn(m) for m in records)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/markdown",
                    "text": text,
                }
            ]
        }

    return {
        "prompts_get": prompts_get,
        "resources_list": resources_list,
        "resources_read": resources_read,
    }
