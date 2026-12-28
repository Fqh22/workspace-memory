"""Health diagnostics for Workspace Memory (schema, FTS index, snapshots, drafts)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import envcfg
import projects as projects_mod
import schema


def _t(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en


def _check(name: str, level: str, detail: str) -> dict[str, Any]:
    return {"name": name, "level": level, "detail": detail}


def _human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GB"


def run(store, session_probe: int | None = None, verbose: bool = False) -> dict[str, Any]:
    del session_probe, verbose  # Retained for caller compatibility.
    checks: list[dict[str, Any]] = []
    conn = store._conn

    info = schema.schema_info(conn)
    if info["version"] == schema.SCHEMA_VERSION:
        checks.append(_check(_t("Schema version", "结构版本"), "ok", f"v{info['version']}"))
    else:
        checks.append(_check(
            _t("Schema version", "结构版本"), "error",
            _t(
                f"database is v{info['version']}, code expects v{schema.SCHEMA_VERSION}",
                f"库是 v{info['version']}，代码要 v{schema.SCHEMA_VERSION}",
            ),
        ))

    if not schema.has_project_index(conn):
        checks.append(_check(
            _t("Project index", "项目索引"), "warn",
            _t("Missing. Back up the database and run scripts/rebuild_fts.py.",
               "缺失。备份后运行 scripts/rebuild_fts.py 补齐。"),
        ))

    leftovers = info.get("leftovers") or []
    checks.append(_check(
        _t("Migration leftovers", "迁移残留"), "warn" if leftovers else "ok",
        _t(
            f"retained {', '.join(leftovers)} (safe to DROP once verified)" if leftovers else "none",
            f"保留 {', '.join(leftovers)}（确认无误后可 DROP）" if leftovers else "无",
        ),
    ))

    db_path = store.db_path
    wal = Path(str(db_path) + "-wal")
    db_size = db_path.stat().st_size if db_path.exists() else 0
    wal_size = wal.stat().st_size if wal.exists() else 0
    checks.append(_check(
        _t("Database size", "库体积"), "warn" if wal_size > 8 * 1024 * 1024 else "ok",
        f"db {_human_bytes(db_size)} + wal {_human_bytes(wal_size)}",
    ))

    with store._lock:
        missing_fts = conn.execute(
            "SELECT COUNT(*) c FROM memories m LEFT JOIN memories_fts f ON f.rowid=m.id "
            "WHERE f.rowid IS NULL AND m.status IN ('active', 'draft')"
        ).fetchone()["c"]
        stray_fts = conn.execute(
            "SELECT COUNT(*) c FROM memories_fts f LEFT JOIN memories m ON m.id=f.rowid "
            "WHERE m.id IS NULL"
        ).fetchone()["c"]
        dup_active = conn.execute(
            "SELECT project, kind, COUNT(*) c FROM memories "
            "WHERE status='active' AND kind IN ('handoff', 'checkpoint') "
            "GROUP BY project, kind HAVING c > 1"
        ).fetchall()
        sup_pileup = conn.execute(
            "SELECT project, COUNT(*) c FROM memories "
            "WHERE kind='handoff' AND status='superseded' "
            "GROUP BY project HAVING c > 20"
        ).fetchall()

    checks.append(_check(
        _t("FTS index", "全文索引"), "error" if (missing_fts or stray_fts) else "ok",
        _t(
            f"{missing_fts} missing, {stray_fts} stray" + (" (run scripts/rebuild_fts.py)" if missing_fts or stray_fts else ""),
            f"缺 {missing_fts} 条、多 {stray_fts} 条" + ("（跑 scripts/rebuild_fts.py）" if missing_fts or stray_fts else ""),
        ),
    ))
    dup_list = ", ".join(f"{r['project']}/{r['kind']}({r['c']})" for r in dup_active)
    checks.append(_check(
        _t("Active singletons", "活跃状态唯一性"), "error" if dup_active else "ok",
        _t(
            f"duplicate active rows: {dup_list}" if dup_active else "none",
            f"存在重复活跃记录：{dup_list}" if dup_active else "无重复",
        ),
    ))
    pileup_list = ", ".join(f"{r['project']}({r['c']})" for r in sup_pileup)
    checks.append(_check(
        _t("Superseded handoffs", "失效交接卡堆积"), "warn" if sup_pileup else "ok",
        _t(
            f"exceeded 20: {pileup_list}" if sup_pileup else "within limit",
            f"超过 20 条：{pileup_list}" if sup_pileup else "正常",
        ),
    ))

    ov = store.overview(sync=False)
    archived = {r[0] for r in conn.execute(
        "SELECT name FROM projects WHERE archived_at IS NOT NULL")}
    orphans = [p for p in ov
               if p["project"] not in projects_mod.RESERVED
               and p["project"] not in archived and not p["hasDir"]]
    checks.append(_check(
        _t("Orphan projects", "孤儿项目"), "warn" if orphans else "ok",
        _t(
            ", ".join(p["project"] for p in orphans) if orphans else "none",
            "、".join(p["project"] for p in orphans) if orphans else "无",
        ),
    ))

    no_cp = [
        p for p in ov
        if p["hasDir"] and p["total"] > 0 and p["kinds"].get("checkpoint", 0) == 0
        and p["project"] not in projects_mod.RESERVED and p["project"] not in archived
    ]
    checks.append(_check(
        _t("Checkpoint coverage", "结构化状态覆盖"), "warn" if no_cp else "ok",
        _t(
            "memories without checkpoint: " + ", ".join(p["project"] for p in no_cp)
            if no_cp else "all active projects have checkpoints",
            "有记忆但没有 checkpoint：" + "、".join(p["project"] for p in no_cp)
            if no_cp else "全部项目都有 checkpoint",
        ),
    ))

    missing_snaps: list[str] = []
    for p in ov:
        proj = p["project"]
        if not p["hasDir"] or proj in projects_mod.RESERVED or proj in archived:
            continue
        pdir = projects_mod.project_dir(proj)
        if pdir is None:
            continue
        hp = pdir / "HANDOFF.md"
        if not hp.is_file() or hp.is_symlink():
            continue
        try:
            txt, rev = projects_mod.read_handoff_md(hp)
        except OSError:
            continue
        lines = (txt or "").splitlines()
        if (
            len(lines) >= 2
            and lines[0].strip() in projects_mod.HANDOFF_MARKERS
            and lines[1].strip() in projects_mod.CHECKPOINT_MARKERS
            and store.get_snapshot(proj, rev) is None
        ):
            missing_snaps.append(proj)
    checks.append(_check(
        _t("Snapshot coverage", "交接快照对齐"), "warn" if missing_snaps else "ok",
        _t(
            "missing snapshot for current HANDOFF.md revision: " + ", ".join(missing_snaps)
            if missing_snaps else "all managed boards snapshotted",
            "当前托管 HANDOFF.md 版本缺少快照：" + "、".join(missing_snaps)
            if missing_snaps else "托管看板均有快照",
        ),
    ))

    st = store.stats()
    checks.append(_check(
        _t("Pending drafts", "待确认草稿"), "warn" if st.get("drafts") else "ok",
        _t(
            f"{st['drafts']} pending (inspect with cleanup or accept with checkpoint_promote)"
            if st.get("drafts") else "none",
            f"{st['drafts']} 份（用 cleanup 看，或 checkpoint_promote 采纳）"
            if st.get("drafts") else "无",
        ),
    ))

    expiring = store.expiring_memories(within_days=7)
    exp_name = _t("Expiring memories", "到期复审提醒")
    if expiring:
        top_exp = ", ".join(
            f"#{it['id']} {it['project']}/{str(it.get('title') or '')[:20]} ({it['expires_at']})"
            for it in expiring[:5]
        )
        checks.append(_check(
            exp_name, "warn",
            _t(
                f"{len(expiring)} due within 7d or expired: {top_exp}",
                f"{len(expiring)} 条将在 7 天内到期或已过期：{top_exp}",
            ),
        ))
    else:
        checks.append(_check(exp_name, "ok", _t("none", "无")))

    with store._lock:
        row = conn.execute(
            """SELECT
                 SUM(CASE WHEN kind='session' AND status='active' THEN length(content) ELSE 0 END) sess,
                 SUM(CASE WHEN kind='handoff' AND status='superseded' THEN length(content) ELSE 0 END) old_card,
                 SUM(CASE WHEN status='archived' THEN length(content) ELSE 0 END) archived
               FROM memories"""
        ).fetchone()
    checks.append(_check(
        _t("Content size", "内容体积"), "warn" if (row["sess"] or 0) > 200_000 else "ok",
        _t(
            f"sessions {_human_bytes(row['sess'] or 0)}, superseded handoffs {_human_bytes(row['old_card'] or 0)}, "
            f"archived {_human_bytes(row['archived'] or 0)}",
            f"会话摘要 {_human_bytes(row['sess'] or 0)}、失效交接卡 {_human_bytes(row['old_card'] or 0)}、"
            f"已归档 {_human_bytes(row['archived'] or 0)}",
        ),
    ))

    errors = sum(1 for c in checks if c["level"] == "error")
    warns = sum(1 for c in checks if c["level"] == "warn")
    return {
        "ok": errors == 0,
        "errors": errors,
        "warns": warns,
        "checks": checks,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "db": str(db_path),
    }


def format_report(rep: dict[str, Any]) -> str:
    icon = {"ok": "✓", "warn": "!", "error": "✗"}
    zh = envcfg.lang() == "zh"
    if zh:
        lines = [f"Workspace Memory 体检：{len(rep['checks'])} 项，{rep['errors']} 个错误、{rep['warns']} 个警告"]
        for c in rep["checks"]:
            lines.append(f"  {icon[c['level']]} {c['name']}：{c['detail']}")
        if rep["errors"]:
            lines.append("")
            lines.append("有错误：先修数据一致性，再谈优化。")
        elif rep["warns"]:
            lines.append("")
            lines.append("请按上方警告逐项核对。")
        return "\n".join(lines)
    lines = [f"Workspace Memory doctor: {len(rep['checks'])} checks, {rep['errors']} error(s), {rep['warns']} warning(s)"]
    for c in rep["checks"]:
        lines.append(f"  {icon[c['level']]} {c['name']}: {c['detail']}")
    if rep["errors"]:
        lines.append("")
        lines.append("Errors found: fix data consistency first.")
    elif rep["warns"]:
        lines.append("")
        lines.append("Review the warnings above.")
    return "\n".join(lines)
