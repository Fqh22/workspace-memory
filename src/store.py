"""存储与检索层：SQLite + FTS5(中文 bigram) + 确定性路径匹配。

按职责拆分：store_search / store_handoff / store_pack / store_collab / store_admin。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import Any

import envcfg
import paths
import projects as projects_mod
import schema
from store_admin import AdminMixin, _chunks, _parse_expiry_date, now_iso  # noqa: F401
from store_collab import CollabMixin
from store_handoff import HandoffMixin
from store_pack import PackMixin
from store_search import WITH_WORKSPACE_SQL, WORKSPACE_NAMES, SearchMixin, tokenize_zh

ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent
DB_PATH = __import__("pathlib").Path(
    envcfg.get("DB") or (paths.DATA_ROOT / "memory.db")
)

MAX_ACTIVE_CHECKPOINTS = 1
SUPERSEDEABLE_KINDS = ("decision", "pitfall", "fact", "todo", "note")
_SUPERSEDEABLE_SQL = "('decision','pitfall','fact','todo','note')"


@dataclass
class Memory:
    id: int
    project: str
    kind: str
    title: str
    content: str
    status: str
    created_at: str
    session_id: str | None
    updated_at: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    source: str = "manual"
    use_count: int = 0
    last_used_at: str | None = None
    score: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "project": self.project,
            "kind": self.kind,
            "title": self.title,
            "content": self.content,
            "status": self.status,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at or self.created_at,
            "source": self.source,
            "use_count": self.use_count,
            "last_used_at": self.last_used_at,
            "meta": self.meta,
            "score": round(self.score, 5),
        }

    @classmethod
    def from_row(cls, r: sqlite3.Row, score: float = 0.0) -> "Memory":
        try:
            meta = json.loads(r["meta_json"] or "{}")
        except (ValueError, KeyError):
            meta = {}
        keys = r.keys()
        return cls(
            id=int(r["id"]),
            project=r["project"],
            kind=r["kind"],
            title=r["title"],
            content=r["content"],
            status=r["status"],
            created_at=r["created_at"],
            session_id=r["session_id"],
            updated_at=r["updated_at"] if "updated_at" in keys else "",
            meta=meta if isinstance(meta, dict) else {},
            source=(r["source"] if "source" in keys else "manual") or "manual",
            use_count=int(r["use_count"]) if "use_count" in keys else 0,
            last_used_at=r["last_used_at"] if "last_used_at" in keys else None,
            score=score,
        )


class Store(SearchMixin, HandoffMixin, PackMixin, CollabMixin, AdminMixin):
    _memory_from_row = staticmethod(Memory.from_row)

    def __init__(self, db_path: Any = DB_PATH) -> None:
        import pathlib

        self.db_path = pathlib.Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        # 多进程并发写时等待锁释放，避免瞬时 database is locked。
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self.migration = schema.ensure(self._conn, self.db_path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._closed = False
        # 最近一次危险操作（删项目）留下的备份路径，给 CLI 回显用
        self.last_backup: str | None = None
        if self.migration.get("migrated"):
            self.sync_projects()

    def close(self) -> None:
        """Close the SQLite connection idempotently."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def _backup(self, tag: str) -> str:
        """整库快照（sqlite backup API，WAL 会合并）。失败会抛——危险操作不该硬着头皮继续。"""
        import time as _time

        ts = _time.strftime("%Y%m%d-%H%M%S")
        dest = self.db_path.parent / "backup" / f"{tag}-{ts}.db"
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return str(dest)

    @projects_mod.once_per_pack
    def _known_projects(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT name FROM projects ORDER BY name").fetchall()
        return [r["name"] for r in rows]

    def normalize_project(self, name: str | None) -> str:
        return projects_mod.normalize(name, self._known_projects())

    def _hash(self, project: str, title: str, content: str) -> str:
        raw = f"{project}\x00{title}\x00{content}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _fts_put(self, mid: int, title: str, content: str) -> None:
        """FTS 唯一的写入口：先删后插，避免「改完搜不到」。"""
        self._conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (int(mid),))
        self._conn.execute(
            "INSERT INTO memories_fts(rowid, title_tok, content_tok) VALUES (?,?,?)",
            (int(mid), tokenize_zh(title), tokenize_zh(content)),
        )

    def _fts_delete_many(self, ids: list[int]) -> None:
        """逐条删除 FTS5 索引行，避免大批量 IN (...) 触发语句日志溢盘导致 SQLITE_CANTOPEN。"""
        for mid in ids:
            self._conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (int(mid),))

    def store_id(self) -> str:
        """Stable unique identifier for this SQLite store (persisted in meta table)."""
        import uuid

        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key='store_id'").fetchone()
            if row and row["value"]:
                return str(row["value"])
            sid = uuid.uuid4().hex
            self._conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('store_id', ?)", (sid,)
            )
            self._conn.commit()
            row2 = self._conn.execute("SELECT value FROM meta WHERE key='store_id'").fetchone()
            return str(row2["value"]) if row2 and row2["value"] else sid

    def get_memories_by_ids(
        self,
        project: str | None,
        ids: list[int],
        *,
        active_only: bool = True,
        include_workspace: bool = False,
    ) -> list[Memory]:
        """Exact primary-key batch lookup (O(k), never limited by recent-window truncation)."""
        clean = [int(i) for i in dict.fromkeys(ids) if isinstance(i, int) and not isinstance(i, bool) and i > 0][:50]
        if not clean:
            return []
        ph = ",".join("?" * len(clean))
        sql = f"SELECT * FROM memories WHERE id IN ({ph})"
        params: list[Any] = list(clean)
        if project:
            norm = self.normalize_project(project)
            if include_workspace and norm not in WORKSPACE_NAMES:
                sql += WITH_WORKSPACE_SQL
                params.extend([norm, *WORKSPACE_NAMES])
            else:
                sql += " AND project = ?"
                params.append(norm)
        if active_only:
            sql += " AND status = 'active'"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        by_id = {int(r["id"]): self._memory_from_row(r) for r in rows}
        return [by_id[i] for i in clean if i in by_id]

    def _project_head_commit(self, project: str) -> str:
        root = projects_mod.project_dir(project)
        if not root or not (root / ".git").exists():
            return ""
        try:
            import subprocess

            res = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=1,
                check=True,
            )
            sha = res.stdout.strip()
            return sha if len(sha) >= 7 and all(c in "0123456789abcdef" for c in sha.lower()) else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def remember(
        self,
        project: str,
        kind: str,
        title: str,
        content: str,
        session_id: str | None = None,
        status: str = "active",
        ts: str | None = None,
        meta: dict[str, Any] | None = None,
        source: str = "manual",
        revive: bool = False,
        supersedes_id: int | None = None,
        replace_paths: bool = False,
    ) -> tuple[int, bool]:
        """写入一条记忆。返回 (id, 是否新建)。内容完全相同时幂等返回旧 id。

        `revive` 控制「同内容命中但状态不同」时要不要把状态改回来。默认不动 ——
        否则归档过的会话摘要被 backfill 重抽一次就会复活，等于把 cleanup 静默撤销
        （2026-11-06 审视踩到）。put_handoff 需要这个语义，它显式传 revive=True。
        """
        project = self.normalize_project(project)
        kind = (kind or "fact").strip() or "fact"
        title = (title or "").strip()[:200] or ("(无标题)" if envcfg.lang() == "zh" else "(untitled)")
        content = (content or "").strip()
        ts = ts or now_iso()
        h = self._hash(project, title, content)
        meta_dict = dict(meta) if isinstance(meta, dict) else {}
        if replace_paths:
            if supersedes_id is not None or revive or status != "active" or kind not in SUPERSEDEABLE_KINDS:
                raise ValueError("Replace paths only on an existing active decision, fact, todo, note or pitfall.")
            paths_in = meta_dict.get("paths")
            if not isinstance(paths_in, list) or not 1 <= len(paths_in) <= 12 or any(
                not isinstance(p, str) or not p.strip() or PureWindowsPath(p.strip()).anchor
                or ".." in PureWindowsPath(p.strip()).parts for p in paths_in
            ):
                raise ValueError("Supply 1 to 12 project-relative paths to replace the bindings.")
            bindings = list(dict.fromkeys(p.strip() for p in paths_in))
            return self._replace_paths(h, project, kind, bindings), False
        if meta_dict.get("paths") and not meta_dict.get("source_commit"):
            head_sha = self._project_head_commit(project)
            if head_sha:
                meta_dict["source_commit"] = head_sha
        meta_json = json.dumps(meta_dict, ensure_ascii=False, sort_keys=True)

        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT id, status, kind FROM memories WHERE content_hash = ?", (h,)
                ).fetchone()
                if row:
                    # 内容相同但状态不同时，只有显式 revive 或以 supersedes_id 恢复用户决策才重新激活。
                    changed = False
                    effective_status = row["status"]
                    want_reactivate = revive or (
                        bool(supersedes_id)
                        and status == "active"
                        and kind in SUPERSEDEABLE_KINDS
                        and row["kind"] in SUPERSEDEABLE_KINDS
                    )
                    if want_reactivate and row["status"] == "superseded" and row["kind"] == "pitfall":
                        previous = self._memory_from_row(self._conn.execute(
                            "SELECT * FROM memories WHERE id=?", (row["id"],)
                        ).fetchone())
                        if previous.meta.get("resolution_history"):
                            raise ValueError("Use resolution=reopen with evidence to reactivate a resolved pitfall.")
                    if want_reactivate and row["status"] != status:
                        if meta_dict:
                            self._conn.execute(
                                "UPDATE memories SET status=?, superseded_by=NULL, meta_json=?, updated_at=? WHERE id=?",
                                (status, meta_json, now_iso(), int(row["id"])),
                            )
                        else:
                            self._conn.execute(
                                "UPDATE memories SET status=?, superseded_by=NULL, updated_at=? WHERE id=?",
                                (status, now_iso(), int(row["id"])),
                            )
                        if status in ("active", "draft"):
                            self._fts_put(int(row["id"]), title, content)
                        effective_status = status
                        changed = True
                    if (
                        supersedes_id
                        and effective_status == "active"
                        and kind in SUPERSEDEABLE_KINDS
                        and row["kind"] in SUPERSEDEABLE_KINDS
                        and int(supersedes_id) != int(row["id"])
                    ):
                        self._conn.execute(
                            f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? "
                            f"WHERE id=? AND project=? AND status='active' AND kind IN {_SUPERSEDEABLE_SQL}",
                            (int(row["id"]), now_iso(), int(supersedes_id), project),
                        )
                        changed = True
                    if changed:
                        self._conn.commit()
                    mid_existing = int(row["id"])
                else:
                    mid_existing = None
            except Exception:
                self._conn.rollback()
                raise
        if mid_existing is not None:
            return mid_existing, False

        with self._lock:
            try:
                self._touch_project(project, ts)
                cur = self._conn.execute(
                    """INSERT INTO memories
                       (project, kind, title, content, meta_json, status, session_id,
                        source, created_at, updated_at, content_hash)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (project, kind, title, content, meta_json, status, session_id,
                     source, ts, ts, h),
                )
                mid = int(cur.lastrowid)
                if supersedes_id and status == "active" and kind in SUPERSEDEABLE_KINDS and int(supersedes_id) != mid:
                    self._conn.execute(
                        f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? "
                        f"WHERE id=? AND project=? AND status='active' AND kind IN {_SUPERSEDEABLE_SQL}",
                        (mid, now_iso(), int(supersedes_id), project),
                    )
                self._fts_put(mid, title, content)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return mid, True

    def _replace_paths(self, digest: str, project: str, kind: str, bindings: list[str]) -> int:
        """Rebind a matching active record without reviving, reindexing or rewriting its text."""
        head = self._project_head_commit(project)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id, meta_json FROM memories WHERE content_hash=? AND project=? AND kind=? AND status='active'",
                (digest, project, kind),
            ).fetchone()
            if row is None:
                raise ValueError("No active memory with this project, kind, title and content.")
            meta = json.loads(row["meta_json"] or "{}")
            meta["paths"] = bindings
            meta.pop("source_commit", None)
            if head:
                meta["source_commit"] = head
            updated = self._conn.execute(
                "UPDATE memories SET meta_json=?, updated_at=? WHERE id=? AND content_hash=? "
                "AND kind=? AND status='active' AND meta_json IS ?",
                (json.dumps(meta, ensure_ascii=False, sort_keys=True), now_iso(),
                 row["id"], digest, kind, row["meta_json"]),
            )
            if not updated.rowcount:
                raise ValueError("Memory changed concurrently. Read it again before replacing paths.")
            return int(row["id"])

    def archive_memories(self, ids: list[int]) -> int:
        """软删除：置为 archived，同时清理向量与 FTS 索引。可 restore。"""
        clean_ids = [int(i) for i in dict.fromkeys(ids)]
        if not clean_ids:
            return 0
        ts = now_iso()
        total = 0
        with self._lock:
            try:
                for chunk in _chunks(clean_ids):
                    ph = ",".join("?" * len(chunk))
                    cur = self._conn.execute(
                        f"UPDATE memories SET status='archived', updated_at=? WHERE id IN ({ph})",
                        (ts, *chunk),
                    )
                    total += int(cur.rowcount or 0)
                    self._conn.execute(f"DELETE FROM vectors WHERE memory_id IN ({ph})", chunk)
                self._fts_delete_many(clean_ids)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return total

    def restore_memory(self, memory_id: int) -> bool:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "UPDATE memories SET status='active', updated_at=? WHERE id=? AND status='archived'",
                    (now_iso(), int(memory_id)),
                )
                ok = bool(cur.rowcount)
                row = self._conn.execute(
                    "SELECT title, content FROM memories WHERE id=?", (int(memory_id),)
                ).fetchone()
                if ok and row:
                    self._fts_put(int(memory_id), row["title"], row["content"])
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return ok

    def handoff_md_path(self, project: str) -> str | None:
        """交接卡导出文件的位置（不一定存在）。"""
        try:
            return str(projects_mod.handoff_path(projects_mod.normalize(project)))
        except Exception:  # noqa: BLE001
            return None

    def update_memory(
        self,
        memory_id: int,
        title: str | None = None,
        content: str | None = None,
        meta: dict[str, Any] | None = None,
        expires_at: str | None = None,
        feedback: str | None = None,
    ) -> tuple[bool, str]:
        """就地修改一条记忆（正文/元数据/复审到期日/检索反馈）。返回 (是否成功, 说明)。

        同步维护 memories 行 + content_hash 与 FTS5 索引（先删后插）。
        """
        zh = envcfg.lang() == "zh"
        if feedback is not None and feedback not in ("helpful", "stale"):
            return False, (
                "feedback 只能是 helpful 或 stale"
                if zh else "feedback must be 'helpful' or 'stale'"
            )
        parsed_expiry: str | None = None
        if expires_at is not None:
            exp_raw = str(expires_at).strip()
            if exp_raw == "":
                parsed_expiry = ""
            else:
                try:
                    parsed_expiry = _parse_expiry_date(exp_raw)
                except ValueError as exc:
                    return False, str(exc)

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE id = ?", (int(memory_id),)
            ).fetchone()
            if not row:
                return False, f"id={memory_id} 不存在" if zh else f"id={memory_id} does not exist"
            if row["kind"] in {"handoff", "checkpoint", "baseline"}:
                return False, (
                    "交接和基线必须通过 checkpoint_put 或 handoff_put 校验版本并发布"
                    if zh else "Handoff, checkpoint, and baseline records must be updated via checkpoint_put or handoff_put."
                )

            new_title = (title if title is not None else row["title"])
            new_title = (new_title or "").strip()[:200] or ("(无标题)" if zh else "(untitled)")
            new_content = (content if content is not None else row["content"])
            new_content = (new_content or "").strip()

            new_hash = self._hash(row["project"], new_title, new_content)
            text_changed = new_hash != row["content_hash"]

            if meta is not None:
                base_meta: dict[str, Any] = dict(meta) if isinstance(meta, dict) else {}
            else:
                try:
                    loaded = json.loads(row["meta_json"] or "{}")
                    base_meta = dict(loaded) if isinstance(loaded, dict) else {}
                except ValueError:
                    base_meta = {}

            if parsed_expiry is not None:
                if parsed_expiry == "":
                    base_meta.pop("expires_at", None)
                    base_meta.pop("review_by", None)
                else:
                    base_meta["expires_at"] = parsed_expiry
                    base_meta.pop("review_by", None)

            if feedback is not None:
                prev_fb = base_meta.get("feedback")
                fb = dict(prev_fb) if isinstance(prev_fb, dict) else {}
                fb["helpful"] = int(fb.get("helpful") or 0)
                fb["stale"] = int(fb.get("stale") or 0)
                fb[feedback] += 1
                fb["last_at"] = now_iso()
                base_meta["feedback"] = fb

            new_meta = (
                json.dumps(base_meta, ensure_ascii=False, sort_keys=True)
                if (meta is not None or parsed_expiry is not None or feedback is not None)
                else row["meta_json"]
            )
            if not text_changed and new_meta == row["meta_json"]:
                return True, "内容没有变化" if zh else "No changes"

            if text_changed:
                dup = self._conn.execute(
                    "SELECT id FROM memories WHERE content_hash = ? AND id != ?",
                    (new_hash, int(memory_id)),
                ).fetchone()
                if dup:
                    return False, (
                        f"与 id={dup['id']} 内容重复，未修改"
                        if zh else f"Duplicate of id={dup['id']}; unchanged"
                    )

            try:
                self._conn.execute(
                    "UPDATE memories SET title=?, content=?, content_hash=?, meta_json=?, updated_at=? "
                    "WHERE id=?",
                    (new_title, new_content, new_hash, new_meta, now_iso(), int(memory_id)),
                )
                if text_changed:
                    self._fts_put(int(memory_id), new_title, new_content)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return True, "已更新" if zh else "Updated"

    def get_memory(self, memory_id: int) -> Memory | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM memories WHERE id = ?", (int(memory_id),)
            ).fetchone()
        return Memory.from_row(r) if r else None

    def rollback(self) -> None:
        """把残留的写事务退掉。工具调用抛异常时由 server 的兜底逻辑调用。"""
        with self._lock:
            try:
                if self._conn.in_transaction:
                    self._conn.rollback()
            except Exception:  # noqa: BLE001
                pass

    def resolve_pitfall(self, project: str, memory_id: int, action: str, evidence: str) -> tuple[bool, str]:
        """Reversible, evidence-backed resolution. Never retire on retrieval feedback alone."""
        if not isinstance(project, str) or not project.strip() or action not in ("resolve", "reopen"):
            return False, "Supply project and resolution (resolve or reopen)."
        if not isinstance(evidence, str) or not 1 <= len(evidence.strip()) <= 500:
            return False, "Provide 1–500 characters of verification evidence."
        project = self.normalize_project(project)
        mid = int(memory_id)
        closing = action == "resolve"
        target = "superseded" if closing else "active"
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE id=? AND project=? AND kind='pitfall'", (mid, project)
            ).fetchone()
            if not row:
                return False, "No matching pitfall in this project."
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except ValueError:
                return False, "Invalid memory metadata."
            if not isinstance(meta, dict) or not isinstance(meta.get("resolution_history", []), list):
                return False, "Invalid resolution metadata."
            history = meta.setdefault("resolution_history", [])
            last = history[-1] if history and isinstance(history[-1], dict) else {}
            if row["superseded_by"] is not None:
                return False, "This record was replaced by another memory."
            if row["status"] == target and last.get("action") == action:
                return True, "Already resolved." if closing else "Already reopened."
            if (closing and row["status"] != "active") or (not closing and (
                row["status"] != "superseded" or last.get("action") != "resolve"
            )):
                return False, "Only active pitfalls can be resolved and only resolved pitfalls reopened."
            ts = now_iso()
            history.append({"action": action, "at": ts, "evidence": evidence.strip()})
            cur = self._conn.execute(
                "UPDATE memories SET status=?, meta_json=?, updated_at=? WHERE id=? AND project=? "
                "AND kind='pitfall' AND status=? AND superseded_by IS NULL AND content_hash=? AND meta_json IS ?",
                (target, json.dumps(meta, ensure_ascii=False, sort_keys=True), ts, mid, project,
                 row["status"], row["content_hash"], row["meta_json"]),
            )
            if cur.rowcount != 1:
                return False, "Memory changed concurrently. Re-read before retrying."
            if not closing:
                self._fts_put(mid, row["title"], row["content"])
        return True, "Resolved." if closing else "Reopened."

    def set_status(self, memory_id: int, status: str, superseded_by: int | None = None) -> None:
        mid = int(memory_id)
        with self._lock:
            try:
                self._conn.execute(
                    "UPDATE memories SET status=?, superseded_by=?, updated_at=? WHERE id=?",
                    (status, superseded_by, now_iso(), mid),
                )
                if status == "archived":
                    self._conn.execute("DELETE FROM memories_fts WHERE rowid=?", (mid,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
