"""CLI argument parser definitions for workspace-memory."""
from __future__ import annotations

import argparse
from pathlib import Path

import wm_onboard


def build_parser(server_version: str) -> argparse.ArgumentParser:
    """Build the full workspace-memory CLI ArgumentParser."""
    ap = argparse.ArgumentParser(
        description="Try demo, connect with setup, then run init, resume and doctor --plain.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "More commands (use COMMAND --help for options)\n"
            "  Inspect      state  projects  overview  recent  get  schema  sessions\n"
            "  Handoffs     handoff  handoff_put  pack  checkpoint  draft  relay  sync-from-file  snapshot\n"
            "  Maintenance  update  prune  cleanup  restore  backup  backup-restore  decisions  reopen  cache  hook  ingest\n\n"
            "Run workspace-memory without arguments to serve MCP on stdio.\n"
            "Use uvx workspace-memory --lite for a five-tool stdio server."
        ),
    )
    ap.add_argument("--version", action="version", version=f"workspace-memory {server_version}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND", title="Commands")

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
    p_q.add_argument("--include-workspace", action="store_true", help="Include workspace-scoped rules/decisions")
    p_q.add_argument("--workspace-path", default=None, help="Optional workspace-relative path for workspace rules")
    p_q.add_argument("--project", default=None)
    p_q.add_argument("--limit", type=int, default=10)

    p_m = sub.add_parser("remember", help="Save a decision, optionally bound to a path")
    p_m.add_argument("--project", required=True)
    p_m.add_argument("--kind", default="fact")
    p_m.add_argument("--path", action="append", help="Bind to a project-relative path or glob (repeatable)")
    p_m.add_argument("--replace-paths", action="store_true", help="Replace all paths on a matching active memory")
    p_m.add_argument("--supersedes-id", type=int, default=None, help="Mark an older memory id as superseded")
    p_m.add_argument("--expires-at", default=None, help="Optional review/expiry date (YYYY-MM-DD)")
    p_m.add_argument("--revisit-when", default=None, help="Optional condition for reconsidering this decision")
    p_m.add_argument("--scope", choices=("project", "workspace"), default=None, help="Rule scope")
    p_m.add_argument("--priority", choices=("normal", "guardrail"), default=None, help="Rule priority")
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
    p_cp.add_argument("--realign", action="store_true", help="Realign an externally edited managed HANDOFF.md from full fields")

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
    p_cl.add_argument("--changelog-days", type=int, default=None)
    p_cl.add_argument("--hard-days", type=int, default=None)
    p_cl.add_argument("--keep-handoffs", type=int, default=None)
    p_cl.add_argument("--keep-superseded", type=int, default=None)
    p_cl.add_argument("--draft-days", type=int, default=None)
    p_cl.add_argument("--purge-days", type=int, default=None)
    p_cl.add_argument("--stale-paths", action="store_true", help="Include decisions whose bound paths no longer exist")
    p_cl.add_argument("--stale-feedback", action="store_true", help="Include memories with net negative feedback (stale > helpful)")
    p_cl.add_argument("--include-expired", action="store_true", help="Include memories expired >30 days ago")
    p_cl.add_argument("--include-test-noise", action="store_true", help="Include self-test residue left active in memory")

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
    p_imp.add_argument("--force", action="store_true", help="Overwrite a different existing HANDOFF.md")
    p_imp.add_argument("--expected-revision", default=None, help="Overwrite only if current HANDOFF.md matches revision")

    p_bak = sub.add_parser("backup", help="Create a verified local backup of memory.db and project metadata")
    p_bak.add_argument("--output-dir", type=Path, default=None, help="Backup snapshots directory")
    p_bak.add_argument("--mirror-dir", type=Path, default=None, help="Optional off-repo private mirror directory")
    p_bak.add_argument("--allow-mirror-failure", action="store_true", help="Keep primary snapshot ok flag when mirror copy fails")
    p_bak.add_argument("--keep", type=int, default=14, help="Number of snapshots to retain (default 14)")

    p_brs = sub.add_parser("backup-restore", help="Verify or restore a backup snapshot (dry-run by default)")
    p_brs.add_argument("--snapshot", type=Path, required=True, help="Backup snapshot directory containing manifest.json")
    p_brs.add_argument("--verify-only", action="store_true", help="Verify checksums and SQLite quick_check only")
    p_brs.add_argument("--dry-run", action="store_true", help="Preview restore verification without modifying DB")
    p_brs.add_argument("--apply", action="store_true", help="Save a pre-restore backup and restore the snapshot")

    p_sff = sub.add_parser("sync-from-file", help="Reconcile SQLite state and snapshot from disk HANDOFF.md")
    p_sff.add_argument("--project", default="")
    p_sff.add_argument("--worktree", default="")
    p_sff.add_argument("--force", action="store_true", help="Sync recognized fields even if unknown headings exist")

    p_snap = sub.add_parser("snapshot", help="Capture a freshness snapshot for the current HANDOFF.md")
    p_snap.add_argument("--project", default="")
    p_snap.add_argument("--worktree", default="")
    p_snap.add_argument("--clear-unpublished", action="store_true", help="Supersede stale DB checkpoint for manual boards")

    p_dec = sub.add_parser("decisions", help="Show decision/pitfall evolution ledger and revisit conditions")
    p_dec.add_argument("--project", default="")
    p_dec.add_argument("--active-only", action="store_true")
    p_dec.add_argument("--only-revisit", action="store_true")
    p_dec.add_argument("--limit", type=int, default=50)
    p_dec.add_argument("--plain", action="store_true")

    p_reo = sub.add_parser("reopen", help="Assemble a reopen brief for resuming a paused project")
    p_reo.add_argument("--project", default="")
    p_reo.add_argument("--worktree", default="")
    p_reo.add_argument("--budget", type=int, default=1500)
    p_reo.add_argument("--plain", action="store_true")

    p_rs = sub.add_parser("restore")
    p_rs.add_argument("--id", type=int, required=True)

    p_dr = sub.add_parser("draft")
    p_dr.add_argument("--project", required=True)
    p_dr.add_argument("--promote", action="store_true")
    p_dr.add_argument("--drop", action="store_true")
    p_dr.add_argument("--expected-revision")
    p_dr.add_argument("--realign", action="store_true", help="Explicitly realign an externally edited managed HANDOFF.md")

    p_hk = sub.add_parser("hook")
    p_hk.add_argument("--text", default="")
    p_hk.add_argument("--cwd", default="")

    # 轻量 Hook 入口：输出单行新鲜度红绿灯与在途打卡（供 SessionStart / post-commit 使用）
    p_st = sub.add_parser("status", help="Check freshness and hook activity with --stats --plain")
    p_st.add_argument("--project", default="")
    p_st.add_argument("--worktree", default="")
    p_st.add_argument("--plain", action="store_true")
    p_st.add_argument("--stats", action="store_true", help="Include recent MCP writes and cumulative hook counts")

    p_pv = sub.add_parser("preview", help="Preview what the next agent will actually receive across entrypoints")
    p_pv.add_argument("--project", default="")
    p_pv.add_argument("--worktree", default="")
    p_pv.add_argument("--budget", type=int, default=1000)
    p_pv.add_argument("--plain", action="store_true")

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
    return ap
