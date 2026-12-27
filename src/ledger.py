"""Decision evolution ledger and paused-project reopen brief."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import envcfg
import freshness as freshness_mod
import projects as projects_mod


def _parse_exp_date(meta: dict[str, Any]) -> tuple[str, bool]:
    raw = meta.get("expires_at") or meta.get("review_by")
    if not isinstance(raw, str) or not raw.strip():
        return "", False
    exp_s = raw.strip()[:10]
    try:
        expired = datetime.strptime(exp_s, "%Y-%m-%d").date() < datetime.now().astimezone().date()
    except ValueError:
        return exp_s, False
    return exp_s, expired


def _row_meta(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def decision_ledger(
    store: Any,
    project: str | None = None,
    *,
    include_superseded: bool = True,
    only_revisit: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """Build decision/pitfall evolution chains with expiry and revisit_when annotations."""
    norm_proj = store.normalize_project(project) if project else None
    clauses = ["kind IN ('decision', 'pitfall', 'fact', 'todo', 'note')"] if include_superseded else ["kind IN ('decision', 'pitfall')", "status = 'active'"]
    params: list[Any] = []
    if norm_proj:
        clauses.append("project = ?")
        params.append(norm_proj)
    if include_superseded:
        clauses.append("status IN ('active', 'superseded', 'archived')")
    sql = (
        "SELECT id, project, kind, title, content, status, meta_json, created_at, updated_at, "
        "superseded_by, use_count FROM memories WHERE "
        + " AND ".join(clauses)
        + " ORDER BY id DESC"
    )
    with store._lock:
        rows = store._conn.execute(sql, params).fetchall()

    by_id: dict[int, dict[str, Any]] = {}
    replaces: dict[int, list[int]] = {}
    for r in rows:
        mid = int(r["id"])
        meta = _row_meta(r["meta_json"])
        exp_s, is_exp = _parse_exp_date(meta)
        sup_by = int(r["superseded_by"]) if r["superseded_by"] is not None else None
        if sup_by is not None:
            replaces.setdefault(sup_by, []).append(mid)
        by_id[mid] = {
            "id": mid,
            "project": r["project"],
            "kind": r["kind"],
            "title": r["title"],
            "content": r["content"],
            "status": r["status"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
            "useCount": int(r["use_count"] or 0),
            "supersededBy": sup_by,
            "expiresAt": exp_s or None,
            "expired": is_exp,
            "revisitWhen": str(meta.get("revisit_when") or "").strip() or None,
            "scope": str(meta.get("scope") or "project"),
            "priority": str(meta.get("priority") or "normal"),
            "paths": list(meta.get("paths") or []) if isinstance(meta.get("paths"), list) else [],
        }

    def _collect_chain(head_id: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[int] = {head_id}
        stack = list(sorted(replaces.get(head_id, ()), reverse=True))
        while stack:
            cur = stack.pop(0)
            if cur in seen or cur not in by_id:
                continue
            seen.add(cur)
            node = by_id[cur]
            out.append({
                "id": node["id"],
                "title": node["title"],
                "status": node["status"],
                "createdAt": node["createdAt"],
            })
            stack.extend(sorted(replaces.get(cur, ()), reverse=True))
        return out

    active_heads = [
        by_id[mid] for mid in sorted(by_id, reverse=True)
        if by_id[mid]["status"] == "active" and by_id[mid]["kind"] in ("decision", "pitfall")
    ]
    expired_total = sum(1 for it in active_heads if it["expired"])
    revisit_total = sum(1 for it in active_heads if it["revisitWhen"])
    if only_revisit:
        filtered = [it for it in active_heads if it["expired"] or it["revisitWhen"]]
        filtered.sort(key=lambda it: (1 if it["expired"] else 0, it["id"]), reverse=True)
    else:
        filtered = active_heads
    cap = max(1, min(int(limit), 200))
    items: list[dict[str, Any]] = [
        {**entry, "replaces": (_collect_chain(entry["id"]) if include_superseded else [])}
        for entry in filtered[:cap]
    ]

    zh = envcfg.lang() == "zh"
    header = (
        f"决策演进账本（{norm_proj or '全部项目'}）：{len(items)} 条"
        if zh else
        f"Decision Ledger ({norm_proj or 'all projects'}): {len(items)} item(s)"
    )
    lines = [header]
    if not items:
        lines.append("（无匹配记录）" if zh else "(no matching entries)")
    for it in items:
        tags: list[str] = [it["kind"]]
        if it["scope"] == "workspace":
            tags.append("workspace")
        if it["priority"] == "guardrail":
            tags.append("guardrail")
        if it["expired"]:
            tags.append(f"expired:{it['expiresAt']}")
        elif it["expiresAt"]:
            tags.append(f"review:{it['expiresAt']}")
        lines.append(f"- #{it['id']} [{it['project']}] ({', '.join(tags)}) {it['title']}")
        if it["revisitWhen"]:
            lbl = "重估条件" if zh else "revisit_when"
            lines.append(f"  {lbl}: {it['revisitWhen']}")
        if it["paths"]:
            lines.append(f"  paths: {', '.join(it['paths'][:5])}")
        if it["replaces"]:
            prev_s = ", ".join(f"#{p['id']} {p['title'][:28]}" for p in it["replaces"][:3])
            lbl = "替代旧记录" if zh else "supersedes"
            lines.append(f"  {lbl}: {prev_s}")

    return {
        "ok": True,
        "project": norm_proj,
        "count": len(items),
        "expiredCount": expired_total,
        "revisitCount": revisit_total,
        "items": items,
        "text": "\n".join(lines),
    }


def reopen_brief(
    store: Any,
    project: str,
    *,
    worktree: str | None = None,
    budget_tokens: int = 1500,
) -> dict[str, Any]:
    """Assemble a concise reopen brief for resuming a paused or long-idle project."""
    norm = store.normalize_project(project)
    pub = store.publish_state(norm)
    published, rev = store.published_handoff(norm)
    pack = store.handoff_pack(norm, budget_tokens=max(200, min(6000, int(budget_tokens))))
    snap = store.get_snapshot(norm, rev) if rev and rev != projects_mod.MISSING_REVISION else None
    target_dir: Path | None = None
    if worktree and isinstance(worktree, str) and worktree.strip():
        res = projects_mod.resolve_project(norm, worktree, strict_nested_git=False)
        if res["status"] == "ok" and res["worktree"] is not None:
            target_dir = res["worktree"]
    if target_dir is None:
        target_dir = projects_mod.project_dir(norm)
    tracked = [
        (it.get("path") if isinstance(it, dict) else str(it)).strip()
        for it in (((snap or {}).get("checkpoint_meta") or {}).get("files") or [])
        if (it.get("path") if isinstance(it, dict) else str(it)).strip()
    ]
    fresh = freshness_mod.evaluate_freshness(snap, target_dir, tracked_files=tracked)
    claims = store.active_claims(norm, limit=3)
    expired_claims = store.recent_expired_claims(norm, limit=3)
    cp = store.get_checkpoint(norm)
    open_questions = list((cp.meta or {}).get("open_questions") or []) if cp and isinstance(cp.meta, dict) else []
    ledger_revisit = decision_ledger(store, norm, include_superseded=True, only_revisit=True, limit=10)
    ledger_all = decision_ledger(store, norm, include_superseded=True, only_revisit=False, limit=8)

    zh = envcfg.lang() == "zh"
    lines = [f"=== {'重启简报' if zh else 'Reopen Brief'} · {norm} ==="]
    pub_line = freshness_mod.format_publish_status(pub) or (
        f"发布状态：✓ {pub['state']}" if zh else f"Publish status: ✓ {pub['state']}"
    )
    lines.append(pub_line)
    lines.extend(freshness_mod.format_tail(fresh, claims, expired_claims=expired_claims))
    if open_questions:
        lines += ["", "未决问题" if zh else "Open questions"]
        lines.extend(f"- {q}" for q in open_questions[:5])
    shown_ids: set[int] = set()
    if ledger_revisit["items"]:
        lines += ["", "待复审 / 附带重估条件的决策" if zh else "Decisions to revisit / expired"]
        for it in ledger_revisit["items"][:6]:
            shown_ids.add(it["id"])
            tag = f" [expired {it['expiresAt']}]" if it["expired"] else ""
            lines.append(f"- #{it['id']} {it['title']}{tag}")
            if it["revisitWhen"]:
                lines.append(f"  {'重估条件' if zh else 'revisit_when'}: {it['revisitWhen']}")
    extra_recent = [it for it in ledger_all["items"] if it["id"] not in shown_ids]
    if extra_recent:
        lines += ["", "近期关键决策与踩坑" if zh else "Recent decisions & pitfalls"]
        for it in extra_recent[:5]:
            chain_note = f" (replaces {len(it['replaces'])})" if it["replaces"] else ""
            lines.append(f"- #{it['id']} ({it['kind']}) {it['title']}{chain_note}")
    lines += ["", "上次停在哪里" if zh else "Last recorded state", pack["text"].strip()]
    if not published and not cp:
        lines.append("（该项目暂无交接卡或 checkpoint）" if zh else "(No HANDOFF.md or checkpoint recorded yet.)")

    return {
        "ok": True,
        "project": norm,
        "publishState": pub,
        "freshness": fresh,
        "openQuestions": open_questions,
        "claims": claims,
        "expiredClaims": expired_claims,
        "revisitDecisions": ledger_revisit["items"],
        "recentDecisions": ledger_all["items"],
        "packEstTokens": pack["estTokens"],
        "text": "\n".join(lines),
    }
