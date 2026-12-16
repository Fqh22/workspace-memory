"""多 Agent 协作域：现场快照（handoff_snapshots）与在途打卡（work_claims）。

纯标准库，零内部模块依赖，作为 Mixin 组合进 Store。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class CollabMixin:
    """现场指纹快照与多 Agent 在途声明。"""

    def save_snapshot(self, project: str, revision: str, snapshot: dict[str, Any]) -> None:
        """将已发布交接版本 (project, revision) 对应的现场指纹写入数据库（每个项目仅留最近 20 条）。"""
        project = self.normalize_project(project)
        rev = str(revision or "").strip()
        if not rev or not isinstance(snapshot, dict):
            return
        ts = str(snapshot.get("captured_at") or _now_iso())
        detail = {
            k: v for k, v in snapshot.items()
            if k not in ("kind", "worktree", "branch", "head_commit", "dirty_digest", "actor", "captured_at")
        }
        with self._lock:
            self._conn.execute(
                """INSERT INTO handoff_snapshots
                     (project, revision, kind, worktree, branch, head_commit, dirty_digest,
                      detail_json, actor, captured_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(project, revision) DO UPDATE SET
                     kind=excluded.kind, worktree=excluded.worktree, branch=excluded.branch,
                     head_commit=excluded.head_commit, dirty_digest=excluded.dirty_digest,
                     detail_json=excluded.detail_json, actor=excluded.actor,
                     captured_at=excluded.captured_at""",
                (
                    project,
                    rev,
                    str(snapshot.get("kind") or "git"),
                    str(snapshot.get("worktree") or ""),
                    str(snapshot.get("branch") or ""),
                    str(snapshot.get("head_commit") or ""),
                    str(snapshot.get("dirty_digest") or ""),
                    json.dumps(detail, ensure_ascii=False, sort_keys=True),
                    str(snapshot.get("actor") or ""),
                    ts,
                ),
            )
            self._conn.execute(
                """DELETE FROM handoff_snapshots
                   WHERE project=? AND revision NOT IN (
                     SELECT revision FROM handoff_snapshots
                     WHERE project=? ORDER BY captured_at DESC LIMIT 20
                   )""",
                (project, project),
            )
            self._conn.commit()

    def get_snapshot(self, project: str, revision: str) -> dict[str, Any] | None:
        """按已发布文件 SHA-256 精确查找对应的现场快照。"""
        project = self.normalize_project(project)
        rev = str(revision or "").strip()
        if not rev:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM handoff_snapshots WHERE project=? AND revision=?",
                (project, rev),
            ).fetchone()
        if not row:
            return None
        try:
            detail = json.loads(row["detail_json"] or "{}")
            if not isinstance(detail, dict):
                detail = {}
        except ValueError:
            detail = {}
        out: dict[str, Any] = {
            "project": row["project"],
            "revision": row["revision"],
            "kind": row["kind"],
            "worktree": row["worktree"],
            "branch": row["branch"],
            "head_commit": row["head_commit"],
            "dirty_digest": row["dirty_digest"],
            "actor": row["actor"],
            "captured_at": row["captured_at"],
        }
        out.update(detail)
        return out

    def claim_work(
        self,
        project: str,
        actor: str,
        focus: str,
        *,
        files: list[str] | None = None,
        worktree: str | None = None,
        ttl_minutes: int = 120,
    ) -> dict[str, Any]:
        """登记一条多 Agent 在途工作声明（打卡牌），TTL 到期后自动失效。"""
        project = self.normalize_project(project)
        actor_clean = re.sub(r"\s+", " ", str(actor or "").strip()) or "agent"
        focus_clean = re.sub(r"\s+", " ", str(focus or "").strip())
        if not focus_clean:
            raise ValueError("focus 不能为空")
        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()][:10]
        now_dt = datetime.now(timezone.utc).astimezone()
        ttl = max(0, min(int(ttl_minutes), 1440))
        exp_dt = now_dt + timedelta(minutes=ttl)
        now_s = now_dt.isoformat(timespec="seconds")
        exp_s = exp_dt.isoformat(timespec="seconds")
        claim_id = f"clm_{uuid.uuid4().hex[:10]}"
        wt = str(worktree or "").strip()
        with self._lock:
            self._conn.execute(
                """INSERT INTO work_claims
                     (claim_id, project, actor, worktree, focus, files_json, status,
                      created_at, updated_at, expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    claim_id, project, actor_clean, wt, focus_clean,
                    json.dumps(clean_files, ensure_ascii=False), "active",
                    now_s, now_s, exp_s,
                ),
            )
            self._conn.commit()
        return {
            "claim_id": claim_id,
            "project": project,
            "actor": actor_clean,
            "worktree": wt,
            "focus": focus_clean,
            "files": clean_files,
            "status": "active",
            "created_at": now_s,
            "expires_at": exp_s,
        }

    def release_work(
        self,
        *,
        claim_id: str | None = None,
        project: str | None = None,
        actor: str | None = None,
    ) -> int:
        """主动释放一条或多条在途声明。返回实际释放的条数。"""
        ts = _now_iso()
        with self._lock:
            if claim_id:
                cur = self._conn.execute(
                    "UPDATE work_claims SET status='released', updated_at=? "
                    "WHERE claim_id=? AND status='active'",
                    (ts, str(claim_id).strip()),
                )
            elif project and actor:
                proj = self.normalize_project(project)
                cur = self._conn.execute(
                    "UPDATE work_claims SET status='released', updated_at=? "
                    "WHERE project=? AND lower(actor)=lower(?) AND status='active'",
                    (ts, proj, str(actor).strip()),
                )
            elif project:
                proj = self.normalize_project(project)
                cur = self._conn.execute(
                    "UPDATE work_claims SET status='released', updated_at=? "
                    "WHERE project=? AND status='active'",
                    (ts, proj),
                )
            else:
                return 0
            self._conn.commit()
            return int(cur.rowcount or 0)

    def active_claims(self, project: str, *, limit: int = 3) -> list[dict[str, Any]]:
        """列出项目当前未过期的在途声明（按最新优先，默认最多 3 条）。"""
        project = self.normalize_project(project)
        now_dt = datetime.now(timezone.utc).astimezone()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM work_claims WHERE project=? AND status='active' "
                "ORDER BY updated_at DESC LIMIT ?",
                (project, max(1, int(limit) * 3)),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                exp = datetime.fromisoformat(r["expires_at"])
                if exp <= now_dt:
                    continue
            except ValueError:
                continue
            try:
                files = json.loads(r["files_json"] or "[]")
                if not isinstance(files, list):
                    files = []
            except ValueError:
                files = []
            out.append({
                "claim_id": r["claim_id"],
                "project": r["project"],
                "actor": r["actor"],
                "worktree": r["worktree"],
                "focus": r["focus"],
                "files": files,
                "created_at": r["created_at"],
                "expires_at": r["expires_at"],
            })
            if len(out) >= limit:
                break
        return out
