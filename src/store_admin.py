"""项目登记、会话台账、总览/合并/删除、到期与反馈 Mixin。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import envcfg
import projects as projects_mod
import schema


def now_iso() -> str:
    return schema.now_iso()


def _parse_expiry_date(raw: str) -> str:
    """Validate YYYY-MM-DD or ISO-8601 date/timestamp and return canonical YYYY-MM-DD."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("expires_at cannot be empty")
    try:
        return datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        raise ValueError(f"Invalid date format for expires_at: {raw!r} (expected YYYY-MM-DD or ISO-8601)")


def _chunks(items: list[Any], size: int = 400):
    for i in range(0, len(items), size):
        yield items[i : i + size]


class AdminMixin:
    """Project registry, sessions, lifecycle admin, expiry, feedback, and overview."""

    def sync_projects(self) -> int:
        """把磁盘目录与记忆里出现过的项目登记进 projects 表。

        目录是权威（决定 hasDir / 归档状态），表只是登记簿。
        只在**真有变化**时写库：面板每 10 秒轮询一次 overview，无脑 UPSERT
        等于每 10 秒一次写事务，和 MCP 的写入抢锁。
        """
        ts = now_iso()
        dirs = projects_mod.scan_dirs(force=True)
        with self._lock:
            try:
                rows = {
                    r["name"]: (r["dir_path"], r["archived_at"])
                    for r in self._conn.execute(
                        "SELECT name, dir_path, archived_at FROM projects"
                    ).fetchall()
                }
                changed = False
                for name in dirs:
                    d = projects_mod.project_dir(name)
                    want = str(d) if d is not None else str(projects_mod.PROJECTS_ROOT / name)
                    cur = rows.get(name)
                    if cur is None or cur[0] != want or cur[1]:
                        self._conn.execute(
                            """INSERT INTO projects(name, dir_path, first_seen, updated_at)
                               VALUES (?,?,?,?)
                               ON CONFLICT(name) DO UPDATE SET
                                 dir_path=excluded.dir_path,
                                 updated_at=excluded.updated_at,
                                 archived_at=NULL""",
                            (name, want, ts, ts),
                        )
                        changed = True
                for name, (dir_path, archived_at) in rows.items():
                    if name in dirs or name in projects_mod.RESERVED:
                        continue
                    if dir_path and not archived_at:
                        self._conn.execute(
                            "UPDATE projects SET dir_path=NULL, archived_at=?, updated_at=? WHERE name=?",
                            (ts, ts, name),
                        )
                        changed = True
                if changed:
                    self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return len(dirs)

    def _touch_project(self, name: str, ts: str | None = None) -> None:
        ts = ts or now_iso()
        d = projects_mod.project_dir(name)
        with self._lock:
            self._conn.execute(
                """INSERT INTO projects(name, dir_path, first_seen, updated_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET
                     dir_path=COALESCE(excluded.dir_path, projects.dir_path),
                     updated_at=excluded.updated_at""",
                (name, str(d) if d else None, ts, ts),
            )

    def supersede_session_memories(self, session_id: str) -> int:
        """把一个会话的旧摘要置为失效（重归档前调用），并清理对应向量。返回条数。

        重抽会得到新内容 → 新 hash → 新行。不作废旧行的话，同一个会话会有
        两条 active 摘要，接力度量和整库统计都会重复计数。
        """
        ts = now_iso()
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT id FROM memories WHERE kind='session' AND session_id=? AND status='active'",
                    (session_id,),
                ).fetchall()
                ids = [int(r["id"]) for r in rows]
                if not ids:
                    return 0
                for chunk in _chunks(ids):
                    ph = ",".join("?" * len(chunk))
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._invalidate_vec_cache()
            return len(ids)

    def supersede_kind(self, project: str, kind: str, keep_id: int | None = None) -> int:
        """把某项目下该 kind 的生效记录置为 superseded（keep_id 除外），并清理对应向量。返回条数。

        与 supersede_session_memories 的区别：那个按 session_id 专用于会话摘要，
        这个是通用语义，供 Repository 适配器使用（P2）。
        """
        project = self.normalize_project(project)
        ts = now_iso()
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT id FROM memories WHERE project=? AND kind=? AND status='active' "
                    "AND (? IS NULL OR id != ?)",
                    (project, kind, keep_id, keep_id),
                ).fetchall()
                ids = [int(r["id"]) for r in rows]
                if not ids:
                    return 0
                for chunk in _chunks(ids):
                    ph = ",".join("?" * len(chunk))
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._invalidate_vec_cache()
            return len(ids)

    def upsert_session(
        self,
        session_id: str,
        project: str | None = None,
        title: str | None = None,
        cwd: str | None = None,
        origin: str | None = None,
        started_at: str | None = None,
        last_seen_at: str | None = None,
        archived_at: str | None = None,
        memory_id: int | None = None,
        compact_count: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """会话台账 upsert。传 None 的字段保持原值。"""
        detail_json = json.dumps(detail, ensure_ascii=False) if detail is not None else None
        with self._lock:
            self._conn.execute(
                """INSERT INTO sessions
                     (session_id, project, title, cwd, origin, started_at, last_seen_at,
                      archived_at, memory_id, compact_count, detail_json)
                   VALUES (?,?,?,?,?,?,?,?,?,COALESCE(?,'0'),COALESCE(?, '{}'))
                   ON CONFLICT(session_id) DO UPDATE SET
                     project      = COALESCE(excluded.project, sessions.project),
                     title        = COALESCE(excluded.title, sessions.title),
                     cwd          = COALESCE(excluded.cwd, sessions.cwd),
                     origin       = COALESCE(excluded.origin, sessions.origin),
                     started_at   = COALESCE(excluded.started_at, sessions.started_at),
                     last_seen_at = COALESCE(excluded.last_seen_at, sessions.last_seen_at),
                     archived_at  = COALESCE(excluded.archived_at, sessions.archived_at),
                     memory_id    = COALESCE(excluded.memory_id, sessions.memory_id),
                     compact_count= COALESCE(?, sessions.compact_count),
                     detail_json  = COALESCE(?, sessions.detail_json)""",
                (session_id, project, title, cwd, origin, started_at, last_seen_at,
                 archived_at, memory_id,
                 None if compact_count is None else int(compact_count),
                 detail_json,
                 None if compact_count is None else int(compact_count),
                 detail_json),
            )
            self._conn.commit()

    def session_done(self, session_id: str) -> bool:
        with self._lock:
            r = self._conn.execute(
                "SELECT 1 FROM sessions WHERE session_id=? AND archived_at IS NOT NULL",
                (session_id,),
            ).fetchone()
        return bool(r)

    def sessions(self, project: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sessions"
        params: list[Any] = []
        if project:
            sql += " WHERE project=?"
            params.append(project)
        sql += " ORDER BY COALESCE(started_at,'') DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["detail"] = json.loads(d.pop("detail_json") or "{}")
            except ValueError:
                d["detail"] = {}
            out.append(d)
        return out

    def latest_session(self, project: str) -> dict[str, Any] | None:
        got = self.sessions(project, limit=1)
        return got[0] if got else None

    def expiring_memories(self, project: str | None = None, *, within_days: int = 7) -> list[dict[str, Any]]:
        """返回将在 within_days 天内到期或已过期的 active 记忆。"""
        today = datetime.now().astimezone().date()
        cutoff = today + timedelta(days=int(within_days))
        sql = (
            "SELECT id, project, kind, title, meta_json FROM memories "
            "WHERE status='active' AND (meta_json LIKE '%\"expires_at\"%' OR meta_json LIKE '%\"review_by\"%')"
        )
        params: list[Any] = []
        if project:
            sql += " AND project = ?"
            params.append(self.normalize_project(project))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except ValueError:
                continue
            if not isinstance(meta, dict):
                continue
            raw_exp = meta.get("expires_at") or meta.get("review_by")
            if not raw_exp or not isinstance(raw_exp, str):
                continue
            try:
                exp_iso = _parse_expiry_date(raw_exp)
                exp_date = datetime.strptime(exp_iso, "%Y-%m-%d").date()
            except ValueError:
                continue
            if exp_date <= cutoff:
                days_left = (exp_date - today).days
                out.append({
                    "id": int(r["id"]),
                    "project": r["project"],
                    "kind": r["kind"],
                    "title": r["title"],
                    "expires_at": exp_iso,
                    "days_left": days_left,
                    "expired": days_left < 0,
                })
        out.sort(key=lambda item: (item["expires_at"], item["id"]))
        return out

    def record_feedback(self, memory_id: int, rating: str) -> dict[str, Any]:
        """为指定记忆累加 retrieval feedback（helpful / stale）。"""
        if rating not in ("helpful", "stale"):
            raise ValueError("rating must be 'helpful' or 'stale'")
        mid = int(memory_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT id, kind, status, meta_json FROM memories WHERE id = ?", (mid,)
            ).fetchone()
            if not row:
                raise ValueError(f"id={mid} not found")
            if row["kind"] in {"handoff", "checkpoint", "baseline"}:
                raise ValueError("feedback is not supported on handoff, checkpoint, or baseline records")
            try:
                loaded = json.loads(row["meta_json"] or "{}")
                meta = dict(loaded) if isinstance(loaded, dict) else {}
            except ValueError:
                meta = {}
            prev_fb = meta.get("feedback")
            fb = dict(prev_fb) if isinstance(prev_fb, dict) else {}
            fb["helpful"] = int(fb.get("helpful") or 0)
            fb["stale"] = int(fb.get("stale") or 0)
            fb[rating] += 1
            fb["last_at"] = now_iso()
            meta["feedback"] = fb
            try:
                self._conn.execute(
                    "UPDATE memories SET meta_json=?, updated_at=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False, sort_keys=True), now_iso(), mid),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return {"id": mid, "rating": rating, "feedback": fb}

    def overview(self, sync: bool = True) -> list[dict[str, Any]]:
        """项目总览：每个项目一条，带交接卡摘要与会话台账。

        项目来源 = projects 登记簿 ∪ Projects 目录下的真实目录。
        后者保证「新建了项目但还没写过记忆」也能在面板上看到。

        `sync=False` 给只读场景（doctor）用：它会写 projects 表，
        体检不该顺手改数据。
        """
        if sync:
            self.sync_projects()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM v_project_stats").fetchall()
            hrows = self._conn.execute(
                """SELECT project, content, created_at FROM memories
                   WHERE kind='handoff' AND status='active'"""
            ).fetchall()
            sess = self._conn.execute(
                """SELECT project, COUNT(*) AS n, MAX(COALESCE(started_at,'')) AS last,
                          SUM(compact_count) AS compacts
                   FROM sessions GROUP BY project"""
            ).fetchall()
            kind_rows = self._conn.execute(
                """SELECT project, kind, COUNT(*) AS n FROM memories
                   WHERE status='active' GROUP BY project, kind"""
            ).fetchall()

        by_project: dict[str, dict[str, Any]] = {}
        for r in rows:
            by_project[r["project"]] = {
                "project": r["project"],
                "total": int(r["total"]),
                "active": int(r["active"] or 0),
                "handoffs": 0,
                "kinds": {},
                "last_update": r["last_update"],
                "hasDir": False,
                "handoff": None,
                "sessions": 0,
                "lastSession": None,
                "compacts": 0,
            }

        for h in hrows:
            item = by_project.setdefault(
                h["project"],
                {"project": h["project"], "total": 0, "active": 0, "handoffs": 0,
                 "kinds": {}, "last_update": h["created_at"], "hasDir": False,
                 "handoff": None, "sessions": 0, "lastSession": None, "compacts": 0},
            )
            text = (h["content"] or "").strip()
            item["handoffs"] = 1
            item["handoff"] = {
                "preview": text.splitlines()[0][:80] if text else "",
                "length": len(text),
                "updated_at": h["created_at"],
            }

        default_name = "未归类" if envcfg.lang() == "zh" else "uncategorized"
        for s in sess:
            item = by_project.setdefault(
                s["project"] or default_name,
                {"project": s["project"] or default_name, "total": 0, "active": 0,
                 "handoffs": 0, "kinds": {}, "last_update": s["last"], "hasDir": False,
                 "handoff": None, "sessions": 0, "lastSession": None, "compacts": 0},
            )
            item["sessions"] = int(s["n"] or 0)
            item["lastSession"] = s["last"]
            item["compacts"] = int(s["compacts"] or 0)

        for k in kind_rows:
            item = by_project.setdefault(
                k["project"],
                {"project": k["project"], "total": 0, "active": 0, "handoffs": 0,
                 "kinds": {}, "last_update": None, "hasDir": False, "handoff": None,
                 "sessions": 0, "lastSession": None, "compacts": 0},
            )
            item["kinds"][k["kind"]] = int(k["n"])

        for name in projects_mod.scan_dirs():
            item = by_project.setdefault(
                name,
                {"project": name, "total": 0, "active": 0, "handoffs": 0,
                 "kinds": {}, "last_update": None, "hasDir": True, "handoff": None,
                 "sessions": 0, "lastSession": None, "compacts": 0},
            )
            item["hasDir"] = True

        out = list(by_project.values())
        for it in out:
            reserved = it["project"] in projects_mod.RESERVED
            it["reserved"] = reserved
            # 保留名（工作区/未归类）本来就没有目录，不能标成「孤儿」——
            # 否则面板会给出「清理」按钮，一点就把零散会话的记忆删了。
            directory = projects_mod.project_dir(it["project"])
            it["hasDir"] = reserved or directory is not None
            try:
                it["mdPath"] = str(projects_mod.handoff_path(it["project"]))
            except Exception:  # noqa: BLE001
                it["mdPath"] = None
            if directory is not None:
                target = directory / "HANDOFF.md"
                try:
                    markdown, _ = projects_mod.read_handoff_md(target)
                    if markdown is not None:
                        lines = markdown.strip().splitlines()
                        preview = next((line for line in lines if line and not line.startswith("<!--")), "")
                        updated = datetime.fromtimestamp(target.stat().st_mtime).astimezone().isoformat()
                        it["handoffs"] = 1
                        it["handoff"] = {"preview": preview[:80], "length": len(markdown), "updated_at": updated}
                        it["last_update"] = max(updated, it["last_update"] or "")
                except (OSError, UnicodeError):
                    pass

        out.sort(key=lambda x: (bool(x["handoff"]), bool(x["total"]), x["last_update"] or ""), reverse=True)
        return out

    def delete_project(self, project: str) -> int:
        """删除一个项目的全部记忆（含 FTS、向量、页面层）。返回删除条数。

        只删数据库；项目目录和导出的 md 不动——删目录是文件系统的事，
        这里只负责把「记忆」这一层的残留清掉。
        """
        project = self.normalize_project(project)
        # 硬删不可恢复：先留一份整库快照（失败会抛，删除就不会执行）。
        # 项目目录被临时改名 / 断网盘时面板仍会显示「清理」，这道兜底就是为它准备的。
        self.last_backup = self._backup("prune")
        with self._lock:
            ids = [
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM memories WHERE project = ?", (project,)
                ).fetchall()
            ]
            # 页面层是独立的两张表：不清就会留下「项目已删、pages_index 还查得到」的鬼影
            try:
                page_ids = [
                    int(r["id"])
                    for r in self._conn.execute(
                        "SELECT id FROM pages WHERE project = ?", (project,)
                    ).fetchall()
                ]
                if page_ids:
                    for chunk in _chunks(page_ids):
                        pph = ",".join("?" * len(chunk))
                        self._conn.execute(
                            f"DELETE FROM chunks WHERE page_id IN ({pph})", chunk
                        )
                    self._conn.execute("DELETE FROM pages WHERE project = ?", (project,))
            except sqlite3.DatabaseError:
                pass          # 老库可能还没有页面层
            try:
                deleted = 0
                if ids:
                    self._fts_delete_many(ids)
                    for chunk in _chunks(ids):
                        ph = ",".join("?" * len(chunk))
                        self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                    cur = self._conn.execute("DELETE FROM memories WHERE project = ?", (project,))
                    deleted = int(cur.rowcount or len(ids))
                self._conn.execute("DELETE FROM sessions WHERE project = ?", (project,))
                self._conn.execute("DELETE FROM handoff_snapshots WHERE project = ?", (project,))
                self._conn.execute("DELETE FROM work_claims WHERE project = ?", (project,))
                self._conn.execute("DELETE FROM projects WHERE name = ?", (project,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._invalidate_vec_cache()
            return deleted

    def merge_project(self, old_project: str, new_project: str) -> dict[str, Any]:
        """离线合并两个项目名（先整库备份）：保留目标项目活跃状态，去重迁移所有记录。"""
        old = self.normalize_project(old_project)
        new = self.normalize_project(new_project)
        if not old or not new or old == new:
            raise ValueError(f"无法合并相同的项目名：{old!r} -> {new!r}")
        backup_path = self._backup("merge")
        self.last_backup = backup_path
        ts = now_iso()
        moved = 0
        deduped = 0
        with self._lock:
            try:
                has_target_cp = bool(
                    self._conn.execute(
                        "SELECT 1 FROM memories WHERE project=? AND kind='checkpoint' AND status='active' LIMIT 1",
                        (new,),
                    ).fetchone()
                )
                has_target_ho = bool(
                    self._conn.execute(
                        "SELECT 1 FROM memories WHERE project=? AND kind='handoff' AND status='active' LIMIT 1",
                        (new,),
                    ).fetchone()
                )
                rows = self._conn.execute(
                    "SELECT id, kind, title, content, status FROM memories WHERE project=? ORDER BY id ASC",
                    (old,),
                ).fetchall()
                for r in rows:
                    mid = int(r["id"])
                    new_status = r["status"]
                    if new_status == "active" and r["kind"] == "checkpoint" and has_target_cp:
                        new_status = "superseded"
                    elif new_status == "active" and r["kind"] == "handoff" and has_target_ho:
                        new_status = "superseded"
                    new_hash = self._hash(new, r["title"], r["content"])
                    dup = self._conn.execute(
                        "SELECT id FROM memories WHERE content_hash=? AND id != ?",
                        (new_hash, mid),
                    ).fetchone()
                    if dup:
                        dup_id = int(dup["id"])
                        self._conn.execute("UPDATE sessions SET memory_id=? WHERE memory_id=?", (dup_id, mid))
                        self._conn.execute("DELETE FROM memories_fts WHERE rowid=?", (mid,))
                        self._conn.execute("DELETE FROM vectors WHERE memory_id=?", (mid,))
                        self._conn.execute("DELETE FROM memories WHERE id=?", (mid,))
                        deduped += 1
                    else:
                        self._conn.execute(
                            "UPDATE memories SET project=?, status=?, content_hash=?, updated_at=? WHERE id=?",
                            (new, new_status, new_hash, ts, mid),
                        )
                        if new_status == "superseded" and r["status"] == "active":
                            self._conn.execute("DELETE FROM vectors WHERE memory_id=?", (mid,))
                        if new_status == "active" and r["kind"] == "checkpoint":
                            has_target_cp = True
                        if new_status == "active" and r["kind"] == "handoff":
                            has_target_ho = True
                        moved += 1
                self._conn.execute("UPDATE sessions SET project=? WHERE project=?", (new, old))
                self._conn.execute(
                    """INSERT OR IGNORE INTO handoff_snapshots
                         (project, revision, kind, worktree, branch, head_commit, dirty_digest,
                          detail_json, actor, captured_at)
                       SELECT ?, revision, kind, worktree, branch, head_commit, dirty_digest,
                              detail_json, actor, captured_at
                       FROM handoff_snapshots WHERE project=?""",
                    (new, old),
                )
                self._conn.execute("DELETE FROM handoff_snapshots WHERE project=?", (old,))
                self._conn.execute("UPDATE work_claims SET project=? WHERE project=?", (new, old))
                try:
                    old_pages = self._conn.execute(
                        "SELECT id, path FROM pages WHERE project=?", (old,)
                    ).fetchall()
                    for pr in old_pages:
                        exists = self._conn.execute(
                            "SELECT 1 FROM pages WHERE project=? AND path=?", (new, pr["path"])
                        ).fetchone()
                        if exists:
                            self._conn.execute("DELETE FROM chunks WHERE page_id=?", (int(pr["id"]),))
                            self._conn.execute("DELETE FROM pages WHERE id=?", (int(pr["id"]),))
                        else:
                            self._conn.execute("UPDATE pages SET project=? WHERE id=?", (new, int(pr["id"])))
                except sqlite3.DatabaseError:
                    pass
                self._conn.execute("DELETE FROM projects WHERE name=?", (old,))
                self._touch_project(new, ts)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._invalidate_vec_cache()
        return {"from": old, "to": new, "moved": moved, "deduped": deduped, "backup": backup_path}

    def wal_checkpoint(self, mode: str = "PASSIVE") -> tuple[int, int, int]:
        safe_mode = mode.upper()
        if safe_mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
            safe_mode = "PASSIVE"
        with self._lock:
            row = self._conn.execute(f"PRAGMA wal_checkpoint({safe_mode})").fetchone()
            return (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)

    def orphans(self) -> list[dict[str, Any]]:
        """目录已不存在、但记忆还在的项目。"""
        out = []
        for p in self.projects():
            name = p["project"]
            if name in projects_mod.RESERVED:
                continue
            if projects_mod.project_dir(name) is None:
                out.append(p)
        return out

    def get_handoff(self, project: str) -> Any | None:
        project = self.normalize_project(project)
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM memories WHERE project=? AND kind='handoff' AND status='active' "
                "ORDER BY id DESC LIMIT 1",
                (project,),
            ).fetchone()
        return self._memory_from_row(r) if r else None

    def projects(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM v_project_stats ORDER BY last_update DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def recent(self, project: str | None = None, limit: int = 20) -> list[Any]:
        sql = "SELECT * FROM memories WHERE status='active'"
        params: list[Any] = []
        if project:
            sql += " AND project=?"
            params.append(self.normalize_project(project))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._memory_from_row(r) for r in rows]

    def recent_by_kinds(
        self, project: str | None, kinds: tuple[str, ...] | list[str], limit: int = 50,
    ) -> list[Any]:
        clean_kinds = [str(k).strip() for k in kinds if str(k).strip()]
        if not clean_kinds:
            return []
        ph = ",".join("?" * len(clean_kinds))
        sql = f"SELECT * FROM memories WHERE status='active' AND kind IN ({ph})"
        params: list[Any] = list(clean_kinds)
        if project:
            sql += " AND project=?"
            params.append(self.normalize_project(project))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._memory_from_row(r) for r in rows]

    def stats(self, model: str | None = None) -> dict[str, Any]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) c FROM memories").fetchone()["c"]
            active = self._conn.execute(
                "SELECT COUNT(*) c FROM memories WHERE status='active'"
            ).fetchone()["c"]
            vec = self._conn.execute("SELECT COUNT(*) c FROM vectors").fetchone()["c"]
            proj = self._conn.execute("SELECT COUNT(*) c FROM projects").fetchone()["c"]
            sess = self._conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
            by_kind = {
                r["kind"]: int(r["n"])
                for r in self._conn.execute(
                    "SELECT kind, COUNT(*) n FROM memories WHERE status='active' GROUP BY kind"
                ).fetchall()
            }
            excl = "NOT (m.kind = 'handoff' AND m.source LIKE 'checkpoint#%')"
            if model:
                missing = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories m "
                    "LEFT JOIN vectors v ON v.memory_id = m.id AND v.model = ? "
                    f"WHERE v.memory_id IS NULL AND m.status = 'active' AND {excl}",
                    (model,),
                ).fetchone()["c"]
            else:
                missing = self._conn.execute(
                    "SELECT COUNT(*) c FROM memories m "
                    "LEFT JOIN vectors v ON v.memory_id = m.id "
                    f"WHERE v.memory_id IS NULL AND m.status = 'active' AND {excl}"
                ).fetchone()["c"]
            archived = self._conn.execute(
                "SELECT COUNT(*) c FROM memories WHERE status='archived'").fetchone()["c"]
            drafts = self._conn.execute(
                "SELECT COUNT(*) c FROM memories WHERE status='draft'").fetchone()["c"]
            info = schema.schema_info(self._conn)
        return {
            "total": total, "active": active, "vectors": vec,
            "missing_vectors": missing,
            "archived": int(archived), "drafts": int(drafts),
            "projects": proj, "sessions": sess, "kinds": by_kind,
            "schema": info,
        }
