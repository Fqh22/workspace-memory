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

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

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
    ap = argparse.ArgumentParser(
        description="Try demo, connect with setup, then run init, resume and doctor --plain.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "More commands (use COMMAND --help for options)\n"
            "  Inspect      state  projects  overview  recent  get  schema  sessions\n"
            "  Handoffs     handoff  handoff_put  pack  checkpoint  draft  relay\n"
            "  Maintenance  update  prune  cleanup  restore  cache  hook  ingest\n\n"
            "Run workspace-memory without arguments to serve MCP on stdio.\n"
            "Use uvx workspace-memory --lite for a five-tool stdio server."
        ),
    )
    ap.add_argument("--version", action="version", version=f"workspace-memory {SERVER_VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND", title="Commands")

    import wm_onboard
    wm_onboard.register(sub)
    sub.add_parser("antigravity-hook", help="Read a native Antigravity event from stdin")
    sub.add_parser("codex-hook", help="Read a Codex hook event from stdin")
    sub.add_parser("claude-hook", help="Read a Claude Code hook event from stdin")
    sub.add_parser("state")
    sub.add_parser("projects")
    sub.add_parser("overview")

    p_h = sub.add_parser("handoff")
    p_h.add_argument("--project", required=True)

    p_r = sub.add_parser("recent")
    p_r.add_argument("--project", default=None)
    p_r.add_argument("--limit", type=int, default=30)

    p_q = sub.add_parser("recall", help="Find decisions by query or --path in this project")
    p_q.add_argument("--query", default="")
    p_q.add_argument("--path")
    p_q.add_argument("--all-projects", action="store_true")
    p_q.add_argument("--project", default=None)
    p_q.add_argument("--limit", type=int, default=10)

    p_m = sub.add_parser("remember", help="Save a decision, optionally bound to a path")
    p_m.add_argument("--project", required=True)
    p_m.add_argument("--kind", default="fact")
    p_m.add_argument("--path", action="append", help="Bind to a project-relative path or glob (repeatable)")
    p_m.add_argument("--replace-paths", action="store_true", help="Replace all paths on a matching active memory")
    p_m.add_argument("--supersedes-id", type=int, default=None, help="Mark an older memory id as superseded")
    p_m.add_argument("--title", required=True)
    p_m.add_argument("--content", required=True)

    p_p = sub.add_parser("handoff_put")
    p_p.add_argument("--project", required=True)
    p_p.add_argument("--content", required=True)
    p_p.add_argument("--expected-revision")

    p_publish = sub.add_parser("handoff_publish", help="Publish a reviewed cross-client handoff summary")
    p_publish.add_argument("--project", required=True)
    p_publish.add_argument("--file", type=Path, required=True, help="Reviewed UTF-8 Markdown summary file")
    p_publish.add_argument("--expected-revision", help="SHA-256 of existing HANDOFF.md")

    p_u = sub.add_parser("update")
    p_u.add_argument("--id", type=int, required=True)
    p_u.add_argument("--title", default=None)
    p_u.add_argument("--content", default=None)

    # ---- 页面层（长文档：目录 + 块） ----
    p_pg = sub.add_parser("pages", help="Long-document page layer: index/list/search/stats")
    p_pg.add_argument("--project", required=True)
    p_pg.add_argument("--dir", default=None, help="Directory to index")
    p_pg.add_argument("--pattern", default="*.md")
    p_pg.add_argument("--query", default=None)
    p_pg.add_argument("--limit", type=int, default=20)
    p_pg.add_argument("--reindex", action="store_true", help="Re-index unconditionally (ignore SHA)")

    p_g = sub.add_parser("get")
    p_g.add_argument("--id", type=int, required=True)

    p_pr = sub.add_parser("prune")
    p_pr.add_argument("--project", required=True)
    p_pr.add_argument("--confirm", action="store_true")

    # ---- v0.5：上下文包 / 结构化状态 / 缓存度量 ----
    p_pk = sub.add_parser("pack")
    p_pk.add_argument("--project", required=True)
    p_pk.add_argument("--budget", type=int, default=3000)
    p_pk.add_argument("--meta", action="store_true")

    p_cp = sub.add_parser("checkpoint")
    p_cp.add_argument("--project", required=True)
    p_cp.add_argument("--json", default=None, help="JSON fields to write (omit to read)")
    p_cp.add_argument("--session-id", default=None)
    p_cp.add_argument("--expected-revision")

    p_ca = sub.add_parser("cache")
    p_ca.add_argument("--project", default=None)
    p_ca.add_argument("--limit", type=int, default=20)

    p_rl = sub.add_parser("relay")
    p_rl.add_argument("--project", default=None)
    p_rl.add_argument("--limit", type=int, default=100)

    p_se = sub.add_parser("sessions")
    p_se.add_argument("--project", default=None)
    p_se.add_argument("--limit", type=int, default=20)

    sub.add_parser("schema")

    # ---- v0.6：体检 / 清理 / 恢复 / 草稿 ----
    p_doc = sub.add_parser("doctor", help="Verify local configuration and store routing with --plain")
    p_doc.add_argument("--plain", action="store_true", help="Show local client setup and diagnostic checks")
    p_doc.add_argument("--probe", type=int, help="Opt in to inspecting N local DSH session logs")

    p_cl = sub.add_parser("cleanup")
    p_cl.add_argument("--apply", action="store_true", help="Apply soft-archival (default is dry-run plan)")
    p_cl.add_argument("--purge", action="store_true", help="Hard-delete expired archived rows (irreversible)")
    p_cl.add_argument("--session-days", type=int, default=None)
    p_cl.add_argument("--hard-days", type=int, default=None)
    p_cl.add_argument("--keep-handoffs", type=int, default=None)
    p_cl.add_argument("--keep-superseded", type=int, default=None)
    p_cl.add_argument("--draft-days", type=int, default=None)
    p_cl.add_argument("--purge-days", type=int, default=None)
    p_cl.add_argument("--stale-paths", action="store_true", help="Include decisions whose bound paths no longer exist")
    p_cl.add_argument("--stale-feedback", action="store_true", help="Include memories with net negative feedback (stale > helpful)")

    p_fb = sub.add_parser("feedback", help="Record retrieval quality feedback for a memory")
    p_fb.add_argument("--id", type=int, required=True)
    p_fb.add_argument("--rating", choices=("helpful", "stale"), required=True)

    p_exp = sub.add_parser("export", help="Export a portable project memory bundle (JSON)")
    p_exp.add_argument("--project", required=True)
    p_exp.add_argument("--output", type=Path, required=True)
    p_exp.add_argument("--no-redact", action="store_true", help="Keep raw home paths and secret-like tokens")
    p_exp.add_argument("--include-superseded", action="store_true", help="Include superseded memory records")

    p_imp = sub.add_parser("import", help="Import a portable project memory bundle (JSON)")
    p_imp.add_argument("--file", type=Path, required=True)
    p_imp.add_argument("--project", default=None, help="Override target project name")
    p_imp.add_argument("--write-handoff", action="store_true", help="Write/sync HANDOFF.md on import")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview import counts without writing")

    p_rs = sub.add_parser("restore")
    p_rs.add_argument("--id", type=int, required=True)

    p_dr = sub.add_parser("draft")
    p_dr.add_argument("--project", required=True)
    p_dr.add_argument("--promote", action="store_true")
    p_dr.add_argument("--drop", action="store_true")
    p_dr.add_argument("--expected-revision")

    p_hk = sub.add_parser("hook")
    p_hk.add_argument("--text", default="")
    p_hk.add_argument("--cwd", default="")

    # 轻量 Hook 入口：输出单行新鲜度红绿灯与在途打卡（供 SessionStart / post-commit 使用）
    p_st = sub.add_parser("status", help="Check freshness and hook activity with --stats --plain")
    p_st.add_argument("--project", default="")
    p_st.add_argument("--worktree", default="")
    p_st.add_argument("--plain", action="store_true")
    p_st.add_argument("--stats", action="store_true", help="Include recent MCP writes and cumulative hook counts")

    # 变更记录 → 记忆（增量、不调模型）
    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--project", default="")
    p_ing.add_argument("--file", default="")
    p_ing.add_argument("--root", default="")
    p_ing.add_argument("--limit", type=int, default=0)
    p_ing.add_argument("--all-entries", action="store_true")
    p_ing.add_argument("--dry-run", action="store_true")

    # 项目注册与合并
    p_proj = sub.add_parser("project", help="Register subdirectory projects or merge renamed projects")
    p_proj_sub = p_proj.add_subparsers(dest="project_cmd", required=True)
    p_proj_merge = p_proj_sub.add_parser("merge", help="Merge old project records into target project (with backup)")
    p_proj_merge.add_argument("old", help="Source project name")
    p_proj_merge.add_argument("new", help="Target project name")
    p_proj_reg = p_proj_sub.add_parser("register", help="Register a subdirectory inside PROJECTS_ROOT")
    p_proj_reg.add_argument("name", help="Project name")
    p_proj_reg.add_argument("path", help="Directory path relative to PROJECTS_ROOT (or absolute inside it)")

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
        ms = s.recall(args.query, project=project, limit=args.limit, path=args.path)
        emit({"ok": True, "items": [m.as_dict() for m in ms]})

    elif args.cmd == "remember":
        try:
            mid, created = s.remember(args.project, args.kind, args.title, args.content,
                                      meta={"paths": args.path} if args.path else None,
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
        try:
            with s.handoff_update(args.project, args.expected_revision) as (revision, _):
                mid = s.put_handoff(args.project, args.content, expected_revision=revision, publication=publication)
                if publication.get("status") in ("synced", "manual"):
                    try:
                        s.save_publish_snapshot(args.project, include_checkpoint_meta=False)
                    except Exception:  # noqa: BLE001
                        pass
        except projects_mod.HandoffConflict as exc:
            emit({"ok": False, "error": str(exc), "publication": {"status": "conflict"}})
            return 1
        except (OSError, ValueError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        norm = s.normalize_project(args.project)
        synced = publication["status"] == "synced"
        result = {"ok": synced, "id": mid, "project": norm, "publication": publication}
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
            try:
                with s.handoff_update(args.project, args.expected_revision) as (revision, file_only):
                    mid, created, card = s.checkpoint_put(
                        args.project, patch, session_id=args.session_id, expected_revision=revision,
                        publication=publication, reset_fields=file_only,
                    )
                    if publication.get("status") in ("synced", "manual"):
                        try:
                            s.save_publish_snapshot(args.project, include_checkpoint_meta=True)
                        except Exception:  # noqa: BLE001
                            pass
            except projects_mod.HandoffConflict as exc:
                emit({"ok": False, "error": str(exc), "publication": {"status": "conflict"}})
                return 1
            except (OSError, ValueError) as exc:
                emit({"ok": False, "error": str(exc)})
                return 1
            synced = publication["status"] == "synced"
            emit({"ok": synced, "id": mid, "created": created, "card": card, "publication": publication})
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
                hard_days=args.hard_days,
                keep_handoffs=args.keep_handoffs,
                keep_superseded=args.keep_superseded,
                draft_days=args.draft_days,
                include_stale_paths=args.stale_paths,
                include_stale_feedback=args.stale_feedback,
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
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)

    elif args.cmd == "draft":
        if args.promote:
            publication: dict[str, str] = {}
            try:
                res = s.promote_draft(args.project, expected_revision=args.expected_revision, publication=publication)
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

        wt = (args.worktree or "").strip() or os.getcwd()
        project = (args.project or "").strip() or (projects_mod.project_from_cwd(wt) or "")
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
        lines = freshness_mod.format_tail(fresh, claims)
        stats = {}
        if args.stats:
            import wm_hooks
            pubs = wm_hooks.publication_stats(project)
            stats["mcp_7d"] = pubs
            lines.append(
                f"MCP (7 UTC days) · {pubs['synced']} handoffs synced · "
                f"{pubs['merged']} auto-merged · {pubs['conflicts']} conflicting writes blocked"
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
            "freshness": fresh,
            "claims": claims,
            "lines": lines,
            **stats,
        })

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
