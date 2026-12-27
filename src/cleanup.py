"""清理：把「价值随时间衰减」和「价值本来就不高」的信息收起来。

**默认不删，只归档。** `status='archived'` 的记录检索、pack、recent 全都看不到，
但行还在、能 restore。真要腾空间才用 `--purge` 硬删。

## 清理的判断依据（按可信度排序）

1. **时效**：会话摘要是最快贬值的东西。30 天后如果项目已经有 checkpoint，
   它就只是"当时聊过什么"的考古材料，不该再占检索和 pack 的位置。
2. **结构位置**：失效的交接卡、被取代的 checkpoint 是纯历史链，每个项目留最近几张就够。
3. **使用情况**：`use_count` 记录了每条记忆被检索命中过几次。
   "写了 60 天、一次都没被召回"是比年龄更硬的证据——但它不能单独作为删除理由，
   所以这里只用来生成提醒，不用来自动作废。
4. **孤儿**：目录已经不存在、且很久没更新的项目，只在报告里列出，等人工决定。

阈值全部可改，且 `--dry-run` 是默认行为。
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import envcfg
import schema


def _t(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en

DEFAULT_POLICY: dict[str, Any] = {
    "session_days": 30,     # 项目已有 checkpoint 时，session 摘要的保留天数
    "changelog_days": 60,   # 零命中 changelog 超过该天数纳入清理候选（超过 hard_days 无论命中都归档）
    "hard_days": 90,        # 不管有没有 checkpoint，超过这个天数都归档
    "keep_handoffs": 3,     # 每个项目保留最近几张失效交接卡
    "keep_superseded": 5,   # 每个项目保留最近几条失效 checkpoint
    "draft_days": 7,        # 草稿超过这么多天没人确认就作废
    "purge_days": 180,      # archived 超过这么多天，允许 --purge 硬删
}

# 这些 kind 是"支撑当前状态"的，不参与时效清理
PROTECTED_KINDS = ("handoff", "checkpoint", "baseline")
_TEST_NOISE_PREFIXES = ("【自检】", "[self-test]", "[selftest]")


def _age_days(iso: str | None) -> float | None:
    now = datetime.now().astimezone()
    dt = schema.parse_iso_aware(iso, ref=now)
    if dt is None:
        return None
    return (now - dt).total_seconds() / 86400


def _has_checkpoint(conn: sqlite3.Connection, project: str) -> bool:
    r = conn.execute(
        "SELECT 1 FROM memories WHERE project=? AND kind='checkpoint' AND status='active' LIMIT 1",
        (project,),
    ).fetchone()
    return bool(r)


def _scan(store, *, kinds: list[str] | None = None, status: str | None = None) -> list[Any]:
    from store import Memory

    sql = "SELECT * FROM memories WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        params.extend(kinds)
    sql += " ORDER BY updated_at DESC, id DESC"
    with store._lock:
        rows = store._conn.execute(sql, params).fetchall()
    return [Memory.from_row(r) for r in rows]


def plan(store=None, **overrides: Any) -> dict[str, Any]:
    """算出候选，不写库。返回 {candidates, stats}。"""
    if store is None:
        raise TypeError("plan() 需要 store")

    policy = dict(DEFAULT_POLICY)
    policy.update({k: v for k, v in overrides.items() if v is not None})
    candidates: list[dict[str, Any]] = []

    def add(rec, reason: str, detail: str) -> None:
        candidates.append({
            "id": int(rec.id),
            "project": rec.project,
            "kind": rec.kind,
            "status": rec.status,
            "title": rec.title,
            "chars": len(rec.content or ""),
            "created_at": rec.created_at,
            "ageDays": round(_age_days(rec.created_at) or 0, 1),
            "useCount": int(rec.use_count or 0),
            "reason": reason,
            "detail": detail,
        })

    # 1) 会话摘要：先用"项目已有 checkpoint"降级，再用硬时限兜底
    cp_projects = {r.project for r in _scan(store, kinds=["checkpoint"], status="active")}
    for r in _scan(store, kinds=["session"], status="active"):
        age = _age_days(r.created_at) or 0
        if age >= policy["hard_days"]:
            add(r, "session-old", _t(f"session summary older than {age:.0f} day(s)", f"{age:.0f} 天前的会话摘要"))
        elif age >= policy["session_days"] and r.project in cp_projects:
            add(r, "session-stale", _t(
                f"{age:.0f} day(s) old, project already has an active checkpoint",
                f"{age:.0f} 天前，且项目已有 checkpoint",
            ))

    # 1b) changelog 日志：超 hard_days 或超 changelog_days 且零命中 → changelog-old
    for r in _scan(store, kinds=["changelog"], status="active"):
        age = _age_days(r.created_at) or 0
        if age >= policy["hard_days"]:
            add(r, "changelog-old", _t(f"changelog older than {age:.0f} day(s)", f"{age:.0f} 天前的变更流水"))
        elif age >= policy["changelog_days"] and int(r.use_count or 0) == 0:
            add(r, "changelog-old", _t(
                f"unused changelog older than {age:.0f} day(s)",
                f"{age:.0f} 天前且从未命中的变更流水",
            ))

    # 2) 失效交接卡：每项目只留最近 N 张
    seen: dict[str, int] = {}
    for r in _scan(store, kinds=["handoff"], status="superseded"):
        seen[r.project] = seen.get(r.project, 0) + 1
        if seen[r.project] > policy["keep_handoffs"]:
            add(r, "handoff-history", _t(
                f"superseded handoff #{seen[r.project]} (keeping latest {policy['keep_handoffs']})",
                f"第 {seen[r.project]} 张失效卡（保留最近 {policy['keep_handoffs']} 张）",
            ))

    # 3) 失效 checkpoint：每项目只留最近 N 条（排除草稿历史，避免草稿挤掉正式 checkpoint）
    seen = {}
    for r in _scan(store, kinds=["checkpoint"], status="superseded"):
        r_meta = getattr(r, "meta", None) or {}
        r_src = str(getattr(r, "source", "") or "")
        if (isinstance(r_meta, dict) and r_meta.get("draft")) or "draft" in r_src or r_src.endswith("-stop"):
            continue
        seen[r.project] = seen.get(r.project, 0) + 1
        if seen[r.project] > policy["keep_superseded"]:
            add(r, "checkpoint-history", _t(
                f"superseded checkpoint #{seen[r.project]}",
                f"第 {seen[r.project]} 条失效状态",
            ))

    # 4) 过期草稿：按最近刷新时间 updated_at 判定
    for r in _scan(store, kinds=["checkpoint"], status="draft"):
        age = _age_days(r.updated_at or r.created_at) or 0
        if age >= policy["draft_days"]:
            add(r, "draft-expired", _t(
                f"unconfirmed draft ({age:.0f} day(s) old)",
                f"{age:.0f} 天未确认的草稿",
            ))

    # 5) 提醒但不自动动：长期零命中的普通记忆
    cutoff = _iso_days_ago(policy["hard_days"])
    never = [
        r for r in _scan(store, status="active")
        if r.kind not in PROTECTED_KINDS and r.use_count == 0 and r.created_at < cutoff
    ]
    never.sort(key=lambda r: (-len(r.content or ""), int(r.id)))
    never_items = [
        {
            "id": int(r.id),
            "project": r.project,
            "kind": r.kind,
            "title": r.title,
            "chars": len(r.content or ""),
            "ageDays": round(_age_days(r.created_at) or 0, 1),
            "created_at": r.created_at,
        }
        for r in never[:20]
    ]

    # 5b) 负向检索反馈（stale > helpful）：默认只提醒，传 include_stale_feedback=True 纳入候选
    stale_feedback: list[dict[str, Any]] = []
    include_stale_fb = bool(overrides.get("include_stale_feedback"))
    for r in _scan(store, status="active"):
        if r.kind in PROTECTED_KINDS:
            continue
        meta = getattr(r, "meta", None) or {}
        fb = meta.get("feedback") if isinstance(meta, dict) else None
        if not isinstance(fb, dict):
            continue
        helpful_n = int(fb.get("helpful") or 0)
        stale_n = int(fb.get("stale") or 0)
        if stale_n > helpful_n:
            stale_feedback.append({
                "id": int(r.id),
                "project": r.project,
                "kind": r.kind,
                "title": r.title,
                "helpful": helpful_n,
                "stale": stale_n,
            })
            if include_stale_fb:
                add(r, "stale-feedback", _t(
                    f"negative retrieval feedback (stale={stale_n} > helpful={helpful_n})",
                    f"检索反馈偏负（stale={stale_n} > helpful={helpful_n}）",
                ))

    # 6) 路径已消失的绑定决策（默认只提醒；传 include_stale_paths=True 时纳入候选归档）
    import projects as projects_mod

    stale_paths: list[dict[str, Any]] = []
    include_stale = bool(overrides.get("include_stale_paths"))
    for r in _scan(store, kinds=["decision", "pitfall"], status="active"):
        meta = getattr(r, "meta", None) or {}
        raw_paths = meta.get("paths") if isinstance(meta, dict) else None
        if not isinstance(raw_paths, list) or not raw_paths:
            continue
        concrete = [str(p).strip() for p in raw_paths if isinstance(p, str) and p.strip() and not any(c in p for c in "*?[")]
        globs = [str(p).strip() for p in raw_paths if isinstance(p, str) and p.strip() and any(c in p for c in "*?[")]
        if not concrete:
            continue
        root = projects_mod.project_dir(r.project)
        if root is None or not root.is_dir():
            continue
        root_res = root.resolve()
        # Conservatively preserve if any path is absolute, escapes project root, or any glob matches/errors.
        uncertain = False
        for p in (*concrete, *globs):
            if Path(p).is_absolute():
                uncertain = True
                break
        if uncertain:
            continue
        for g in globs:
            try:
                # Literal bracket path (e.g. Next.js app/users/[id]/page.tsx) takes precedence over globbing.
                if "[" in g and "*" not in g and "?" not in g:
                    lit = (root / g).resolve()
                    if lit.is_relative_to(root_res) and lit.exists():
                        uncertain = True
                        break
                if any(root.glob(g)):
                    uncertain = True
                    break
            except (OSError, ValueError):
                uncertain = True
                break
        if uncertain:
            continue
        all_missing = True
        for p in concrete:
            try:
                target = (root / p).resolve()
                if not target.is_relative_to(root_res) or target.exists():
                    all_missing = False
                    break
            except (OSError, ValueError):
                all_missing = False
                break
        if all_missing:
            stale_paths.append({"id": int(r.id), "project": r.project, "title": r.title, "paths": concrete})
            if include_stale:
                add(r, "path-missing", _t(
                    f"bound path(s) no longer exist: {', '.join(concrete[:3])}",
                    f"绑定路径已不存在：{', '.join(concrete[:3])}",
                ))

    # 6b) 过期未复审 & 自检残留噪点（默认只提醒，传 include_expired/include_test_noise 纳入归档候选）
    expired_review: list[dict[str, Any]] = []
    test_noise: list[dict[str, Any]] = []
    include_expired = bool(overrides.get("include_expired"))
    include_test_noise = bool(overrides.get("include_test_noise"))
    today_date = datetime.now().astimezone().date()
    for r in _scan(store, status="active"):
        if r.kind in PROTECTED_KINDS:
            continue
        title_s = str(r.title or "").strip()
        if title_s.lower().startswith(_TEST_NOISE_PREFIXES):
            test_noise.append({"id": int(r.id), "project": r.project, "kind": r.kind, "title": title_s})
            if include_test_noise:
                add(r, "test-noise", _t(
                    "self-test residue left active in memory",
                    "残留在生效记忆中的自检测试条目",
                ))
        meta = getattr(r, "meta", None) or {}
        raw_exp = (meta.get("expires_at") or meta.get("review_by")) if isinstance(meta, dict) else None
        if isinstance(raw_exp, str) and raw_exp.strip():
            try:
                exp_date = datetime.strptime(raw_exp.strip()[:10], "%Y-%m-%d").date()
                overdue = (today_date - exp_date).days
                if overdue > 30:
                    expired_review.append({
                        "id": int(r.id),
                        "project": r.project,
                        "kind": r.kind,
                        "title": title_s,
                        "expiresAt": raw_exp.strip()[:10],
                        "overdueDays": overdue,
                    })
                    if include_expired:
                        add(r, "expired-review", _t(
                            f"expired {overdue} day(s) ago ({raw_exp.strip()[:10]}) without review",
                            f"已过期 {overdue} 天未复审（{raw_exp.strip()[:10]}）",
                        ))
            except ValueError:
                pass

    # 去重（同一条可能同时命中多条规则，保留第一条）
    uniq: dict[int, dict[str, Any]] = {}
    for c in candidates:
        uniq.setdefault(c["id"], c)
    items = sorted(uniq.values(), key=lambda c: (-c["chars"], c["id"]))

    by_reason: dict[str, int] = {}
    for c in items:
        by_reason[c["reason"]] = by_reason.get(c["reason"], 0) + 1

    return {
        "policy": policy,
        "candidates": items,
        "stats": {
            "count": len(items),
            "chars": sum(c["chars"] for c in items),
            "byReason": by_reason,
        },
        "neverUsedOld": {
            "count": len(never),
            "chars": sum(len(r.content or "") for r in never),
            "items": never_items,
            "note": _t(
                f"Active ordinary memories older than {policy['hard_days']} days with zero recall hits (notice only, not auto-archived)",
                f"{policy['hard_days']} 天以上、一次没被检索命中过的普通记忆（只提醒，不自动归档）",
            ),
        },
        "staleFeedback": {
            "count": len(stale_feedback),
            "items": stale_feedback[:20],
            "note": _t(
                "Active memories rated stale more often than helpful (pass --stale-feedback to include as archive candidates)",
                "被标记为 stale 次数多于 helpful 的生效记忆（传 --stale-feedback 可纳入归档候选）",
            ),
        },
        "stalePaths": {
            "count": len(stale_paths),
            "items": stale_paths[:20],
            "note": _t(
                "Decisions/pitfalls whose concrete bound paths no longer exist (pass --stale-paths to include them as archive candidates)",
                "绑定具体路径已全部不存在的决策/踩坑（传 --stale-paths 可纳入归档候选）",
            ),
        },
        "expiredReview": {
            "count": len(expired_review),
            "items": expired_review[:20],
            "note": _t(
                "Active memories expired >30 days ago (pass --include-expired to include as archive candidates)",
                "已过期超过 30 天未复审的生效记忆（传 --include-expired 可纳入归档候选）",
            ),
        },
        "testNoise": {
            "count": len(test_noise),
            "items": test_noise[:20],
            "note": _t(
                "Self-test residue active in memory (pass --include-test-noise to include as archive candidates)",
                "残留在生效记忆中的自检测试条目（传 --include-test-noise 可纳入归档候选）",
            ),
        },
    }


def _iso_days_ago(days: float) -> str:
    from datetime import timedelta

    return (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")


def backup(store) -> str:
    """动手前先拷一份整库。用 sqlite backup API，WAL 会一起合并。"""
    ts = time.strftime("%Y%m%d-%H%M%S")
    dest = store.db_path.parent / "backup" / f"cleanup-{ts}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(store.db_path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return str(dest)


def apply(store, result: dict[str, Any], drop_vectors: bool = True) -> dict[str, Any]:
    """执行 plan 的结果。先备份，再软删除。"""
    items = result.get("candidates") or []
    if not items:
        return {"archived": 0, "backup": None}

    path = backup(store)
    ids = [c["id"] for c in items]
    draft_ids = [c["id"] for c in items if c["reason"] == "draft-expired"]
    normal_ids = [i for i in ids if i not in set(draft_ids)]

    with store._lock:
        conn = store._conn
        ts = _iso_now()
        try:
            if normal_ids:
                for i in range(0, len(normal_ids), 400):
                    chunk = normal_ids[i : i + 400]
                    ph = ",".join("?" * len(chunk))
                    conn.execute(
                        f"UPDATE memories SET status='archived', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    if drop_vectors:
                        conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                store._fts_delete_many(normal_ids)
            if draft_ids:
                for i in range(0, len(draft_ids), 400):
                    chunk = draft_ids[i : i + 400]
                    ph = ",".join("?" * len(chunk))
                    conn.execute(
                        f"UPDATE memories SET status='archived', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    if drop_vectors:
                        conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                store._fts_delete_many(draft_ids)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"archived": len(normal_ids), "draftsDropped": len(draft_ids), "backup": path}


def purge(store, days: int | None = None) -> dict[str, Any]:
    """硬删 archived 超过 N 天的记录（连同 FTS 与向量）。不可恢复，先备份。"""
    days = DEFAULT_POLICY["purge_days"] if days is None else int(days)
    cutoff = _iso_days_ago(days)
    with store._lock:
        rows = store._conn.execute(
            "SELECT id FROM memories WHERE status='archived' AND updated_at < ?", (cutoff,)
        ).fetchall()
    ids = [int(r["id"]) for r in rows]
    if not ids:
        return {"deleted": 0, "backup": None}

    path = backup(store)
    with store._lock:
        conn = store._conn
        try:
            store._fts_delete_many(ids)
            for i in range(0, len(ids), 400):
                chunk = ids[i : i + 400]
                ph = ",".join("?" * len(chunk))
                conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                # 会话台账里还指着这条记忆的话一并断掉，否则 memory_id 指向已删除的行
                conn.execute(f"UPDATE sessions SET memory_id=NULL WHERE memory_id IN ({ph})", chunk)
                conn.execute(f"DELETE FROM memories WHERE id IN ({ph})", chunk)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"deleted": len(ids), "backup": path}


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def format_plan(result: dict[str, Any]) -> str:
    st = result["stats"]
    zh = envcfg.lang() == "zh"
    lines = (
        [
            f"清理计划：{st['count']} 条候选，约 {st['chars'] / 1024:.1f} KB",
            "（默认只归档不删除；加 --apply 执行，--purge 才硬删）",
        ]
        if zh else
        [
            f"Cleanup plan: {st['count']} candidate(s), ~{st['chars'] / 1024:.1f} KB",
            "(Soft-archives by default; pass --apply to execute, --purge to hard-delete.)",
        ]
    )
    if st["byReason"]:
        lines.append("")
        for reason, n in sorted(st["byReason"].items(), key=lambda x: -x[1]):
            lines.append(f"  · {reason}: {n} 条" if zh else f"  - {reason}: {n}")
    for c in result["candidates"][:15]:
        if zh:
            lines.append(
                f"  [{c['reason']}] {c['project']} / {c['kind']} #{c['id']} "
                f"{c['title'][:32]}（{c['chars']} 字，{c['ageDays']} 天，命中 {c['useCount']} 次）"
            )
        else:
            lines.append(
                f"  [{c['reason']}] {c['project']} / {c['kind']} #{c['id']} "
                f"{c['title'][:32]} ({c['chars']} chars, {c['ageDays']}d, {c['useCount']} hits)"
            )
    if len(result["candidates"]) > 15:
        lines.append(
            f"  …另有 {len(result['candidates']) - 15} 条"
            if zh else f"  ...and {len(result['candidates']) - 15} more"
        )
    nu = result.get("neverUsedOld") or {}
    if nu.get("count"):
        lines.append("")
        lines.append(
            f"提醒：{nu['note']} —— {nu['count']} 条 / {nu['chars'] / 1024:.1f} KB"
            if zh else f"Notice: {nu['note']} — {nu['count']} item(s) / {nu['chars'] / 1024:.1f} KB"
        )
        for it in (nu.get("items") or [])[:5]:
            if zh:
                lines.append(f"  · #{it['id']} {it['project']} / {it['kind']} {it['title'][:32]}（{it['chars']} 字，{it['ageDays']} 天）")
            else:
                lines.append(f"  - #{it['id']} {it['project']} / {it['kind']} {it['title'][:32]} ({it['chars']} chars, {it['ageDays']}d)")
    sf = result.get("staleFeedback") or {}
    if sf.get("count"):
        lines.append("")
        lines.append(
            f"提醒：{sf['note']} —— {sf['count']} 条"
            if zh else f"Notice: {sf['note']} — {sf['count']} item(s)"
        )
        for it in (sf.get("items") or [])[:5]:
            lines.append(
                f"  · #{it['id']} {it['project']} / {it['kind']} {it['title'][:32]} (stale={it['stale']}, helpful={it['helpful']})"
                if zh else
                f"  - #{it['id']} {it['project']} / {it['kind']} {it['title'][:32]} (stale={it['stale']}, helpful={it['helpful']})"
            )
    sp = result.get("stalePaths") or {}
    if sp.get("count"):
        lines.append("")
        lines.append(
            f"提醒：{sp['note']} —— {sp['count']} 条"
            if zh else f"Notice: {sp['note']} — {sp['count']} item(s)"
        )
    er = result.get("expiredReview") or {}
    if er.get("count"):
        lines.append("")
        lines.append(
            f"提醒：{er['note']} —— {er['count']} 条"
            if zh else f"Notice: {er['note']} — {er['count']} item(s)"
        )
    tn = result.get("testNoise") or {}
    if tn.get("count"):
        lines.append("")
        lines.append(
            f"提醒：{tn['note']} —— {tn['count']} 条"
            if zh else f"Notice: {tn['note']} — {tn['count']} item(s)"
        )
    return "\n".join(lines)
