"""MCP handoff, checkpoint, and work-claim handlers plus shared tool helpers."""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Callable

import envcfg
import projects as projects_mod


def _t(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en

def orphan_project_hint(project: str) -> str:
    norm = projects_mod.normalize(project)
    if norm in projects_mod.RESERVED or projects_mod.project_dir(norm) is not None:
        return ""
    known = projects_mod.scan_dirs()
    if not known:
        return ""
    return _t(
        f"\n(Note: project '{norm}' is not registered in the workspace; known projects: {', '.join(known[:10])})",
        f"\n（提示：项目名「{norm}」未在工作区登记；已知项目：{', '.join(known[:10])}）",
    )

def ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": False}

def err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}

def resolve_worktree_dir(project: str, worktree: str | None) -> Path | None:
    if worktree and isinstance(worktree, str) and worktree.strip():
        res = projects_mod.resolve_project(project, worktree, strict_nested_git=False)
        if res["status"] == "ok" and res["worktree"] is not None:
            return res["worktree"]
    return projects_mod.project_dir(project)

def _resolve_project_checked(args: dict[str, Any], store: Any) -> tuple[str, dict[str, Any] | None]:
    known = store._known_projects() if store is not None and hasattr(store, "_known_projects") else None
    res = projects_mod.resolve_project(
        args.get("project"),
        args.get("worktree"),
        strict_nested_git=True,
        known=known,
    )
    if res["status"] == "ambiguous":
        return "", err(res["reason"])
    return res["project"], None

def resolve_project_arg(args: dict[str, Any]) -> str:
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
    if envcfg.lang() == "zh":
        summary = {
            "synced": "看板已同步",
            "manual": "SQLite 状态已更新，但手工 HANDOFF.md 未改写；下次 handoff_pack 仍优先读手工文件",
            "conflict": "看板版本已变更，请重新读取后再提交",
            "failed": "看板同步失败",
        }[status]
        text = f"{message}\n{summary}。{detail}"
    else:
        summary = {
            "synced": "HANDOFF.md synced",
            "manual": "SQLite updated, but manual HANDOFF.md was not modified; handoff_pack still prioritizes manual HANDOFF.md",
            "conflict": "Handoff revision changed; re-read before retrying",
            "failed": "HANDOFF.md sync failed",
        }[status]
        text = f"{message}\n{summary}: {detail}"
    result = err if status in ("failed", "conflict") else ok
    return {
        **result(text),
        "structuredContent": {"publication": publication},
    }


def make_handoff_handlers(
    *,
    get_store: Callable[[], Any],
    get_runtime: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """Build handoff / checkpoint / work-claim tool handlers."""

    def tool_handoff_get(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        if not project:
            projects = [p["project"] for p in store.projects()]
            return err(_t(
                f"Missing project (or pass worktree to auto-detect). Known projects: {', '.join(projects) or '(none)'}",
                f"缺少 project（也可传 worktree 自动识别）。已有项目：{', '.join(projects) or '（空）'}",
            ))
        published, revision = store.published_handoff(project)
        if published is not None:
            label = f"交接版本（expected_revision）: {revision}" if envcfg.lang() == "zh" else f"expected_revision: {revision}"
            return {
                **ok(f"{published}\n\n{label}"),
                "structuredContent": {"markdown": published, "revision": revision},
            }
        m = store.get_handoff(project)
        if not m:
            return ok(_t(f"No handoff yet for project '{project}'.", f"项目「{project}」还没有交接卡。"))
        sess = store.latest_session(store.normalize_project(project))
        hint = store._resume_hint(project, sess)
        tail = _t(
            f"\n\n(updated {m.created_at}, id {m.id})",
            f"\n\n（更新时间 {m.created_at}，id {m.id}）",
        )
        if hint.get("advice"):
            tail += _t(f"\n(Resume advice: {hint['advice']})", f"\n（续接建议：{hint['advice']}）")
        heading = _t(f"## Handoff: {project}", f"## 项目交接卡：{project}")
        return ok(f"{heading}\n\n{m.content}{tail}")

    def tool_handoff_put(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        content = (args.get("content") or "").strip()
        if not project or not content:
            return err(_t("Both project and content are required.", "project 与 content 都不能为空"))
        publication: dict[str, str] = {}
        snap_warning = ""
        with store.handoff_update(project, args.get("expected_revision")) as (revision, _):
            mid = store.put_handoff(
                project, content, args.get("session_id"), expected_revision=revision, publication=publication,
            )
            if publication.get("status") == "synced":
                try:
                    store.save_publish_snapshot(
                        project,
                        worktree=args.get("worktree"),
                        actor=str(args.get("actor") or ""),
                        include_checkpoint_meta=False,
                    )
                except Exception as exc:  # noqa: BLE001
                    snap_warning = str(exc)
                    log_fn("handoff_put snapshot capture failed:\n" + traceback.format_exc())
        if mid and publication.get("status") in ("synced", "manual"):
            try:
                import embed as embed_mod

                vecs = embed_mod.embed([f"Handoff {project}\n{content}"])
                if vecs:
                    store.add_vector(mid, vecs[0], embed_mod.MODEL_NAME)
            except Exception:  # noqa: BLE001
                pass
        res = publish_result(
            _t(
                f"Updated handoff record for project '{project}' (id={mid}).",
                f"项目「{project}」交接记录已更新并入库（id={mid}）。",
            ),
            publication,
        )
        if snap_warning:
            res["structuredContent"]["snapshot_warning"] = snap_warning
            res["content"][0]["text"] += _t(
                f"\nWarning: freshness snapshot failed: {snap_warning}",
                f"\n警告：现场快照采集失败：{snap_warning}",
            )
        return res

    def tool_handoff_pack(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        rt = get_runtime()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        if not project:
            return err(_t(
                "Missing project (or pass an absolute worktree path to auto-detect).",
                "缺少 project（也可传 worktree 绝对路径自动识别）",
            ))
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
                f"（project 归属未校验：facts 段已被闸门拦下，不是没有记忆；"
                f"历史决策/踩坑不在 HANDOFF.md 里，要查请调用 recall(project=\"{project}\", query=...)）"
                if zh
                else f"(project authority off: long-term decisions/pitfalls are withheld from pack; "
                f"use recall(project=\"{project}\", query=...) to query them)"
            )
        if pack.get("resume", {}).get("advice"):
            advice = pack["resume"]["advice"]
            tail.append(f"（续接建议：{advice}）" if zh else f"(Resume advice: {advice})")
        expiring = pack.get("expiring") or []
        if expiring:
            parts = []
            for it in expiring[:5]:
                days_left = int(it.get("days_left") or 0)
                if zh:
                    when = f"已过期 {-days_left} 天" if days_left < 0 else ("今天到期" if days_left == 0 else f"{days_left} 天后到期")
                else:
                    when = f"expired {-days_left}d ago" if days_left < 0 else ("due today" if days_left == 0 else f"due in {days_left}d")
                parts.append(f"#{it['id']} {str(it.get('title') or '')[:32]} ({when})")
            more = (
                f" 等 {len(expiring)} 条" if zh and len(expiring) > 5
                else (f" ... ({len(expiring)} total)" if len(expiring) > 5 else "")
            )
            tail.append(
                f"（到期复审提醒：{'; '.join(parts)}{more}）"
                if zh else f"(Review/expiry reminder: {'; '.join(parts)}{more})"
            )
        if pack.get("draft"):
            d_preview = str(pack["draft"].get("preview") or "").strip()
            d_note = f" ({d_preview})" if d_preview else ""
            tail.append(
                f"（待确认草稿：{d_preview or '有未发布草稿'}；用 checkpoint_promote 采纳）"
                if zh else
                f"(Unpublished draft available{d_note}; review with checkpoint_promote)"
            )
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
            expired_claims = store.recent_expired_claims(project, limit=2)
            manual_chars = 0
            pub_text, _ = store.published_handoff(project)
            if pub_text is not None and pub_text.split("\n", 1)[0].strip() not in projects_mod.HANDOFF_MARKERS:
                manual_chars = len(pub_text)
            tail.extend(freshness_mod.format_tail(
                fresh, claims,
                manual_bloat_chars=manual_chars,
                manual_warn_threshold=card_mod.MANUAL_CARD_WARN_CHARS,
                publish_state=pack.get("publishState"),
                expired_claims=expired_claims,
            ))
        except Exception:  # noqa: BLE001
            log_fn("handoff_pack freshness check failed:\n" + traceback.format_exc())

        body = pack["text"] + "\n".join(tail)
        if envcfg.get("SAVE_LAST_PACK", "1") == "1":
            try:
                (Path(rt["db_path"]).parent / "last_pack.txt").write_text(body, encoding="utf-8")
            except OSError:
                pass
        return ok(body)

    def tool_checkpoint_put(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        if not project:
            return err(_t(
                "Missing project (or pass an absolute worktree path to auto-detect).",
                "缺少 project（也可传 worktree 绝对路径自动识别）",
            ))
        patch: dict[str, Any] = {}
        for key in ("baseline", "goal", "done", "doing", "next", "open_questions", "files", "validation", "source_refs"):
            if key in args and args[key] is not None:
                patch[key] = args[key]
        if not patch:
            return err(_t("Provide at least one structured state field.", "至少要提交一个结构化状态字段"))

        publication: dict[str, str] = {}
        trim_report: list[str] = []
        auto_merged_fields: list[str] = []
        snap_warning = ""
        realign = bool(args.get("realign"))
        try:
            with store.handoff_update(project, args.get("expected_revision")) as (revision, file_only):
                mid, created, card_text = store.checkpoint_put(
                    project, patch, session_id=args.get("session_id"), expected_revision=revision,
                    publication=publication, reset_fields=file_only, trim_report=trim_report,
                    append=bool(args.get("append")), realign=realign,
                )
                if publication.get("status") == "synced":
                    try:
                        store.save_publish_snapshot(
                            project,
                            worktree=args.get("worktree"),
                            actor=str(args.get("actor") or ""),
                            include_checkpoint_meta=True,
                        )
                    except Exception as exc:  # noqa: BLE001
                        snap_warning = str(exc)
                        log_fn("checkpoint_put snapshot capture failed:\n" + traceback.format_exc())
        except projects_mod.HandoffConflict as exc:
            if exc.code == "disk_drifted":
                raise
            mid, created, card_text, auto_merged_fields = store.try_auto_merge_checkpoint(
                project,
                args.get("expected_revision"),
                patch,
                session_id=args.get("session_id"),
                publication=publication,
                trim_report=trim_report,
                append=bool(args.get("append")),
                worktree=args.get("worktree"),
                actor=str(args.get("actor") or ""),
            )
        released = 0
        pinned_ids: list[int] = []
        if publication.get("status") in ("synced", "manual"):
            claim_id = str(args.get("claim_id") or "").strip()
            if claim_id:
                released = store.release_work(claim_id=claim_id)
            raw_pins = args.get("pin_decisions")
            if isinstance(raw_pins, list):
                import embed as embed_mod

                for item in raw_pins[:8]:
                    if not isinstance(item, dict):
                        continue
                    ptitle = str(item.get("title") or "").strip()
                    pcontent = str(item.get("content") or "").strip()
                    if not ptitle or not pcontent:
                        continue
                    pkind = str(item.get("kind") or "decision").strip() or "decision"
                    raw_ppaths = item.get("paths")
                    ppaths = (
                        [str(x).strip() for x in raw_ppaths if str(x).strip()][:12]
                        if isinstance(raw_ppaths, list) else []
                    )
                    pmeta: dict[str, Any] = {}
                    if ppaths:
                        pmeta["paths"] = ppaths
                    raw_pexp = item.get("expires_at")
                    if raw_pexp is None:
                        raw_pexp = item.get("review_by")
                    if raw_pexp is not None and str(raw_pexp).strip() != "":
                        from store import _parse_expiry_date

                        try:
                            pmeta["expires_at"] = _parse_expiry_date(str(raw_pexp))
                        except ValueError:
                            log_fn(f"checkpoint_put pin_decisions invalid expires_at: {raw_pexp!r}")
                    raw_sup = item.get("supersedes_id")
                    psup = (
                        int(raw_sup)
                        if (isinstance(raw_sup, int) and not isinstance(raw_sup, bool))
                        or (isinstance(raw_sup, str) and raw_sup.isdigit())
                        else None
                    )
                    try:
                        pmid, pcreated = store.remember(
                            project=project,
                            kind=pkind,
                            title=ptitle,
                            content=pcontent,
                            meta=pmeta or None,
                            supersedes_id=psup,
                        )
                        pinned_ids.append(pmid)
                        if pcreated:
                            try:
                                async_on = envcfg.get("ASYNC_EMBED", "1").strip().lower() not in ("0", "false", "no", "off")
                                if embed_mod.BACKEND != "off" and async_on:
                                    store.schedule_reembed(pmid, ptitle, pcontent)
                                else:
                                    vecs = embed_mod.embed([f"{ptitle}\n{pcontent}"])
                                    if vecs:
                                        store.add_vector(pmid, vecs[0], embed_mod.MODEL_NAME)
                            except Exception:  # noqa: BLE001
                                pass
                    except Exception:  # noqa: BLE001
                        log_fn("checkpoint_put pin_decisions failed:\n" + traceback.format_exc())

        zh = envcfg.lang() == "zh"
        extras: list[str] = []
        if auto_merged_fields:
            extras.append(
                ("已三路自动合并：" + "、".join(auto_merged_fields))
                if zh else ("auto-merged: " + ", ".join(auto_merged_fields))
            )
        if trim_report:
            extras.append(
                ("已防膨胀精简：" + "、".join(trim_report))
                if zh else ("trimmed: " + ", ".join(trim_report))
            )
        if released:
            extras.append(
                f"已自动释放打卡 {args.get('claim_id')}"
                if zh else f"released claim {args.get('claim_id')}"
            )
        if pinned_ids:
            id_s = ", ".join(str(x) for x in pinned_ids)
            extras.append(
                f"已沉淀长期决策/踩坑 {len(pinned_ids)} 条（id={id_s}）"
                if zh else f"pinned {len(pinned_ids)} decision(s) (id={id_s})"
            )
        extra_s = (f"（{'；'.join(extras)}）" if zh else f" ({'; '.join(extras)})") if extras else ""
        hint = orphan_project_hint(project)
        msg = (
            f"项目「{project}」状态已{'新建' if created else '更新'}（checkpoint id={mid}），"
            f"交接卡已重渲染（{len(card_text)} 字）{extra_s}。{hint}"
            if zh else
            f"Project '{project}' checkpoint {'created' if created else 'updated'} (id={mid}), "
            f"handoff card rendered ({len(card_text)} chars){extra_s}.{hint}"
        )
        res = publish_result(msg, publication)
        if auto_merged_fields:
            res["structuredContent"]["auto_merged"] = True
            res["structuredContent"]["merged_fields"] = auto_merged_fields
        if pinned_ids:
            res["structuredContent"]["pinned_decisions"] = pinned_ids
        if snap_warning:
            res["structuredContent"]["snapshot_warning"] = snap_warning
            res["content"][0]["text"] += _t(
                f"\nWarning: freshness snapshot failed: {snap_warning}",
                f"\n警告：现场快照采集失败：{snap_warning}",
            )
        return res

    def tool_checkpoint_get(args: dict[str, Any]) -> dict[str, Any]:
        from card import source_ref_labels

        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        if not project:
            return err(_t("Missing project.", "缺少 project"))
        cp = store.get_checkpoint(project)
        draft = store.get_draft(project)
        if not cp and not draft:
            return ok(_t(
                f"No structured state yet for project '{project}'. Use checkpoint_put to create one.",
                f"项目「{project}」没有结构化状态。用 checkpoint_put 写一份。",
            ))

        zh = envcfg.lang() == "zh"
        lines: list[str] = []
        if cp:
            lines = [
                f"## {project} 结构化状态（checkpoint id={cp.id}，更新于 {cp.updated_at}）"
                if zh else f"## {project} structured state (checkpoint id={cp.id}, updated {cp.updated_at})"
            ]
            meta = cp.meta
            if meta.get("baseline"):
                lines += ["", "### baseline（稳定）" if zh else "### baseline (stable)", str(meta["baseline"])]
            if meta.get("goal"):
                lines += ["", "### goal", str(meta["goal"])]
            for key in ("done", "doing", "next", "validation", "open_questions"):
                items = meta.get(key) or []
                if items:
                    lines += ["", f"### {key}", "\n".join(f"- {x}" for x in items)]
            files = meta.get("files") or []
            if files:
                lines += ["", "### files"]
                sep = " —— " if zh else " — "
                for file in files:
                    if isinstance(file, dict) and file.get("path"):
                        lines.append(f"- {file['path']}" + (f"{sep}{file['why']}" if file.get("why") else ""))
                    elif isinstance(file, str) and file.strip():
                        lines.append(f"- {file}")
            refs = source_ref_labels(meta.get("source_refs") or [])
            if refs:
                lines += ["", "### source_refs", *(f"- {ref}" for ref in refs)]

        if draft:
            lines += ["", (
                f"## 待确认草稿（id={draft.id}，来自归档，更新于 {draft.updated_at}）"
                if zh else f"## Pending draft (id={draft.id}, updated {draft.updated_at})"
            )]
            dm = draft.meta
            if dm.get("goal"):
                lines.append(_t(f"- goal: {dm['goal']}", f"- 目标：{dm['goal']}"))
            for it in (dm.get("done") or [])[:3]:
                lines.append(_t(f"- done: {it}", f"- 做过：{it}"))
            for it in (dm.get("files") or [])[:6]:
                if isinstance(it, dict) and it.get("path"):
                    lines.append(_t(f"- touched file: {it['path']}", f"- 碰过的文件：{it['path']}"))
            lines += [_t(f"- source: {ref}", f"- 来源：{ref}") for ref in source_ref_labels(dm.get("source_refs") or [])]
            lines += ["", _t(
                "(Call checkpoint_promote to merge this draft into the active checkpoint.)",
                "（确认无误就调 checkpoint_promote 采纳；不想要就丢弃）",
            )]

        return ok("\n".join(lines))

    def tool_checkpoint_promote(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        if not project:
            return err(_t("Missing project.", "缺少 project"))
        publication: dict[str, str] = {}
        res = store.promote_draft(
            project,
            expected_revision=args.get("expected_revision"),
            publication=publication,
            worktree=args.get("worktree"),
            actor=str(args.get("actor") or ""),
            realign=bool(args.get("realign")),
        )
        if res is None:
            return ok(_t(
                f"No pending draft for project '{project}'.",
                f"项目「{project}」没有待确认的草稿。",
            ))
        message = _t(
            f"Draft merged into checkpoint #{res[0]}.",
            f"草稿内容已写入 checkpoint #{res[0]}。",
        )
        if publication["status"] in ("failed", "conflict"):
            message += _t(
                " Draft remains pending; re-read the revision and retry.",
                "草稿仍待确认，可重新读取版本后重试。",
            )
        return publish_result(message, publication)

    def tool_work_claim(args: dict[str, Any]) -> dict[str, Any]:
        store = get_store()
        project, proj_err = _resolve_project_checked(args, store)
        if proj_err is not None:
            return proj_err
        actor = (args.get("actor") or "").strip()
        focus = (args.get("focus") or "").strip()
        if not project or not actor or not focus:
            return err(_t(
                "project (or worktree identifying a project), actor, and focus are all required.",
                "project（或可识别项目的 worktree）、actor、focus 均为必填",
            ))
        try:
            ttl = int(args.get("ttl_minutes") if args.get("ttl_minutes") is not None else 120)
        except (TypeError, ValueError):
            ttl = 120
        files = args.get("files") if isinstance(args.get("files"), list) else None
        claim = store.claim_work(
            project, actor, focus, files=files, worktree=args.get("worktree"), ttl_minutes=ttl,
        )
        if claim.get("renewed"):
            msg = _t(
                f"Renewed active claim {claim['claim_id']}: [{claim['actor']}] {claim['focus']} "
                f"(project {claim['project']}, expires {claim['expires_at']}).",
                f"已续期在途声明 {claim['claim_id']}：[{claim['actor']}] {claim['focus']} "
                f"（项目 {claim['project']}，有效期至 {claim['expires_at']}）",
            )
        else:
            msg = _t(
                f"Registered active claim {claim['claim_id']}: [{claim['actor']}] {claim['focus']} "
                f"(project {claim['project']}, expires {claim['expires_at']}).",
                f"已登记在途声明 {claim['claim_id']}：[{claim['actor']}] {claim['focus']} "
                f"（项目 {claim['project']}，有效期至 {claim['expires_at']}）",
            )
        overlaps = claim.get("overlaps") or []
        if overlaps:
            ov_s = "; ".join(
                f"[{o['actor']}] {o['focus']} ({', '.join(o['files'][:3])})"
                for o in overlaps[:3]
            )
            msg += _t(
                f"\nWarning: overlapping active claim(s): {ov_s}",
                f"\n注意：与以下在途声明存在文件重叠：{ov_s}",
            )
        return {
            **ok(msg),
            "structuredContent": {"claim": claim},
        }

    def tool_work_release(args: dict[str, Any]) -> dict[str, Any]:
        cid = (args.get("claim_id") or "").strip() or None
        proj = (args.get("project") or "").strip() or None
        actor = (args.get("actor") or "").strip() or None
        if not cid and not proj and not actor:
            return err(_t(
                "Provide at least one of claim_id, project, or actor.",
                "claim_id、project、actor 至少要提供一个。",
            ))
        n = get_store().release_work(claim_id=cid, project=proj, actor=actor)
        return {
            **ok(_t(f"Released {n} active claim(s).", f"已释放 {n} 条在途声明。")),
            "structuredContent": {"released": n},
        }

    return {
        "handoff_get": tool_handoff_get,
        "handoff_put": tool_handoff_put,
        "handoff_pack": tool_handoff_pack,
        "checkpoint_put": tool_checkpoint_put,
        "checkpoint_get": tool_checkpoint_get,
        "checkpoint_promote": tool_checkpoint_promote,
        "work_claim": tool_work_claim,
        "work_release": tool_work_release,
    }
