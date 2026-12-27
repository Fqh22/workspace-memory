"""给插件 Host 侧调用的命令行接口：stdout 只输出 JSON。

为什么不让 Node 直接读 SQLite：
- DSH 跑在 Electron 里，node:sqlite 的可用性取决于 Electron 内置的 Node 版本，不可控；
- 复用 Python 侧已经验证过的检索/写入逻辑，只有一份真相。

用法：
  python cli.py state
  python cli.py projects
  python cli.py handoff   --project NAME
  python cli.py recent    --project NAME --limit 20
  python cli.py recall    --query TEXT --project NAME --limit 8
  python cli.py remember  --project NAME --kind decision --title T --content C
  python cli.py handoff_put --project NAME --content C
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cli_parser
import envcfg
import projects as projects_mod
from store import DB_PATH, Store

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")


def emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def publish_handoff(
    project: str, source: Path, expected_revision: str | None,
) -> tuple[str, str]:
    """Publish a reviewed summary without opening the memory database."""
    directory = projects_mod.project_dir(project)
    if directory is None:
        raise ValueError("Select a real project directory directly inside WORKSPACE_MEMORY_PROJECTS_ROOT")

    target = directory / "HANDOFF.md"
    if source.resolve() == target:
        raise ValueError("Use a separate reviewed summary as input")

    summary = source.read_text(encoding="utf-8-sig").strip()
    if not summary:
        raise ValueError("The reviewed summary is empty")

    updated = datetime.now().astimezone().isoformat(timespec="seconds")
    return projects_mod.write_handoff_md(
        project, summary, updated, expected_revision=expected_revision, file_only=True, require_revision=True,
    )


HOOK_COMMANDS = ("claude-hook", "codex-hook", "antigravity-hook")


def _run_hook(command: str) -> int:
    from wm_hooks import hook_output
    try:
        emit(hook_output(json.load(sys.stdin.buffer), command.split("-")[0]))
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, RuntimeError, KeyError) as exc:
        # Context is optional. Never echo event data or block the requested tool.
        print(f"workspace-memory hook skipped ({type(exc).__name__})", file=sys.stderr)
        emit({})
    return 0


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] in HOOK_COMMANDS:
        return _run_hook(sys.argv[1])
    from mcp_schemas import SERVER_VERSION
    ap = cli_parser.build_parser(SERVER_VERSION)
    import wm_onboard
    args = ap.parse_args()
    if args.cmd in wm_onboard.COMMANDS:
        return wm_onboard.run(args)
    if args.cmd in HOOK_COMMANDS:
        return _run_hook(args.cmd)
    if args.cmd == "handoff_publish":
        try:
            status, detail = publish_handoff(args.project, args.file, args.expected_revision)
        except (OSError, ValueError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        if status != "synced":
            emit({"ok": False, "error": f"{status}: {detail}", "publication": {"status": status, "detail": detail}})
            return 1
        emit({"ok": True, "project": args.project, "md": detail})
        return 0
    if args.cmd == "backup-restore":
        import cli_ops

        return cli_ops.dispatch_backup_restore(args, DB_PATH, emit)
    s = Store()

    if args.cmd == "state":
        import embed

        emit({
            "ok": True,
            "stats": s.stats(),
            "projects": s.projects(),
            "db": str(DB_PATH),
            "model": embed.MODEL_NAME,
            "modelError": embed.error(),
            "migration": s.migration,
        })

    elif args.cmd == "projects":
        emit({"ok": True, "projects": s.projects()})

    elif args.cmd == "ingest":
        import changelog as cl

        root = Path(args.root) if args.root else None
        kw = {"dry_run": args.dry_run, "limit": args.limit,
                  "all_entries": args.all_entries}
        if args.file:
            p = Path(args.file)
            proj = args.project or p.parent.name
            res = [{"project": proj, **cl.ingest(s, proj, p, **kw)}]
        elif args.project:
            p = cl.project_file(args.project, root)
            if not p:
                emit({"ok": False, "error": (
                    f"{args.project} 没有变更记录文件" if envcfg.lang() == "zh"
                    else f"No changelog file found for '{args.project}'"
                )})
                return 1
            res = [{"project": args.project, **cl.ingest(s, args.project, p, **kw)}]
        else:
            res = cl.ingest_all(s, root=root, **kw)
        emit({"ok": True, "result": res})

    elif args.cmd == "overview":
        emit({"ok": True, "projects": s.overview()})

    elif args.cmd == "handoff":
        norm = s.normalize_project(args.project)
        markdown, revision = s.published_handoff(norm)
        m = s.get_handoff(norm) if markdown is None else None
        path = s.handoff_md_path(norm)
        handoff = None
        if markdown is not None:
            handoff = {"content": markdown, "source": "file"}
            if path and Path(path).is_file():
                handoff["updated_at"] = datetime.fromtimestamp(Path(path).stat().st_mtime).astimezone().isoformat()
        elif m is not None:
            handoff = {"id": m.id, "content": m.content, "updated_at": m.created_at, "status": m.status}
        emit({
            "ok": True,
            "project": norm,
            "mdPath": path,
            "revision": revision,
            "handoff": handoff,
        })

    elif args.cmd == "recent":
        emit({"ok": True, "items": [m.as_dict() for m in s.recent(args.project, args.limit)]})

    elif args.cmd == "recall":
        if not (args.query.strip() or (args.path or "").strip()):
            ap.error("recall requires --query or --path")
        if args.all_projects and args.project:
            ap.error("use either --project or --all-projects")
        project = args.project or None
        if not project and not args.all_projects:
            try:
                project, _ = wm_onboard.current()
            except ValueError:
                ap.error("specify --project or opt into --all-projects")
        ms = s.recall(
            args.query,
            project=project,
            limit=args.limit,
            path=args.path,
            include_workspace=bool(args.include_workspace),
            workspace_path=args.workspace_path,
        )
        emit({"ok": True, "items": [m.as_dict() for m in ms]})

    elif args.cmd == "remember":
        mem_meta: dict[str, str | list[str]] = {}
        if args.path:
            mem_meta["paths"] = args.path
        if args.expires_at:
            from store import _parse_expiry_date

            try:
                mem_meta["expires_at"] = _parse_expiry_date(args.expires_at)
            except ValueError as exc:
                emit({"ok": False, "error": str(exc)})
                return 1
        if args.revisit_when and str(args.revisit_when).strip():
            mem_meta["revisit_when"] = str(args.revisit_when).strip()[:240]
        if args.scope:
            mem_meta["scope"] = args.scope
        if args.priority:
            mem_meta["priority"] = args.priority
        target_proj = args.project
        if args.scope == "workspace" and target_proj not in ("工作区", "workspace"):
            target_proj = "工作区" if envcfg.lang() == "zh" else "workspace"
        try:
            mid, created = s.remember(target_proj, args.kind, args.title, args.content,
                                      meta=mem_meta or None,
                                      supersedes_id=args.supersedes_id, replace_paths=args.replace_paths)
        except ValueError as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        if created:
            try:
                import embed

                vecs = embed.embed([f"{args.title}\n{args.content}"])
                if vecs:
                    s.add_vector(mid, vecs[0], embed.MODEL_NAME)
            except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                print(f"Embedding skipped ({type(exc).__name__})", file=sys.stderr)
        details = {}
        if args.path:
            current = s.get_memory(mid)
            details["paths"] = current.meta.get("paths", []) if current else []
            if args.replace_paths:
                details["paths_replaced"] = True
            elif current and current.status != "active":
                details["warning"] = f"Existing record is {current.status}."
            elif details["paths"] != args.path:
                details["warning"] = "Paths unchanged. Use --replace-paths with the complete list to rebind."
        emit({"ok": True, "id": mid, "created": created, **details})

    elif args.cmd == "handoff_put":
        publication: dict[str, str] = {}
        snap_warning = ""
        try:
            with s.handoff_update(args.project, args.expected_revision) as (revision, _):
                mid = s.put_handoff(args.project, args.content, expected_revision=revision, publication=publication)
                if publication.get("status") == "synced":
                    try:
                        s.save_publish_snapshot(args.project, include_checkpoint_meta=False)
                    except Exception as exc:  # noqa: BLE001
                        snap_warning = str(exc)
                        print(f"[workspace-memory] warning: snapshot capture failed: {exc}", file=sys.stderr)
        except projects_mod.HandoffConflict as exc:
            emit({"ok": False, "error": str(exc), "publication": {"status": "conflict"}})
            return 1
        except (OSError, ValueError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        norm = s.normalize_project(args.project)
        synced = publication["status"] == "synced"
        result = {"ok": synced, "id": mid, "project": norm, "publication": publication}
        if snap_warning:
            result["snapshotWarning"] = snap_warning
        if synced:
            result["md"] = publication["detail"]
        else:
            result["error"] = (
                f"已入库，文件发布状态为 {publication['status']}：{publication['detail']}"
                if envcfg.lang() == "zh" else
                f"Stored in SQLite, file publish status '{publication['status']}': {publication['detail']}"
            )
        emit(result)
        return 0 if synced else 1

    elif args.cmd == "get":
        m = s.get_memory(args.id)
        emit({"ok": True, "item": None if not m else m.as_dict()})

    elif args.cmd == "prune":
        norm = s.normalize_project(args.project)
        if not args.confirm:
            emit({"ok": False, "error": (
                "需要 --confirm 才会真正删除" if envcfg.lang() == "zh"
                else "Pass --confirm to delete this project"
            ), "project": norm})
            return 1
        n = s.delete_project(norm)
        # delete_project 内部会先拍一份整库快照；路径回显给调用方，方便回滚
        emit({"ok": True, "project": norm, "deleted": n, "backup": s.last_backup})

    elif args.cmd == "update":
        # 向量由 store.update_memory 内部重算（reembed=True）。
        # 以前这里又手算一遍，等于每改一次内容付两次 embedding 的钱。
        ok, msg = s.update_memory(args.id, args.title, args.content)
        emit({"ok": ok, "id": args.id, "message": msg})

    elif args.cmd == "pack":
        pack = s.handoff_pack(args.project, budget_tokens=args.budget, with_meta=args.meta)
        emit({"ok": True, **pack})

    elif args.cmd == "checkpoint":
        if args.json is None:
            cp = s.get_checkpoint(args.project)
            emit({"ok": True, "checkpoint": None if not cp else {
                "id": cp.id, "updated_at": cp.updated_at, "meta": cp.meta,
            }})
        else:
            try:
                patch = json.loads(args.json)
            except ValueError as exc:
                emit({"ok": False, "error": (
                    f"--json 不是合法 JSON: {exc}" if envcfg.lang() == "zh"
                    else f"--json is not valid JSON: {exc}"
                )})
                return 1
            publication: dict[str, str] = {}
            snap_warning = ""
            try:
                with s.handoff_update(args.project, args.expected_revision) as (revision, file_only):
                    mid, created, card = s.checkpoint_put(
                        args.project, patch, session_id=args.session_id, expected_revision=revision,
                        publication=publication, reset_fields=file_only, realign=bool(args.realign),
                    )
                    if publication.get("status") == "synced":
                        try:
                            s.save_publish_snapshot(args.project, include_checkpoint_meta=True)
                        except Exception as exc:  # noqa: BLE001
                            snap_warning = str(exc)
                            print(f"[workspace-memory] warning: snapshot capture failed: {exc}", file=sys.stderr)
            except projects_mod.HandoffConflict as exc:
                emit({"ok": False, "error": str(exc), "publication": {"status": "conflict"}})
                return 1
            except (OSError, ValueError) as exc:
                emit({"ok": False, "error": str(exc)})
                return 1
            synced = publication["status"] == "synced"
            payload = {"ok": synced, "id": mid, "created": created, "card": card, "publication": publication}
            if snap_warning:
                payload["snapshotWarning"] = snap_warning
            emit(payload)
            return 0 if synced else 1

    elif args.cmd == "cache":
        import insight

        def resolver(sid: str) -> str | None:
            for row in s.sessions(limit=500):
                if row["session_id"] == sid:
                    return row.get("project")
            return None

        rep = insight.report(limit=args.limit, project=args.project, resolver=resolver)
        emit({"ok": True, **rep})

    elif args.cmd == "sessions":
        emit({"ok": True, "items": s.sessions(args.project, args.limit)})

    elif args.cmd == "relay":
        import insight

        rep = insight.relay_report(s, project=args.project, limit=args.limit)
        emit({"ok": True, **rep, "text": insight.format_relay(rep)})

    elif args.cmd == "schema":
        import schema

        emit({"ok": True, **schema.schema_info(s._conn)})

    elif args.cmd == "doctor":
        import doctor

        rep = doctor.run(s, session_probe=args.probe)
        onboarding = wm_onboard.report(s)
        for warning in onboarding.get("warnings", []):
            rep["checks"].append({"name": "Integration", "level": "warn", "detail": warning})
            rep["warns"] += 1
        if args.plain:
            print(onboarding["text"], doctor.format_report(rep).splitlines()[0], sep="\n")
            for check in rep["checks"]:
                if check["level"] != "ok" and check["name"] != "Integration":
                    print(f"  ! {check['name']}: {check['detail']}")
            return 0 if rep["ok"] else 1
        emit({**rep, "text": doctor.format_report(rep), "onboarding": onboarding})

    elif args.cmd == "cleanup":
        import cleanup

        if args.purge:
            out = cleanup.purge(s, args.purge_days)
            emit({"ok": True, "purged": out})
        else:
            plan = cleanup.plan(
                s,
                session_days=args.session_days,
                changelog_days=args.changelog_days,
                hard_days=args.hard_days,
                keep_handoffs=args.keep_handoffs,
                keep_superseded=args.keep_superseded,
                draft_days=args.draft_days,
                include_stale_paths=args.stale_paths,
                include_stale_feedback=args.stale_feedback,
                include_expired=args.include_expired,
                include_test_noise=args.include_test_noise,
            )
            text = cleanup.format_plan(plan)
            if args.apply:
                done = cleanup.apply(s, plan)
                emit({"ok": True, "applied": done, **plan, "text": text})
            else:
                emit({"ok": True, "dryRun": True, **plan, "text": text})

    elif args.cmd == "restore":
        emit({"ok": True, "restored": s.restore_memory(args.id), "id": args.id})

    elif args.cmd == "feedback":
        try:
            res = s.record_feedback(args.id, args.rating)
        except ValueError as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit({"ok": True, **res})

    elif args.cmd == "export":
        import bundle as bundle_mod

        try:
            res = bundle_mod.export_project(
                s,
                args.project,
                args.output,
                redact=not args.no_redact,
                include_superseded=args.include_superseded,
            )
        except (OSError, ValueError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)

    elif args.cmd == "import":
        import bundle as bundle_mod

        try:
            res = bundle_mod.import_project(
                s,
                args.file,
                target_project=args.project,
                write_handoff=args.write_handoff,
                dry_run=args.dry_run,
                force=bool(args.force),
                expected_revision=args.expected_revision,
            )
        except projects_mod.HandoffConflict as exc:
            emit({"ok": False, "error": str(exc), "publication": {"status": "conflict"}})
            return 1
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)

    elif args.cmd == "backup":
        import backup_ops

        try:
            res = backup_ops.backup_workspace_data(
                s,
                args.output_dir,
                keep=args.keep,
                mirror_dir=args.mirror_dir,
                allow_mirror_failure=bool(args.allow_mirror_failure),
            )
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)
        return 0 if res.get("ok") else 1

    elif args.cmd == "draft":
        if args.promote:
            publication: dict[str, str] = {}
            try:
                res = s.promote_draft(
                    args.project,
                    expected_revision=args.expected_revision,
                    publication=publication,
                    realign=bool(args.realign),
                )
            except projects_mod.HandoffConflict as exc:
                emit({"ok": False, "promoted": False, "error": str(exc), "publication": {"status": "conflict"}})
                return 1
            if res is None:
                emit({"ok": True, "promoted": False, "checkpoint": None})
            else:
                synced = publication["status"] == "synced"
                emit({"ok": synced, "promoted": publication["status"] in ("synced", "manual"),
                      "checkpoint": {"id": res[0], "created": res[1]}, "publication": publication})
                return 0 if synced else 1
        elif args.drop:
            emit({"ok": True, "dropped": s.drop_draft(args.project)})
        else:
            d = s.get_draft(args.project)
            emit({"ok": True, "draft": None if not d else {
                "id": d.id, "updated_at": d.updated_at, "meta": d.meta, "content": d.content,
            }})

    elif args.cmd == "pages":
        import pages as pages_mod

        pages_mod.ensure(s)          # 页面层按需装配
        conn = s._conn
        if args.dir:
            res = pages_mod.ingest_dir(conn, Path(args.dir),
                                       args.project, pattern=args.pattern,
                                       force=args.reindex)
            emit({"ok": True, "indexed": res, "stats": pages_mod.stats(conn)})
        elif args.query:
            rows = pages_mod.search_chunks(conn, args.query, args.project, args.limit)
            emit({"ok": True, "hits": rows})
        else:
            rows = pages_mod.index_list(conn, args.project, args.limit)
            emit({"ok": True, "items": rows, "stats": pages_mod.stats(conn)})

    elif args.cmd == "hook":
        text = args.text or ""
        # 仅凭已校验的 cwd 定位项目；会话正文可能在讨论另一个项目。
        project = projects_mod.project_from_cwd(args.cwd) or "工作区"
        pack = s.handoff_pack(project)
        if len(text.strip()) < 4 or not (pack.get("hasHandoff") or pack.get("checkpoint")):
            emit({"ok": True, "matched": False})
        else:
            emit({
                "ok": True,
                "matched": True,
                "project": project,
                "packVersion": pack["version"],
                "packTokens": pack["estTokens"],
                "hasHandoff": pack["hasHandoff"],
                "hasCheckpoint": pack["checkpoint"],
                "resume": (pack.get("resume") or {}).get("advice"),
            })

    elif args.cmd == "status":
        import freshness as freshness_mod

        proj_in = (args.project or "").strip()
        wt_in = (args.worktree or "").strip()
        wt = wt_in or os.getcwd()
        if proj_in and wt_in:
            resolved = projects_mod.resolve_project(proj_in, wt_in, strict_nested_git=False)
            if resolved["status"] == "ambiguous":
                if args.plain:
                    print(f"workspace-memory: {resolved['reason']}", file=sys.stderr)
                else:
                    emit({"ok": False, "error": resolved["reason"]})
                return 1
            project = resolved["project"]
        else:
            project = proj_in or (projects_mod.project_from_cwd(wt) or "")
        if not project:
            if args.plain:
                return 0
            emit({"ok": True, "matched": False, "worktree": wt})
            return 0
        _, rev = s.published_handoff(project)
        saved_snap = s.get_snapshot(project, rev) if rev and rev != projects_mod.MISSING_REVISION else None
        target_dir = projects_mod.project_dir(project)
        if args.worktree and Path(wt).is_dir():
            target_dir = Path(wt).resolve()
        from mcp_tools import tracked_files_from_cp
        tracked = tracked_files_from_cp((saved_snap or {}).get("checkpoint_meta"))
        fresh = freshness_mod.evaluate_freshness(saved_snap, target_dir, tracked_files=tracked)
        claims = s.active_claims(project, limit=3)
        expired_claims = s.recent_expired_claims(project, limit=2)
        pub_state = s.publish_state(project)
        lines = freshness_mod.format_tail(
            fresh, claims, publish_state=pub_state, expired_claims=expired_claims,
        )
        stats = {}
        if args.stats:
            import wm_hooks
            pubs = wm_hooks.publication_stats(project)
            stats["mcp_7d"] = pubs
            extra_pub = ""
            if pubs.get("manual") or pubs.get("failed"):
                extra_pub = f" · {pubs.get('manual', 0)} manual · {pubs.get('failed', 0)} failed"
            lines.append(
                f"MCP (7 UTC days) · {pubs['synced']} handoffs synced · "
                f"{pubs['merged']} auto-merged · {pubs['conflicts']} conflicting writes blocked{extra_pub}"
            )
            stats["activity"] = wm_hooks.activity(project)
            if stats["activity"]:
                lines.append("Hook totals")
            for row in stats["activity"]:
                lines.append(f"{row['client']} {wm_hooks.summary(row)}")
        if args.plain:
            sep = "\n" if args.stats else " | "
            sys.stdout.write(f"[workspace-memory:{project}] " + sep.join(lines) + "\n")
            return 0
        emit({
            "ok": True,
            "matched": True,
            "project": project,
            "revision": rev,
            "publishState": pub_state,
            "freshness": fresh,
            "claims": claims,
            "expiredClaims": expired_claims,
            "lines": lines,
            **stats,
        })

    elif args.cmd == "preview":
        import cli_ops
        import wm_hooks

        project, err = cli_ops._resolve_readonly_project(args.project, args.worktree)
        if err:
            if args.plain:
                print(f"workspace-memory: {err}", file=sys.stderr)
            else:
                emit({"ok": False, "error": err})
            return 1
        pv = s.handoff_preview(
            project,
            worktree=(args.worktree or "").strip() or None,
            budget_tokens=args.budget,
            activity=wm_hooks.activity(project),
            activity_formatter=wm_hooks.summary,
        )
        if args.plain:
            sys.stdout.write(pv["text"] + "\n")
            return 0
        emit(pv)

    elif args.cmd in ("sync-from-file", "snapshot", "backup-restore", "decisions", "reopen"):
        import cli_ops

        rc = cli_ops.dispatch(args, s, emit)
        return 0 if rc is None else rc

    elif args.cmd == "project":
        if args.project_cmd == "merge":
            try:
                res = s.merge_project(args.old, args.new)
            except (OSError, ValueError) as exc:
                emit({"ok": False, "error": str(exc)})
                return 1
            emit({"ok": True, **res})
        elif args.project_cmd == "register":
            try:
                resolved = projects_mod.register_project(args.name, args.path)
            except (OSError, ValueError) as exc:
                emit({"ok": False, "error": str(exc)})
                return 1
            s.sync_projects()
            emit({"ok": True, "project": args.name, "path": str(resolved)})

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        sys.exit(1)
