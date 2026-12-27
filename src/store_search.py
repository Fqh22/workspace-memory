"""检索域：中文 bigram FTS5 + 确定性路径/通配符匹配 + 重排。

作为 Mixin 组合进 Store；纯本地 SQLite，无外部向量依赖。
"""
from __future__ import annotations

import fnmatch
import re
from typing import Any

import schema

_CJK = re.compile(r"[\u4e00-\u9fff]")
_SEG = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_./\\:@-]+")

# 日志型记忆：又长、又什么都沾一点，RRF 下容易挤掉精炼的决策/事实。
# 值 = (权重, 单次最多占几条)。见 SearchMixin._rerank。
LOG_KINDS = {"changelog": (0.55, 1), "session": (0.75, 2)}
DERIVED_HANDOFF_EXCLUDE_SQL = "NOT (m.kind = 'handoff' AND m.source LIKE 'checkpoint#%')"
WORKSPACE_NAMES = ("工作区", "workspace")
_NOISE_DECAY_KINDS = frozenset({"changelog", "session"})


def tokenize_zh(text: str) -> str:
    """中文 bigram + 英文/数字按词切分，产出空格分隔的 token 串。"""
    out: list[str] = []
    for seg in _SEG.findall(text or ""):
        if _CJK.match(seg):
            if len(seg) == 1:
                out.append(seg)
            else:
                out.extend(seg[i : i + 2] for i in range(len(seg) - 1))
        else:
            out.append(seg.lower())
    return " ".join(out)


def _fts_query(text: str) -> str:
    toks = tokenize_zh(text).split()
    if not toks:
        return ""
    seen: list[str] = []
    for t in toks:
        if t not in seen:
            seen.append(t)
    return " OR ".join(f'"{t}"' for t in seen[:64])


def _norm_rel_path(p: str) -> str:
    s = str(p or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/").lower()


def _glob_matches(pattern: str, target: str) -> bool:
    """Match components. Only a ** component can span directories."""
    parts = target.split("/")
    positions = {0}
    for component in pattern.split("/"):
        if component == "**":
            positions = set(range(min(positions), len(parts) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(parts) and fnmatch.fnmatchcase(parts[i], component)}
        if not positions:
            return False
    return len(parts) in positions


def path_score(patterns: list[str], target_path: str) -> float:
    """Prefer exact files, then specific globs, then directories."""
    target = _norm_rel_path(target_path)
    if not target or not patterns:
        return 0.0
    best = 0.0
    for raw in patterns:
        pat = _norm_rel_path(raw)
        if not pat:
            continue
        if target == pat:
            return 1.0
        specificity = min(len(pat.replace("*", "").replace("?", "")), 150) / 1000
        if any(ch in pat for ch in "*?["):
            if _glob_matches(pat, target):
                best = max(best, 0.7 + specificity)
            elif target.startswith(pat + "/"):
                # Literal bracket segments such as Next.js app/users/[id] still match descendants.
                best = max(best, 0.5 + specificity)
        elif target.startswith(pat + "/"):
            best = max(best, 0.5 + specificity)
    return best


def match_memory_paths(patterns: list[str], target_path: str) -> bool:
    return path_score(patterns, target_path) > 0


class SearchMixin:
    """本地 FTS5 关键词 + 路径绑定决策检索与重排。"""

    def _keyword_search(self, query: str, limit: int, scope="", params=()) -> list[tuple[int, float]]:
        q = _fts_query(query)
        if not q:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT memories_fts.rowid AS mid, bm25(memories_fts) AS s FROM memories_fts "
                "JOIN memories ON memories.id = memories_fts.rowid "
                f"WHERE memories_fts MATCH ? {scope} ORDER BY s, mid DESC LIMIT ?",
                (q, *params, limit * 4),
            ).fetchall()
        return [(int(r["mid"]), float(r["s"])) for r in rows]

    def recall(
        self,
        query: str,
        project: str | None = None,
        limit: int = 8,
        kinds: list[str] | None = None,
        include_superseded: bool = False,
        path: str | None = None,
        record_usage: bool = True,
        include_workspace: bool = False,
        workspace_path: str | None = None,
    ) -> list[Any]:
        """本地检索：FTS5 关键词 + 路径绑定决策（可选继承工作区规则）。"""
        limit = max(1, min(int(limit), 50))
        if project:
            project = self.normalize_project(project)
        with_ws = bool(include_workspace and project and project not in WORKSPACE_NAMES)
        # Filter before ranking. Otherwise a busy sibling project can occupy every candidate slot.
        base_scope = " AND status IN ('active', 'superseded')" if include_superseded else " AND status = 'active'"
        base_params: list[Any] = []
        if kinds:
            base_scope += f" AND kind IN ({','.join('?' * len(kinds))})"
            base_params.extend(kinds)

        scope = base_scope
        params = list(base_params)
        if project:
            if with_ws:
                scope += " AND project IN (?, ?, ?)"
                params.extend([project, *WORKSPACE_NAMES])
            else:
                scope += " AND project = ?"
                params.append(project)

        pool = max(limit * 3, 24)
        q_clean = (query or "").strip()
        kw = self._keyword_search(q_clean, pool, scope, params) if q_clean else []

        RRF_K = 60
        fused: dict[int, float] = {}
        for rank, (mid, _) in enumerate(kw):
            fused[mid] = fused.get(mid, 0.0) + 1.0 / (RRF_K + rank + 1)

        # 路径绑定精准召回（纯本地零向量也能命中）
        path_clean = (path or "").strip()
        if path_clean:
            import json as _json

            psql = "SELECT id, meta_json FROM memories WHERE meta_json LIKE '%\"paths\"%'"
            proj_scope = base_scope + (" AND project = ?" if project else "")
            proj_params = [*base_params, project] if project else list(base_params)
            with self._lock:
                prows = self._conn.execute(psql + proj_scope, proj_params).fetchall()

            proj_path_matched = False
            for pr in prows:
                try:
                    pm = _json.loads(pr["meta_json"] or "{}")
                except ValueError:
                    continue
                pats = pm.get("paths") if isinstance(pm, dict) else None
                score = path_score(pats, path_clean) if isinstance(pats, list) else 0.0
                if score:
                    mid = int(pr["id"])
                    fused[mid] = fused.get(mid, 0.0) + score
                    proj_path_matched = True

            if with_ws:
                ws_scope = base_scope + " AND (project IN (?, ?) OR meta_json LIKE '%\"scope\": \"workspace\"%' OR meta_json LIKE '%\"scope\":\"workspace\"%')"
                ws_params = [*base_params, *WORKSPACE_NAMES]
                with self._lock:
                    wrows = self._conn.execute(psql + ws_scope, ws_params).fetchall()
                ws_path_clean = (workspace_path or "").strip()
                ws_hits: list[tuple[int, float, bool]] = []
                for wr in wrows:
                    try:
                        wm = _json.loads(wr["meta_json"] or "{}")
                    except ValueError:
                        continue
                    if not isinstance(wm, dict) or wm.get("scope") == "project":
                        continue
                    pats = wm.get("paths")
                    if not isinstance(pats, list):
                        continue
                    s1 = path_score(pats, ws_path_clean) if ws_path_clean else 0.0
                    s2 = path_score(pats, path_clean)
                    ws_score = max(s1, s2)
                    if ws_score:
                        is_guardrail = wm.get("priority") == "guardrail"
                        eff = (ws_score * 0.95 + 0.15) if is_guardrail else (ws_score * 0.75)
                        ws_hits.append((int(wr["id"]), eff, is_guardrail))
                ws_hits.sort(key=lambda item: (item[2], item[1]), reverse=True)
                ws_cap = max(1, limit - 1) if proj_path_matched else limit
                for mid, eff, _ in ws_hits[:ws_cap]:
                    fused[mid] = fused.get(mid, 0.0) + eff

        if not fused:
            return []

        ids = list(fused.keys())
        placeholders = ",".join("?" * len(ids))
        sql = f"SELECT * FROM memories WHERE id IN ({placeholders}){scope}"

        with self._lock:
            rows = self._conn.execute(sql, [*ids, *params]).fetchall()

        out = [self._memory_from_row(r, score=fused.get(int(r["id"]), 0.0)) for r in rows]
        out = self._rerank(out, limit, diversify=not kinds)
        if out and record_usage:
            self._touch_usage([m.id for m in out])
        return out

    def _rerank(self, items: list[Any], limit: int, diversify: bool = True) -> list[Any]:
        """对 RRF 结果重排：给日志型/过期/超龄零命中噪声降权，应用 retrieval feedback 因子，并限制日志占比。"""
        from datetime import datetime as _dt

        today = _dt.now().astimezone().date()
        now = _dt.now().astimezone()
        for m in items:
            rule = LOG_KINDS.get(m.kind)
            if rule:
                m.score *= rule[0]
            meta = getattr(m, "meta", None) if isinstance(getattr(m, "meta", None), dict) else {}
            exp_raw = meta.get("expires_at") or meta.get("review_by")
            if meta.get("priority") != "guardrail" and isinstance(exp_raw, str) and exp_raw.strip():
                try:
                    if _dt.strptime(exp_raw.strip()[:10], "%Y-%m-%d").date() < today:
                        m.score *= 0.60
                except ValueError:
                    pass
            if m.kind in _NOISE_DECAY_KINDS and int(getattr(m, "use_count", 0) or 0) == 0:
                created_dt = schema.parse_iso_aware(getattr(m, "created_at", None), ref=now)
                if created_dt is not None and (now - created_dt).total_seconds() / 86400 > 90:
                    m.score *= 0.80
            fb = meta.get("feedback")
            if isinstance(fb, dict):
                net = int(fb.get("helpful") or 0) - int(fb.get("stale") or 0)
                if net > 0:
                    m.score *= min(1.30, 1.0 + 0.08 * net)
                elif net < 0:
                    m.score *= max(0.45, 1.0 + 0.15 * net)
        items.sort(key=lambda m: (m.score, m.updated_at, m.id), reverse=True)
        if not diversify or len(items) <= limit:
            return items[:limit]

        picked: list[Any] = []
        overflow: list[Any] = []
        seen: dict[str, int] = {}
        for m in items:
            rule = LOG_KINDS.get(m.kind)
            if rule:
                cap = max(1, min(rule[1], limit // 3))
                if seen.get(m.kind, 0) >= cap:
                    overflow.append(m)
                    continue
            seen[m.kind] = seen.get(m.kind, 0) + 1
            picked.append(m)
            if len(picked) >= limit:
                break
        for m in overflow:
            if len(picked) >= limit:
                break
            picked.append(m)
        return picked[:limit]

    def _touch_usage(self, ids: list[int]) -> None:
        """累加检索命中次数。失败不影响检索结果。"""
        if not ids:
            return
        ph = ",".join("?" * len(ids))
        try:
            with self._lock:
                self._conn.execute(
                    f"UPDATE memories SET use_count=use_count+1, last_used_at=? WHERE id IN ({ph})",
                    (schema.now_iso(), *ids),
                )
                self._conn.commit()
        except Exception:  # noqa: BLE001
            try:
                self._conn.rollback()
            except Exception:  # noqa: BLE001
                pass
