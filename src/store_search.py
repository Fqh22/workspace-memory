"""检索域：中文 bigram FTS5 + 确定性路径/通配符匹配 + 重排。

作为 Mixin 组合进 Store；纯本地 SQLite，无外部向量依赖。
"""
from __future__ import annotations

from contextlib import closing
import fnmatch
import json
import re
from typing import Any

import schema

tokenize_zh = schema.tokenize_zh
_CJK = re.compile(r"[\u4e00-\u9fff]")
_ALNUM_SPLIT_RE = re.compile(r"[^A-Za-z0-9]+")
_IDENTIFIER = re.compile(r"[a-z][A-Z]|[A-Za-z]\d{3,}|[A-Za-z0-9]_[A-Za-z0-9]")
_TECH_CHAR_RE = re.compile(r"[_./\\:@-]|[0-9]")

# Minimal generic functional/interrogative stopwords (no domain/business terms).
_QUERY_STOPWORDS = frozenset({
    "如何", "怎么", "怎样", "为何", "为什", "什么", "哪些", "哪个", "是否", "能否",
    "可以", "应该", "需要", "一下", "一个", "这个", "那个", "这些", "那些", "问题",
    "配置", "项目", "优化", "解决", "处理", "方案", "方法", "方式", "情况", "时候",
    "关于", "以及", "或者", "如果", "但是", "因为", "所以", "目前", "现在", "进行",
    "使用", "出现", "导致", "为什么",
    "how", "what", "why", "when", "where", "which", "who", "the", "and", "for",
    "with", "from", "this", "that", "does", "can", "should", "config", "issue",
    "problem", "project", "is", "are", "was", "were", "do", "did", "a", "an",
    "to", "in", "of", "on", "it", "or", "be", "i", "we", "our", "my", "please",
})

# 日志型记忆：又长、又什么都沾一点，RRF 下容易挤掉精炼的决策/事实。
# 值 = (权重, 单次最多占几条)。见 SearchMixin._rerank。
LOG_KINDS = {"changelog": (0.55, 1), "session": (0.75, 2)}
DERIVED_HANDOFF_EXCLUDE_SQL = "NOT (m.kind = 'handoff' AND m.source LIKE 'checkpoint#%')"
WORKSPACE_NAMES = ("工作区", "workspace")
# Legacy shared rows have no explicit scope. Keep project-only rows private
# on every lookup route, including direct-ID reads after a hook preview.
WITH_WORKSPACE_SQL = """ AND (project = ? OR (project IN (?, ?) AND
    CASE WHEN json_valid(meta_json) THEN coalesce(json_extract(meta_json, '$.scope'), 'workspace')='workspace'
    ELSE 0 END))"""
_NOISE_DECAY_KINDS = frozenset({"changelog", "session"})


def _is_high_signal_token(tok: str) -> bool:
    """Technical identifiers, error codes, paths, numbers, or >=4-char Latin tokens."""
    if not tok or _CJK.search(tok):
        return False
    return bool(_TECH_CHAR_RE.search(tok)) or len(tok) >= 4


def analyze_query(text: str) -> dict[str, Any]:
    """Extract deduplicated tokens, informative terms, high-signal terms, and 4-grams."""
    # Expand CamelCase only while indexing. Querying UnknownServerError must
    # not turn into an OR of "server" and "error" on unrelated records.
    words = tokenize_zh(text, expand_camel=False).split()
    tokens = list(dict.fromkeys(t for t in words if _CJK.match(t) or re.search("[a-z0-9]", t)))
    terms = [t for t in tokens if t not in _QUERY_STOPWORDS][:64]
    if not terms and len(tokens) == 1:
        terms = tokens  # A deliberate single-word lookup such as "config".
    identifiers = {w.lower() for w in re.findall(r"[A-Za-z0-9_./\\:@-]+", text) if _IDENTIFIER.search(w)}
    english_sentence = len(terms) >= 3 and all(not _CJK.match(t) for t in terms)
    return {
        "informative": terms,
        "informative_set": set(terms),
        "identifiers": identifiers.intersection(terms),
        "high_signal": {t for t in terms if _is_high_signal_token(t)
                        and (not english_sentence or t in identifiers or _TECH_CHAR_RE.search(t))},
        "phrases": set(re.findall(r"(?=(\w{4}))", text.casefold())) if len(terms) >= 8 else set(),
    }


def passes_relevance(qinfo: dict[str, Any], evidence_text: str, *, strict: bool = False,
                     title: str = "") -> tuple[bool, int]:
    """Require corroboration for weak matches, especially in automatic excerpts."""
    terms = qinfo["informative_set"]
    # Avoid reconstructing every bigram of every candidate, including long logs.
    matched = {t for t in terms if _CJK.match(t) and len(t) == 2 and t in evidence_text}
    if not strict and len(matched) >= 3:
        return True, len(matched)
    latin = [t for t in terms if not _CJK.match(t)]
    if latin:
        # unicode61 treats punctuation as word boundaries, even inside a quoted phrase.
        words = " " + " ".join(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", tokenize_zh(evidence_text))) + " "
        matched.update(t for t in latin if " " + _ALNUM_SPLIT_RE.sub(" ", t).strip() + " " in words)
        if strict and qinfo["identifiers"] and not qinfo["identifiers"] & matched:
            return False, len(matched)
    if any(len(t) == 1 and _CJK.match(t) for t in terms):
        matched.update(terms.intersection(re.findall(r"[\u4e00-\u9fff]+", evidence_text)))
    hits = len(matched)
    # Two scattered bigrams in a long question often coincide by chance.
    # Explicit searches may use a title match to corroborate the topic.
    weak_pair = hits == 2 and not (matched & qinfo["high_signal"]) and not any(t in title for t in matched)
    if qinfo["phrases"] and ((strict and 2 <= hits < 6) or weak_pair):
        folded = evidence_text.casefold()
        if not any(p in folded for p in qinfo["phrases"]):
            return False, hits
    enough = 1 if len(terms) <= (1 if strict else 2) else 2
    return hits >= enough or bool(qinfo["high_signal"] & matched), hits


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
    """Prefer exact files, then single-level globs, then recursive ** globs, then directories."""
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
        specificity = min(len(pat.replace("*", "").replace("?", "").replace("/", "")), 150) / 1000
        if any(ch in pat for ch in "*?["):
            if _glob_matches(pat, target):
                base = 0.66 if "**" in pat.split("/") else 0.82
                best = max(best, base + specificity)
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

    def _keyword_search(self, query: str | dict[str, Any], limit: int, scope="", params=()) -> list[tuple[int, float]]:
        info = analyze_query(query) if isinstance(query, str) else query
        q = " OR ".join(f'"{t}"' for t in info["informative"])
        # A named exception or error code should not return an unrelated issue
        # solely because the surrounding question mentions the same subsystem.
        if info["identifiers"] and len(info["informative"]) > 1:
            names = " OR ".join(f'"{t}"' for t in sorted(info["identifiers"]))
            q = f"({q}) AND ({names})"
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

    def _path_hits(self, path, workspace_path, limit, scope, params, with_ws):
        """Stream scoped rules once. Never send an unbounded ID list back to SQLite."""
        # Only the final winners need a potentially large body.
        sql = """SELECT id, project, kind, status, meta_json, created_at, updated_at,
            session_id, use_count, '' AS title, '' AS content FROM memories WHERE meta_json LIKE '%"paths"%'""" + scope
        local, shared = [], []
        scores: dict[tuple[str, bool], float] = {}
        with self._lock, closing(self._conn.execute(sql, params)) as rows:
            for row in rows:
                inherited = with_ws and row["project"] in WORKSPACE_NAMES
                key = row["meta_json"], inherited
                if key not in scores:
                    try:
                        meta = json.loads(row["meta_json"] or "{}")
                    except ValueError:
                        continue
                    patterns = meta.get("paths") if isinstance(meta, dict) else None
                    if not isinstance(patterns, list):
                        continue
                    score = path_score(patterns, path)
                    if inherited and workspace_path:
                        score = max(score, path_score(patterns, workspace_path))
                    scores[key] = score
                if not scores[key]:
                    continue
                m = self._memory_from_row(row, score=scores[key])
                if inherited:
                    m.score = m.score * 0.95 + 0.15 if m.meta.get("priority") == "guardrail" else m.score * 0.75
                    shared.append(m)
                else:
                    local.append(m)
        shared.sort(key=lambda m: (m.meta.get("priority") == "guardrail", m.score, m.updated_at, m.id),
                    reverse=True)
        cap = max(1, limit - 1) if local else limit
        return local + shared[:cap]

    def _scored_rows(self, scores, scope, params):
        """Fetch complete rows in score-map order, rechecking scope and state."""
        sql = f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(scores))}){scope}"
        with self._lock:
            rows = self._conn.execute(sql, [*scores, *params]).fetchall()
        by_id = {row["id"]: self._memory_from_row(row, score=scores[row["id"]]) for row in rows}
        return [by_id[mid] for mid in scores if mid in by_id]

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
                scope += WITH_WORKSPACE_SQL
                params.extend([project, *WORKSPACE_NAMES])
            else:
                scope += " AND project = ?"
                params.append(project)

        pool = max(limit * 3, 24)
        q_clean = (query or "").strip()
        qinfo = analyze_query(q_clean) if q_clean else None
        kw = self._keyword_search(qinfo, pool, scope, params) if qinfo else []

        fused = {mid: 1.0 / (60 + rank + 1) for rank, (mid, _) in enumerate(kw)}
        path_clean = (path or "").strip()
        out = []
        if path_clean:
            out = self._path_hits(path_clean, (workspace_path or "").strip(), limit, scope, params, with_ws)
            for m in out:
                m.score += fused.pop(m.id, 0.0)
        if fused:
            # FTS guarantees the hit required for a short or identifier-anchored query.
            gate = qinfo and len(qinfo["informative"]) > 2 and not qinfo["identifiers"]
            for m in self._scored_rows(fused, scope, params):
                if not gate or passes_relevance(qinfo, f"{m.title} {m.content}", title=m.title)[0]:
                    out.append(m)
        if not out:
            return []
        out = self._rerank(out, limit, diversify=not kinds)
        if path_clean and out:
            out = self._scored_rows({m.id: m.score for m in out}, scope, params)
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
