"""MCP 工具业务处理器（与 JSON-RPC 传输层解耦）。"""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Callable

import envcfg
import projects as projects_mod


def fmt_memory(m: Any) -> str:
    bind = ""
    meta = getattr(m, "meta", None)
    if isinstance(meta, dict):
        if meta.get("paths"):
            bind += f" | paths: {', '.join(str(x) for x in meta['paths'])}"
        if meta.get("source_commit"):
            bind += f" | commit: {str(meta['source_commit'])[:7]}"
    return (
        f"### [{m.project}] {m.title}\n"
        f"- 类型: {m.kind} | 状态: {m.status} | 时间: {m.created_at} | id: {m.id}{bind}\n"
        f"{m.content}\n"
    )


def orphan_project_hint(project: str) -> str:
    """若项目名不在工作区真实目录或 registry 中，给出温和提示防孤儿项目扩散。"""
    norm = projects_mod.normalize(project)
    if norm in projects_mod.RESERVED or projects_mod.project_dir(norm) is not None:
        return ""
    known = projects_mod.scan_dirs()
    if not known:
        return ""
    return f"\n（提示：项目名「{norm}」未在工作区登记；已知项目：{', '.join(known[:10])}）"


def ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def resolve_worktree_dir(project: str, worktree: str | None) -> Path | None:
    if worktree and isinstance(worktree, str) and worktree.strip():
        p = Path(worktree.strip())
        if p.is_absolute() and p.is_dir():
            try:
                return p.resolve(strict=True)
            except (OSError, RuntimeError):
                return None
    return projects_mod.project_dir(project)


def resolve_project_arg(args: dict[str, Any]) -> str:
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


def tracked_files_from_cp(cp_meta: dict[str, Any] | None) -> list[str]:
    if not isinstance(cp_meta, dict):
        return []
    out: list[str] = []
    for item in (cp_meta.get("files") or []):
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
            out.append(item["path"].strip())
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def publish_result(message: str, publication: dict[str, str]) -> dict[str, Any]:
    status = publication["status"]
    detail = publication["detail"]
    summary = {
        "synced": "看板已同步",
        "manual": "看板由人工维护，文件同步已跳过",
        "conflict": "看板版本已变更，请重新读取后再提交",
        "failed": "看板同步失败",
    }[status]
    result = err if status in ("failed", "conflict") else ok
    return {
        **result(f"{message}\n{summary}。{detail}"),
        "structuredContent": {"publication": publication},
    }


def make_handlers(
    *,
    get_store: Callable[[], Any],
    get_runtime: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """构建工具名 -> 处理函数映射表；通过 getter 注入状态，保持完全可测试与无循环依赖。"""

    def tool_recall(args: dict[str, Any]) -> dict[str, Any]:
        project = (args.get("project") or "").strip() or None
        if args.get("all_projects") is True:
            if project:
                return err("请在 project 和 all_projects 中选择一项。")
        elif not project:
            # An HTTP daemon's cwd belongs to the server, never to its callers.
            if get_runtime().get("transport") == "stdio":
                cwd = Path.cwd().resolve()
                project = projects_mod.project_from_cwd(str(cwd))
                root = projects_mod.project_dir(project) if project else None
                git = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
                if not root or (git and git != root and git.is_relative_to(root)):
                    project = None
            if not project:
                return err("无法确定当前项目，请传 project。跨项目检索需显式设置 all_projects=true。")
        raw_ids = args.get("ids")
        if isinstance(raw_ids, list) and raw_ids:
            clean_ids = [
                int(x) for x in raw_ids if isinstance(x, int) and not isinstance(x, bool) and x > 0
            ][:50]
            if not clean_ids:
                return err("ids 必须是正整数数组")
            ms = get_store().get_memories_by_ids(
                project,
                clean_ids,
                active_only=not bool(args.get("include_superseded")),
            )
            if not ms:
                return ok("未检索到匹配的生效记忆。")
            head = f"检索到 {len(ms)} 条相关记忆（ids={clean_ids}）：\n\n"
            return ok(head + "\n".join(fmt_memory(m) for m in ms))
        q = (args.get("query") or "").strip()
        target_path = (args.get("path") or "").strip() or None
        if not q and not target_path:
            return err("query 与 path 不能同时为空")
        ms = get_store().recall(
            q,
            project=project,
            limit=int(args.get("limit") or 8),
            kinds=args.get("kinds") or None,
            include_superseded=bool(args.get("include_superseded")),
            path=target_path,
        )
        label = f"query={q}" if q else ""
        if target_path:
            label = f"{label}, path={target_path}" if label else f"path={target_path}"
        if not ms:
            return ok(f"未检索到与「{label}」相关的记忆。")
        head = f"检索到 {len(ms)} 条相关记忆（{label}）：\n\n"
        return ok(head + "\n".join(fmt_memory(m) for m in ms))

    def tool_remember(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project = args.get("project") or "未归类"
        raw_paths = args.get("paths")
        replace_paths = args.get("replace_paths") is True
        if replace_paths and (not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= 12
                              or any(not isinstance(p, str) or not p.strip() for p in raw_paths)):
            return err("重绑需要提供完整的 paths 列表，包含 1 至 12 个项目相对路径。")
        clean_paths = (
            [str(p).strip() for p in raw_paths if str(p).strip()][:12]
            if isinstance(raw_paths, list) else []
        )
        meta = {"paths": clean_paths} if clean_paths else None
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
            meta=meta,
            supersedes_id=sup_id,
            replace_paths=replace_paths,
        )
        hint = orphan_project_hint(project)
        if not created:
            existing = store.get_memory(mid)
            bound = existing.meta.get("paths", []) if existing else []
            if replace_paths:
                return ok(f"已更新记忆 id={mid} 的路径绑定（{', '.join(bound)}）。{hint}")
            if existing and existing.status != "active":
                return ok(f"相同内容已存在（id={mid}，状态 {existing.status}），未重新启用。{hint}")
            note = ""
            if clean_paths and clean_paths != bound:
                note = "路径未改变。确认替换时请提供完整的 paths 并设置 replace_paths=true。"
            return ok(f"已存在相同内容（id={mid}）。{note}{hint}")
        path_note = f"（已绑定路径：{', '.join(clean_paths)}）" if clean_paths else ""
        try:
            import embed as embed_mod

            vecs = embed_mod.embed([f"{args.get('title','')}\n{args.get('content','')}"])
            if vecs:
                store.add_vector(mid, vecs[0], embed_mod.MODEL_NAME)
                return ok(f"已写入记忆 id={mid}（含向量）{path_note}。{hint}")
            detail = "本地检索" if embed_mod.BACKEND == "off" else "本地检索，向量状态见 doctor"
            return ok(f"已写入记忆 id={mid}（{detail}）{path_note}。{hint}")
        except Exception as exc:  # noqa: BLE001
            log_fn(
                f"向量化失败 mid={mid}: {type(exc).__name__}: {exc}\n{traceback.format_exc()}"
                "提示：若刚改过 store.py/schema.py，运行中的 MCP 服务仍是旧代码，需重启服务。"
            )
            return ok(f"已写入记忆 id={mid}（向量化失败：{exc}）{path_note}。{hint}")

    def tool_handoff_get(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project = resolve_project_arg(args)
        if not project:
            projects = [p["project"] for p in store.projects()]
            return err(f"缺少 project（也可传 worktree 自动识别）。已有项目：{', '.join(projects) or '（空）'}")
        published, revision = store.published_handoff(project)
        if published is not None:
            return {
                **ok(f"{published}\n\n交接版本（expected_revision）: {revision}"),
                "structuredContent": {"markdown": published, "revision": revision},
            }
        m = store.get_handoff(project)
        if not m:
            return ok(f"项目「{project}」还没有交接卡。")
        sess = store.latest_session(store.normalize_project(project))
        hint = store._resume_hint(project, sess)
        tail = f"\n\n（更新时间 {m.created_at}，id {m.id}）"
        if hint.get("advice"):
            tail += f"\n（续接建议：{hint['advice']}）"
        return ok(f"## 项目交接卡：{project}\n\n{m.content}{tail}")

    def tool_handoff_put(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project = (args.get("project") or "").strip()
        content = (args.get("content") or "").strip()
        if not project or not content:
            return err("project 与 content 都不能为空")
        publication: dict[str, str] = {}
        with store.handoff_update(project, args.get("expected_revision")) as (revision, _):
            mid = store.put_handoff(
                project, content, args.get("session_id"), expected_revision=revision, publication=publication,
            )
        if publication.get("status") == "synced":
            try:
                import freshness as freshness_mod

                _, new_rev = store.published_handoff(project)
                target_dir = resolve_worktree_dir(project, args.get("worktree"))
                if target_dir is not None and new_rev and new_rev != projects_mod.MISSING_REVISION:
                    snap = freshness_mod.capture_snapshot(target_dir, actor=str(args.get("actor") or ""))
                    store.save_snapshot(project, new_rev, snap)
            except Exception:  # noqa: BLE001
                log_fn("handoff_put 保存现场快照失败:\n" + traceback.format_exc())
        try:
            import embed as embed_mod

            vecs = embed_mod.embed([f"项目交接卡 {project}\n{content}"])
            if vecs:
                store.add_vector(mid, vecs[0], embed_mod.MODEL_NAME)
        except Exception:  # noqa: BLE001
            pass
        return publish_result(f"项目「{project}」交接记录已更新并入库（id={mid}）。", publication)

    def tool_memory_recent(args: dict[str, Any]) -> dict[str, Any]:
        ms = get_store().recent(args.get("project") or None, int(args.get("limit") or 20))
        if not ms:
            return ok("记忆库为空。")
        return ok(f"最近 {len(ms)} 条记忆：\n\n" + "\n".join(fmt_memory(m) for m in ms))

    def tool_memory_update(args: dict[str, Any]) -> dict[str, Any]:
        try:
            mid = int(args.get("id") or 0)
        except (TypeError, ValueError):
            return err("id 必须是整数")
        if not mid:
            return err("id 必填")
        title = args.get("title")
        content = args.get("content")
        if title is None and content is None:
            return err("title 和 content 至少要给一个")
        ok_flag, msg = get_store().update_memory(mid, title, content)
        if not ok_flag:
            return err(msg)
        return ok(f"id={mid}: {msg}")

    def tool_memory_stats(_: dict[str, Any]) -> dict[str, Any]:
        rt = get_runtime()
        import embed as embed_mod

        vec_off = embed_mod.BACKEND == "off"
        s = get_store().stats(None if vec_off else embed_mod.MODEL_NAME)
        embed_err = embed_mod.error()
        missing_vec = s.get("missing_vectors", 0)
        lines = [
            f"记忆总数: {s['total']}",
            f"生效中: {s['active']}",
            f"已向量化: {s['vectors']}",
            (
                "缺向量: 0（向量已关闭）"
                if vec_off
                else f"缺向量: {missing_vec}"
                + ("（跑 scripts/backfill_vectors.py 补）" if missing_vec else "")
            ),
            f"项目数: {s['projects']}",
            f"会话台账: {s.get('sessions', 0)}",
            "按类型: " + ("，".join(f"{k}={v}" for k, v in (s.get("kinds") or {}).items()) or "（空）"),
            f"数据库: {rt['db_path']}",
            f"结构版本: v{(s.get('schema') or {}).get('version', '?')}"
            + ("（有迁移备份表 _v4_*）" if (s.get("schema") or {}).get("leftovers") else ""),
            (
                (f"向量模型: 已关闭（{embed_err}）" if embed_err else "向量模型: 已关闭（本地检索）")
                if vec_off
                else f"向量模型: {embed_mod.MODEL_NAME}" + (f"（不可用: {embed_err}）" if embed_err else "（正常）")
            ),
        ]
        return ok("\n".join(lines))

    def tool_archive_sessions(args: dict[str, Any]) -> dict[str, Any]:
        import archive

        return ok(
            archive.run(
                store=get_store(),
                project_filter=args.get("project") or None,
                limit=int(args.get("limit") or 10),
            )
        )

    def tool_handoff_pack(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        rt = get_runtime()
        project = resolve_project_arg(args)
        if not project:
            return err("缺少 project（也可传 worktree 绝对路径自动识别）")
        try:
            budget = int(args.get("budget_tokens") or 3000)
        except (TypeError, ValueError):
            budget = 3000
        import card as card_mod

        zh = envcfg.lang() == "zh"
        pack = store.handoff_pack(
            project, budget_tokens=budget, with_meta=bool(args.get("with_meta"))
        )
        hdr = card_mod.describe_pack_header(pack)
        srv_line = (
            f"server pid={rt['pid']} · codeRev={rt['code_rev']} · srcDigest={rt['src_digest']} · "
            f"startedAt={rt['started_at']} · "
            f"authority={'on' if pack.get('projectAuthority', True) else 'off'}"
        )
        tail = [
            "",
            "---",
            f"（{hdr}）" if zh else f"({hdr})",
            f"（{srv_line}）" if zh else f"({srv_line})",
        ]
        if not pack.get("projectAuthority", True):
            tail.append(
                "（project 归属未校验：facts 段已被闸门拦下，不是没有记忆；要查请直接读仓库根的 HANDOFF.md）"
                if zh
                else "(project authority off: long-term facts are withheld from pack; read HANDOFF.md at repo root)"
            )
        if pack.get("resume", {}).get("advice"):
            advice = pack["resume"]["advice"]
            tail.append(f"（续接建议：{advice}）" if zh else f"(Resume advice: {advice})")
        if pack.get("handoffRevision"):
            tail.append(
                f"交接版本（expected_revision）: {pack['handoffRevision']}"
                if zh
                else f"expected_revision: {pack['handoffRevision']}"
            )
        if not pack["hasHandoff"] and not pack["checkpoint"]:
            tail.append(
                "（这个项目还没有交接卡；先干活，收尾时用 checkpoint_put 写一份）"
                if zh
                else "(No handoff yet for this project; use checkpoint_put when wrapping up.)"
            )

        try:
            import freshness as freshness_mod

            rev = pack.get("handoffRevision") or ""
            saved_snap = store.get_snapshot(project, rev) if rev and rev != projects_mod.MISSING_REVISION else None
            target_dir = resolve_worktree_dir(project, args.get("worktree"))
            tracked = tracked_files_from_cp((saved_snap or {}).get("checkpoint_meta"))
            fresh = freshness_mod.evaluate_freshness(saved_snap, target_dir, tracked_files=tracked)
            claims = store.active_claims(project, limit=3)
            manual_chars = 0
            pub_text, _ = store.published_handoff(project)
            if pub_text is not None and pub_text.split("\n", 1)[0].strip() not in projects_mod.HANDOFF_MARKERS:
                manual_chars = len(pub_text)
            tail.extend(freshness_mod.format_tail(
                fresh, claims,
                manual_bloat_chars=manual_chars,
                manual_warn_threshold=card_mod.MANUAL_CARD_WARN_CHARS,
            ))
        except Exception:  # noqa: BLE001
            log_fn("handoff_pack 计算新鲜度失败:\n" + traceback.format_exc())

        body = pack["text"] + "\n".join(tail)
        if envcfg.get("SAVE_LAST_PACK", "1") == "1":
            try:
                (Path(rt["db_path"]).parent / "last_pack.txt").write_text(body, encoding="utf-8")
            except OSError:
                pass
        return ok(body)

    def tool_checkpoint_put(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project = resolve_project_arg(args)
        if not project:
            return err("缺少 project（也可传 worktree 绝对路径自动识别）")
        patch: dict[str, Any] = {}
        for key in ("baseline", "goal", "done", "doing", "next", "open_questions", "files", "validation", "source_refs"):
            if key in args and args[key] is not None:
                patch[key] = args[key]
        if not patch:
            return err("至少要提交一个结构化状态字段")

        publication: dict[str, str] = {}
        trim_report: list[str] = []
        auto_merged_fields: list[str] = []
        try:
            with store.handoff_update(project, args.get("expected_revision")) as (revision, file_only):
                mid, created, card_text = store.checkpoint_put(
                    project, patch, session_id=args.get("session_id"), expected_revision=revision,
                    publication=publication, reset_fields=file_only, trim_report=trim_report,
                    append=bool(args.get("append")),
                )
        except projects_mod.HandoffConflict:
            mid, created, card_text, auto_merged_fields = store.try_auto_merge_checkpoint(
                project,
                args.get("expected_revision"),
                patch,
                session_id=args.get("session_id"),
                publication=publication,
                trim_report=trim_report,
                append=bool(args.get("append")),
            )
        released = 0
        if publication.get("status") == "synced":
            try:
                import freshness as freshness_mod

                _, new_rev = store.published_handoff(project)
                target_dir = resolve_worktree_dir(project, args.get("worktree"))
                if new_rev and new_rev != projects_mod.MISSING_REVISION:
                    cp_obj = store.get_checkpoint(project)
                    cp_meta = dict(cp_obj.meta) if cp_obj else {}
                    if target_dir is not None:
                        tracked = tracked_files_from_cp(cp_meta)
                        snap = freshness_mod.capture_snapshot(
                            target_dir, tracked_files=tracked, actor=str(args.get("actor") or ""),
                        )
                    else:
                        snap = {"kind": "meta", "actor": str(args.get("actor") or "")}
                    snap["checkpoint_meta"] = cp_meta
                    store.save_snapshot(project, new_rev, snap)
            except Exception:  # noqa: BLE001
                log_fn("checkpoint_put 保存现场快照失败:\n" + traceback.format_exc())
            claim_id = str(args.get("claim_id") or "").strip()
            if claim_id:
                released = store.release_work(claim_id=claim_id)

        extras: list[str] = []
        if auto_merged_fields:
            extras.append("已三路自动合并：" + "、".join(auto_merged_fields))
        if trim_report:
            extras.append("已防膨胀精简：" + "、".join(trim_report))
        if released:
            extras.append(f"已自动释放打卡 {args.get('claim_id')}")
        extra_s = f"（{'；'.join(extras)}）" if extras else ""
        hint = orphan_project_hint(project)
        res = publish_result(
            f"项目「{project}」状态已{'新建' if created else '更新'}（checkpoint id={mid}），"
            f"交接卡已重渲染（{len(card_text)} 字）{extra_s}。{hint}", publication,
        )
        if auto_merged_fields:
            res["structuredContent"]["auto_merged"] = True
            res["structuredContent"]["merged_fields"] = auto_merged_fields
        return res

    def tool_work_claim(args: dict[str, Any]) -> dict[str, Any]:
        project = resolve_project_arg(args)
        actor = (args.get("actor") or "").strip()
        focus = (args.get("focus") or "").strip()
        if not project or not actor or not focus:
            return err("project（或可识别项目的 worktree）、actor、focus 均为必填")
        try:
            ttl = int(args.get("ttl_minutes") if args.get("ttl_minutes") is not None else 120)
        except (TypeError, ValueError):
            ttl = 120
        files = args.get("files") if isinstance(args.get("files"), list) else None
        claim = get_store().claim_work(
            project, actor, focus, files=files, worktree=args.get("worktree"), ttl_minutes=ttl,
        )
        return {
            **ok(
                f"已登记在途声明 {claim['claim_id']}：[{claim['actor']}] {claim['focus']} "
                f"（项目 {claim['project']}，有效期至 {claim['expires_at']}）"
            ),
            "structuredContent": {"claim": claim},
        }

    def tool_work_release(args: dict[str, Any]) -> dict[str, Any]:
        n = get_store().release_work(
            claim_id=args.get("claim_id"),
            project=args.get("project"),
            actor=args.get("actor"),
        )
        return {
            **ok(f"已释放 {n} 条在途声明。"),
            "structuredContent": {"released": n},
        }

    def tool_checkpoint_get(args: dict[str, Any]) -> dict[str, Any]:
        from card import source_ref_labels

        store = get_store()
        project = (args.get("project") or "").strip()
        if not project:
            return err("缺少 project")
        cp = store.get_checkpoint(project)
        draft = store.get_draft(project)
        if not cp and not draft:
            return ok(f"项目「{project}」没有结构化状态。用 checkpoint_put 写一份。")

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

        return ok("\n".join(lines))

    def tool_cache_stats(args: dict[str, Any]) -> dict[str, Any]:
        import insight

        store = get_store()
        project = args.get("project") or None
        limit = int(args.get("limit") or 20)

        def resolver(sid: str) -> str | None:
            for s in store.sessions(limit=500):
                if s["session_id"] == sid:
                    return s.get("project")
            return None

        rep = insight.report(limit=limit, project=project, resolver=resolver)
        relay = insight.relay_report(store, project=project)
        if not rep["sessions"]:
            return ok("没有可解析的会话日志。")
        return ok(insight.format_report(rep) + "\n\n" + insight.format_relay(relay))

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
            return ok(text + "\n\n（只出了计划。要执行就再调一次 cleanup，apply=true）")
        done = cleanup.apply(store, plan)
        return ok(
            f"{text}\n\n已归档 {done['archived']} 条、作废草稿 {done['draftsDropped']} 份"
            f"（备份：{done['backup']}）。用 restore id 可以恢复。"
        )

    def tool_checkpoint_promote(args: dict[str, Any]) -> dict[str, Any]:
        project = (args.get("project") or "").strip()
        if not project:
            return err("缺少 project")
        publication: dict[str, str] = {}
        res = get_store().promote_draft(
            project, expected_revision=args.get("expected_revision"), publication=publication,
        )
        if res is None:
            return ok(f"项目「{project}」没有待确认的草稿。")
        message = f"草稿内容已写入 checkpoint #{res[0]}。"
        if publication["status"] in ("failed", "conflict"):
            message += "草稿仍待确认，可重新读取版本后重试。"
        return publish_result(message, publication)

    def tool_pages_search(args: dict[str, Any]) -> dict[str, Any]:
        q = (args.get("query") or "").strip()
        if not q:
            return err("query 不能为空")
        import pages as pages_mod

        store = get_store()
        with store._lock:
            pages_mod.ensure(store)
            hits = pages_mod.search_chunks(
                store._conn, q, args.get("project") or None, int(args.get("limit") or 3),
            )
        if not hits:
            return ok(f"页面层里没检索到与「{q}」相关的段落。")
        lines = []
        for h in hits:
            flag = "（可能过时）" if h["stale"] else ""
            lines.append(f"【{h['title']}{flag}】score={h['score']}\n{h['text']}")
        return ok("\n\n".join(lines))

    def tool_pages_index(args: dict[str, Any]) -> dict[str, Any]:
        import pages as pages_mod

        store = get_store()
        with store._lock:
            pages_mod.ensure(store)
            rows = pages_mod.index_list(
                store._conn, args.get("project") or None, int(args.get("limit") or 40),
            )
        if not rows:
            return ok("页面层还是空的（用 `cli.py pages --dir <目录> --project <项目>` 灌）。")
        return ok(pages_mod.render_index(rows))

    return {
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
