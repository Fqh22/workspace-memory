"""CLI handlers for sync-from-file, snapshot, backup-restore, decisions, and reopen."""
from __future__ import annotations

import os
import sqlite3
import sys
from typing import Any, Callable

import projects as projects_mod

OPS_COMMANDS = frozenset({"sync-from-file", "snapshot", "backup-restore", "decisions", "reopen"})


def _resolve_readonly_project(project_arg: str, worktree_arg: str) -> tuple[str | None, str | None]:
    proj_in = (project_arg or "").strip()
    wt_in = (worktree_arg or "").strip()
    if proj_in and not wt_in:
        return proj_in, None
    wt = wt_in or os.getcwd()
    resolved = projects_mod.resolve_project(proj_in or None, wt, strict_nested_git=False)
    if resolved["status"] == "ambiguous":
        return None, str(resolved["reason"])
    project = resolved["project"] or proj_in
    if not project:
        return None, "Unable to determine project; pass --project or run inside a registered project."
    return project, None


def dispatch_backup_restore(args: Any, db_path: Any, emit: Callable[[dict[str, Any]], None]) -> int:
    """Run backup-restore without opening or migrating a potentially corrupt live Store."""
    import backup_ops

    apply_now = bool(args.apply) and not (bool(args.verify_only) or bool(args.dry_run))
    try:
        res = backup_ops.restore_workspace_backup(
            db_path,
            args.snapshot,
            verify_only=bool(args.verify_only),
            dry_run=not apply_now,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        emit({"ok": False, "error": str(exc)})
        return 1
    emit(res)
    return 0


def dispatch(args: Any, s: Any, emit: Callable[[dict[str, Any]], None]) -> int | None:
    """Handle extended maintenance/continuity CLI commands; return exit code or None."""
    if args.cmd not in OPS_COMMANDS:
        return None

    if args.cmd == "sync-from-file":
        wt = (args.worktree or "").strip() or None
        proj_in = (args.project or "").strip()
        if not proj_in:
            proj_in = projects_mod.project_from_cwd(wt or os.getcwd()) or ""
        if not proj_in:
            emit({"ok": False, "error": "Unable to determine project; pass --project."})
            return 1
        try:
            res = s.sync_from_file(proj_in, force=bool(args.force), worktree=wt)
        except (OSError, ValueError, sqlite3.Error) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)
        return 0 if res.get("ok") else 1

    if args.cmd == "snapshot":
        wt = (args.worktree or "").strip() or None
        proj_in = (args.project or "").strip()
        if not proj_in:
            proj_in = projects_mod.project_from_cwd(wt or os.getcwd()) or ""
        if not proj_in:
            emit({"ok": False, "error": "Unable to determine project; pass --project."})
            return 1
        try:
            res = s.snapshot_handoff(
                proj_in,
                worktree=wt,
                clear_unpublished=bool(args.clear_unpublished),
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)
        return 0 if res.get("ok") else 1

    if args.cmd == "backup-restore":
        import backup_ops

        apply_now = bool(args.apply) and not (bool(args.verify_only) or bool(args.dry_run))
        try:
            res = backup_ops.restore_workspace_backup(
                s,
                args.snapshot,
                verify_only=bool(args.verify_only),
                dry_run=not apply_now,
            )
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
        emit(res)
        return 0

    if args.cmd == "decisions":
        import ledger

        proj_opt = (args.project or "").strip() or None
        res = ledger.decision_ledger(
            s,
            proj_opt,
            include_superseded=not bool(args.active_only),
            only_revisit=bool(args.only_revisit),
            limit=args.limit,
        )
        if args.plain:
            sys.stdout.write(res["text"] + "\n")
            return 0
        emit(res)
        return 0

    if args.cmd == "reopen":
        import ledger

        project, err = _resolve_readonly_project(args.project, args.worktree)
        if err:
            if args.plain:
                print(f"workspace-memory: {err}", file=sys.stderr)
            else:
                emit({"ok": False, "error": err})
            return 1
        res = ledger.reopen_brief(
            s,
            project,
            worktree=(args.worktree or "").strip() or None,
            budget_tokens=args.budget,
        )
        if args.plain:
            sys.stdout.write(res["text"] + "\n")
            return 0
        emit(res)
        return 0

    return None
