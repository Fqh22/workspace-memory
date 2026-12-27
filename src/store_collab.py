"""多 Agent 协作域：现场快照（handoff_snapshots）与在途打卡（work_claims）。

纯标准库，零内部模块依赖，作为 Mixin 组合进 Store。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_wt(worktree: str | None) -> str:
    s = str(worktree or "").strip().replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


def _norm_claim_path(p: str) -> str:
    s = str(p or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/").lower()


def _paths_overlap(a_files: list[str], b_files: list[str]) -> list[str]:
    norm_a = [(raw, _norm_claim_path(raw)) for raw in a_files if _norm_claim_path(raw)]
    norm_b = [_norm_claim_path(raw) for raw in b_files if _norm_claim_path(raw)]
    if not norm_a or not norm_b:
        return []
    hits: list[str] = []
    for raw_a, na in norm_a:
        if any(na == nb or na.startswith(nb + "/") or nb.startswith(na + "/") for nb in norm_b):
            hits.append(raw_a)
    return hits


class CollabMixin:
    """现场指纹快照与多 Agent 在途声明。"""

    def _expire_stale_claims(self, project: str | None = None, *, now_dt: datetime | None = None) -> int:
        """将已过期但仍标记 active 的声明落库为 expired（调用方须持有 self._lock）。"""
        ref = now_dt or datetime.now(timezone.utc).astimezone()
        if project:
            rows = self._conn.execute(
                "SELECT claim_id, expires_at FROM work_claims WHERE project=? AND status='active'",
                (project,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT claim_id, expires_at FROM work_claims WHERE status='active'"
            ).fetchall()
        expired_ids: list[str] = []
        for r in rows:
            try:
                if datetime.fromisoformat(r["expires_at"]) <= ref:
                    expired_ids.append(r["claim_id"])
            except ValueError:
                expired_ids.append(r["claim_id"])
        if not expired_ids:
            return 0
        ts = ref.isoformat(timespec="seconds")
        for i in range(0, len(expired_ids), 400):
            chunk = expired_ids[i : i + 400]
            ph = ",".join("?" * len(chunk))
            self._conn.execute(
                f"UPDATE work_claims SET status='expired', updated_at=? WHERE claim_id IN ({ph})",
                (ts, *chunk),
            )
        return len(expired_ids)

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
            try:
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
            except Exception:
                self._conn.rollback()
                raise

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
        """登记或续期多 Agent 在途工作声明（打卡牌），TTL 到期后自动标为 expired。"""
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
        wt = str(worktree or "").strip()
        wt_norm = _norm_wt(wt)
        renewed = False

        with self._lock:
            try:
                self._expire_stale_claims(project, now_dt=now_dt)
                existing_rows = self._conn.execute(
                    "SELECT * FROM work_claims WHERE project=? AND status='active' ORDER BY updated_at DESC",
                    (project,),
                ).fetchall()
                matched = None
                if ttl > 0:
                    for r in existing_rows:
                        if r["actor"].lower() == actor_clean.lower() and _norm_wt(r["worktree"]) == wt_norm:
                            matched = r
                            break
                if matched is not None:
                    claim_id = matched["claim_id"]
                    created_s = matched["created_at"]
                    self._conn.execute(
                        """UPDATE work_claims
                           SET actor=?, worktree=?, focus=?, files_json=?, updated_at=?, expires_at=?
                           WHERE claim_id=?""",
                        (
                            actor_clean, wt, focus_clean,
                            json.dumps(clean_files, ensure_ascii=False),
                            now_s, exp_s, claim_id,
                        ),
                    )
                    renewed = True
                else:
                    claim_id = f"clm_{uuid.uuid4().hex[:10]}"
                    created_s = now_s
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
                overlaps: list[dict[str, Any]] = []
                if clean_files:
                    for r in existing_rows:
                        if r["claim_id"] == claim_id:
                            continue
                        try:
                            other_files = json.loads(r["files_json"] or "[]")
                            if not isinstance(other_files, list):
                                other_files = []
                        except ValueError:
                            other_files = []
                        hit_files = _paths_overlap(clean_files, other_files)
                        if hit_files:
                            overlaps.append({
                                "claim_id": r["claim_id"],
                                "actor": r["actor"],
                                "focus": r["focus"],
                                "files": hit_files,
                            })
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        out: dict[str, Any] = {
            "claim_id": claim_id,
            "project": project,
            "actor": actor_clean,
            "worktree": wt,
            "focus": focus_clean,
            "files": clean_files,
            "status": "active",
            "created_at": created_s,
            "expires_at": exp_s,
            "renewed": renewed,
        }
        if overlaps:
            out["overlaps"] = overlaps
        return out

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
            try:
                self._expire_stale_claims(self.normalize_project(project) if project else None)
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
                    self._conn.commit()
                    return 0
                self._conn.commit()
                return int(cur.rowcount or 0)
            except Exception:
                self._conn.rollback()
                raise

    def active_claims(self, project: str, *, limit: int = 3) -> list[dict[str, Any]]:
        """列出项目当前未过期的在途声明（按最新优先，默认最多 3 条）。"""
        project = self.normalize_project(project)
        now_dt = datetime.now(timezone.utc).astimezone()
        with self._lock:
            expired = self._expire_stale_claims(project, now_dt=now_dt)
            if expired:
                self._conn.commit()
            rows = self._conn.execute(
                "SELECT * FROM work_claims WHERE project=? AND status='active' "
                "ORDER BY updated_at DESC",
                (project,),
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

    def recent_expired_claims(
        self, project: str, *, within_hours: int = 24, limit: int = 2,
    ) -> list[dict[str, Any]]:
        """返回最近过期且未显式释放的工作声明，作为意外中断恢复线索。"""
        project = self.normalize_project(project)
        now_dt = datetime.now(timezone.utc).astimezone()
        cutoff = now_dt - timedelta(hours=max(1, int(within_hours)))
        with self._lock:
            expired = self._expire_stale_claims(project, now_dt=now_dt)
            if expired:
                self._conn.commit()
            rows = self._conn.execute(
                "SELECT * FROM work_claims WHERE project=? AND status='expired' "
                "ORDER BY expires_at DESC LIMIT 10",
                (project,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                exp = datetime.fromisoformat(r["expires_at"])
                if exp < cutoff:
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
                "expires_at": r["expires_at"],
            })
            if len(out) >= max(1, int(limit)):
                break
        return out
