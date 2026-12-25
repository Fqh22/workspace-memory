"""Health diagnostics for Workspace Memory (schema, indexes, vectors, optional DSH logs)."""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

import envcfg
import projects as projects_mod
import schema

SESSIONS_ROOT = Path.home() / ".dsh" / "sessions"
LOG_DIR = Path(envcfg.get("LOG_DIR") or Path(__file__).resolve().parent.parent / "logs")
AUTO_INJECT_LOG = LOG_DIR / "auto-inject.log"


def _t(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en


def _check(name: str, level: str, detail: str) -> dict[str, Any]:
    return {"name": name, "level": level, "detail": detail}


def _parse_log_ts(line: str) -> datetime | None:
    if not line.startswith("[") or "]" not in line:
        return None
    raw = line[1:line.index("]")].replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _check_auto_inject(store) -> dict[str, Any]:
    name = _t("Auto-inject", "开场自动注入")
    disabled = envcfg.get("AUTO_INJECT").lower() in ("off", "0", "false")
    if disabled:
        return _check(name, "ok", _t(
            "disabled (WORKSPACE_MEMORY_AUTO_INJECT=off)",
            "已关闭（WORKSPACE_MEMORY_AUTO_INJECT=off）",
        ))

    if not AUTO_INJECT_LOG.is_file():
        return _check(name, "warn", _t(
            "logs/auto-inject.log missing: plugin not loaded or no session started yet",
            "没有 logs/auto-inject.log：插件没加载，或这台机器还没开过会话",
        ))

    try:
        lines = AUTO_INJECT_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-800:]
    except OSError as exc:
        return _check(name, "warn", _t(f"cannot read log: {exc}", f"日志读不出来：{exc}"))

    last_ok: datetime | None = None
    for line in reversed(lines):
        if "injected" in line or ("matched" in line and "unmatched" not in line):
            last_ok = _parse_log_ts(line)
            if last_ok:
                break
    if last_ok is None:
        return _check(name, "warn", _t(
            "no successful injection found in logs/auto-inject.log",
            "日志里一次成功注入都没有：检查插件是否启用、logs/auto-inject.log",
        ))

    now = datetime.now(last_ok.tzinfo)
    age_h = (now - last_ok).total_seconds() / 3600
    if envcfg.lang() == "zh":
        human = f"{age_h:.0f} 小时前" if age_h < 48 else f"{age_h / 24:.0f} 天前"
    else:
        human = f"{age_h:.0f}h ago" if age_h < 48 else f"{age_h / 24:.0f}d ago"

    try:
        sessions = store.sessions(limit=1)
        newest_started = sessions[0].get("started_at") if sessions else None
        if newest_started:
            started = datetime.fromisoformat(str(newest_started).replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=last_ok.tzinfo)
            if started > last_ok and (started - last_ok).total_seconds() > 86400:
                return _check(
                    name, "warn",
                    _t(
                        f"last successful injection was {human}, but newer sessions started since (check logs/auto-inject.log)",
                        f"最近一次成功注入是{human}，但之后又有会话开始——链路可能已断（看 logs/auto-inject.log，或重启 DSH）",
                    ),
                )
    except Exception as exc:  # noqa: BLE001
        return _check(name, "warn", _t(
            f"unable to verify recent sessions ({type(exc).__name__})",
            f"无法核对最近会话（{type(exc).__name__}）",
        ))

    level = "warn" if age_h > 24 * 14 else "ok"
    return _check(name, level, _t(
        f"last successful injection {human}" + (" (over 14 days ago)" if level == "warn" else ""),
        f"最近一次成功注入 {human}" + ("（超过 14 天，确认是否还在用）" if level == "warn" else ""),
    ))


def _human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GB"


def _probe_dsh(store, session_probe, checks):
    sess_name = _t("Session log format", "会话日志格式")
    try:
        import archive

        try:
            import zstandard  # noqa: F401

            has_zstd = True
        except Exception:  # noqa: BLE001
            has_zstd = bool(__import__("shutil").which("zstd"))
        if not has_zstd:
            checks.append(_check(sess_name, "warn", _t(
                "zstandard not installed (pip install zstandard) — skipped",
                "缺 zstandard（pip install zstandard，或用项目 .venv 的 python）——本次跳过",
            )))
        else:
            files = sorted(
                SESSIONS_ROOT.glob("*/*/session.v4.jsonl.zstd"),
                key=lambda p: p.stat().st_mtime, reverse=True,
            )[:session_probe]
            parsed = 0
            failed: list[str] = []
            kinds: set[str] = set()
            metrics_ok = 0
            errs: list[str] = []
            for f in files:
                try:
                    sess = archive.parse_session(f)
                except Exception as exc:  # noqa: BLE001
                    sess = None
                    errs.append(f"{type(exc).__name__}: {exc}")
                if not sess:
                    failed.append(f.parent.name[:12])
                    continue
                parsed += 1
                kinds.update((sess.get("ignored") or {}).keys())
                if sess.get("metrics", {}).get("toolCalls") is not None:
                    metrics_ok += 1
            level = "ok" if parsed == len(files) and files else ("warn" if parsed else "error")
            if not files:
                level = "warn"
                detail = _t("no session logs found", "没有找到会话日志（DSH 目录结构变了？）")
            elif envcfg.lang() == "zh":
                detail = f"最近 {len(files)} 个会话解析成功 {parsed} 个"
                if failed:
                    detail += f"，失败 {', '.join(failed[:3])}"
                    if errs:
                        detail += f"（{errs[0][:80]}）"
                if kinds:
                    detail += f"（识别到的注入类型 {len(kinds)} 种）"
            else:
                detail = f"parsed {parsed}/{len(files)} recent sessions"
                if failed:
                    detail += f", failed {', '.join(failed[:3])}"
                    if errs:
                        detail += f" ({errs[0][:80]})"
                if kinds:
                    detail += f" ({len(kinds)} injection kinds recognized)"
            checks.append(_check(sess_name, level, detail))

            if files and parsed and metrics_ok == 0:
                checks.append(_check(
                    _t("Relay metrics", "接力度量"),
                    "warn",
                    _t("no tool/call events found in sessions", "会话里没有 tool/call 事件，指标会是空的"),
                ))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check(sess_name, "warn", _t(
            f"check failed: {type(exc).__name__}: {exc}",
            f"检查失败：{type(exc).__name__}: {exc}",
        )))

    try:
        checks.append(_check_auto_inject(store))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check(_t("Auto-inject", "开场自动注入"), "warn", _t(
            f"check failed: {type(exc).__name__}: {exc}",
            f"检查失败：{type(exc).__name__}: {exc}",
        )))


def run(store, session_probe: int | None = None, verbose: bool = False) -> dict[str, Any]:
    if session_probe is None:
        session_probe = 0 if envcfg.get("DOCTOR_DSH") == "0" else 6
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
        stray_vec = conn.execute(
            "SELECT COUNT(*) c FROM vectors v LEFT JOIN memories m ON m.id=v.memory_id "
            "WHERE m.id IS NULL"
        ).fetchone()["c"]
        dup_active = conn.execute(
            "SELECT project, kind, COUNT(*) c FROM memories "
            "WHERE status='active' AND kind IN ('handoff', 'checkpoint') "
            "GROUP BY project, kind HAVING c > 1"
        ).fetchall()
        stale_vec = conn.execute(
            "SELECT COUNT(*) c FROM vectors v "
            "JOIN memories m ON m.id = v.memory_id "
            "WHERE m.status IN ('superseded', 'archived')"
        ).fetchone()["c"]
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
    checks.append(_check(
        _t("Orphan vectors", "向量孤儿"), "warn" if stray_vec else "ok",
        _t(
            f"{stray_vec} vector(s) without matching memory" if stray_vec else "none",
            f"{stray_vec} 条向量没有对应记忆" if stray_vec else "无",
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
    checks.append(_check(
        _t("Stale vectors", "非活跃向量"), "warn" if stale_vec else "ok",
        _t(
            f"{stale_vec} vector(s) on superseded/archived memories" if stale_vec else "none",
            f"{stale_vec} 条向量挂在已失效/已归档记忆上" if stale_vec else "无",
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

    vec_name = _t("Vector coverage", "向量覆盖")
    try:
        import embed

        if embed.BACKEND == "off":
            err = embed.error()
            if err:
                checks.append(_check(vec_name, "warn", _t(f"disabled ({err})", f"已关闭（{err}）")))
            else:
                checks.append(_check(vec_name, "ok", _t(
                    "disabled (using local FTS5 + path search)",
                    "已关闭，使用本地检索",
                )))
        elif embed.error():
            checks.append(_check(vec_name, "warn", _t(
                f"configuration error: {embed.error()}",
                f"配置异常：{embed.error()}",
            )))
        else:
            missing_vec = store.missing_vectors(embed.MODEL_NAME)
            checks.append(_check(
                vec_name, "warn" if missing_vec else "ok",
                _t(
                    f"{len(missing_vec)} active memories missing vectors ({embed.MODEL_NAME})"
                    if missing_vec else f"all active memories embedded ({embed.MODEL_NAME})",
                    f"{len(missing_vec)} 条生效记忆没有当前模型的向量（{embed.MODEL_NAME}）"
                    if missing_vec else f"全部已向量化（{embed.MODEL_NAME}）",
                ),
            ))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check(vec_name, "warn", _t(
            f"check failed: {type(exc).__name__}: {exc}",
            f"检查失败：{type(exc).__name__}: {exc}",
        )))

    if session_probe > 0:
        _probe_dsh(store, session_probe, checks)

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
