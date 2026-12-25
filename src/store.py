"""存储与检索层：SQLite + FTS5(中文 bigram) + 向量余弦，RRF 融合。

表结构见 schema.py（v5：meta / projects / memories / sessions / vectors）。

为什么不用向量数据库：
- 单机个人规模（万条以内），SQLite + numpy 暴力检索是毫秒级；
- 少一个常驻服务、少一个故障点、备份就是一个 .db 文件；
- FTS5 和向量在同一个事务里，天然一致。

中文检索为什么用 bigram：
- FTS5 的 unicode61 不切中文，整段会变成一个 token，检索基本失效；
- 按两字滑窗切分后，"项目记忆" → "项目 目记 记忆"，召回率足够且实现简单。
"""
from __future__ import annotations

import hashlib
import json
import queue
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import PureWindowsPath
from typing import Any

import envcfg
import paths
import projects as projects_mod
import schema
from store_collab import CollabMixin
from store_handoff import HandoffMixin
from store_search import SearchMixin, _pack_f32, tokenize_zh

ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent
# 数据目录可整体搬走（DSH_RAG_DATA），单库仍可用 DSH_RAG_DB 精确指定
DB_PATH = __import__("pathlib").Path(
    envcfg.get("DB") or (paths.DATA_ROOT / "memory.db")
)

# 一个项目最多保留的 active checkpoint 数（更早的自动 superseded，可追溯）
MAX_ACTIVE_CHECKPOINTS = 1

# 允许被 remember(supersedes_id=...) 替代的用户记忆类型；禁止替代 checkpoint/handoff/baseline/session 等系统记录
SUPERSEDEABLE_KINDS = ("decision", "pitfall", "fact", "todo", "note")
_SUPERSEDEABLE_SQL = "('decision','pitfall','fact','todo','note')"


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


class Store(SearchMixin, HandoffMixin, CollabMixin):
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
        # 至少三个进程会写这个库：MCP 服务、归档守护、运维脚本。默认 busy_timeout=0
        # 时后到的写入直接报 database is locked，不是数据问题，等一会儿就过去了。
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self.migration = schema.ensure(self._conn, self.db_path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        # 页面层（长文档）是可选的独立子系统：**不由 store 兜底建表**，
        # 由真正用到它的入口调用 pages.ensure(store)（P2 拆层）。
        self._vec_cache: tuple[str, Any, list[int]] | None = None
        # 后台向量化队列（按需启动单工作线程，避免阻塞写入）
        self._embed_queue: queue.Queue[tuple[int, str, str] | None] = queue.Queue(maxsize=256)
        self._embed_thread: threading.Thread | None = None
        self._embed_lock = threading.Lock()
        self._embed_cond = threading.Condition(self._embed_lock)
        self._embed_pending: dict[int, int] = {}
        self._closing = False
        self._closed = False
        # 最近一次危险操作（删项目）留下的备份路径，给 CLI / 面板回显用
        self.last_backup: str | None = None
        if self.migration.get("migrated"):
            self.sync_projects()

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

    # ----------------------------------------------------------------- 项目
    def _known_projects(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT name FROM projects ORDER BY name").fetchall()
        return [r["name"] for r in rows]

    def normalize_project(self, name: str | None) -> str:
        return projects_mod.normalize(name, self._known_projects())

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

    # ----------------------------------------------------------------- write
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
        self, project: str | None, ids: list[int], *, active_only: bool = True
    ) -> list[Memory]:
        """Exact primary-key batch lookup (O(k), never limited by recent-window truncation)."""
        clean = [int(i) for i in dict.fromkeys(ids) if isinstance(i, int) and not isinstance(i, bool) and i > 0][:50]
        if not clean:
            return []
        ph = ",".join("?" * len(clean))
        sql = f"SELECT * FROM memories WHERE id IN ({ph})"
        params: list[Any] = list(clean)
        if project:
            sql += " AND project = ?"
            params.append(self.normalize_project(project))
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
                    need_reembed = False
                    effective_status = row["status"]
                    want_reactivate = revive or (
                        bool(supersedes_id)
                        and status == "active"
                        and kind in SUPERSEDEABLE_KINDS
                        and row["kind"] in SUPERSEDEABLE_KINDS
                    )
                    if want_reactivate and row["status"] != status:
                        was_archived = row["status"] == "archived" and status == "active"
                        if was_archived:
                            need_reembed = True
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
                        if was_archived:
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
                        sup_cur = self._conn.execute(
                            f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? "
                            f"WHERE id=? AND project=? AND status='active' AND kind IN {_SUPERSEDEABLE_SQL}",
                            (int(row["id"]), now_iso(), int(supersedes_id), project),
                        )
                        if sup_cur.rowcount:
                            self._conn.execute("DELETE FROM vectors WHERE memory_id=?", (int(supersedes_id),))
                            self._invalidate_vec_cache()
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
            if need_reembed:
                self._reembed(mid_existing, title, content)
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
                    sup_cur = self._conn.execute(
                        f"UPDATE memories SET status='superseded', superseded_by=?, updated_at=? "
                        f"WHERE id=? AND project=? AND status='active' AND kind IN {_SUPERSEDEABLE_SQL}",
                        (mid, now_iso(), int(supersedes_id), project),
                    )
                    if sup_cur.rowcount:
                        self._conn.execute("DELETE FROM vectors WHERE memory_id=?", (int(supersedes_id),))
                self._fts_put(mid, title, content)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._invalidate_vec_cache()
            return mid, True


    # ------------------------------------------------------------- checkpoint


    # --------------------------------------------------------------- 草稿
    # 归档会自动写「状态草稿」：status='draft'，**不参与检索、不进 pack**。
    # 模型只需看一眼、确认后 promote —— 把「手写交接」变成「审阅草稿」。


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

    # --------------------------------------------------------------- 归档/恢复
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
            self._invalidate_vec_cache()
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
        if not ok:
            return False
        # 归档时 cleanup 删过向量。只把状态改回来会得到「关键词搜得到、语义搜不到」
        # 的半残记忆 —— 比不恢复更难发现，所以这里补一次。
        if row:
            self.schedule_reembed(int(memory_id), row["title"], row["content"])
        return True

    # ----------------------------------------------------------------- 会话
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

    # ----------------------------------------------------------------- write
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
        reembed: bool = True,
        meta: dict[str, Any] | None = None,
        expires_at: str | None = None,
        feedback: str | None = None,
    ) -> tuple[bool, str]:
        """就地修改一条记忆（正文/元数据/复审到期日/检索反馈）。返回 (是否成功, 说明)。

        同步维护三样东西，漏一个就会出现「改完搜不到」或「改了还按旧内容召回」：
        1. memories 行 + content_hash（唯一约束，改了要查重）
        2. FTS 索引（rowid 对齐，先删后插）
        3. 向量 —— 正文变化时默认由本方法异步入队重算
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
            if text_changed:
                self._invalidate_vec_cache()

        if reembed and text_changed:
            self.schedule_reembed(int(memory_id), new_title, new_content)

        return True, "已更新" if zh else "Updated"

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

    def _embed_worker(self) -> None:
        while True:
            item = self._embed_queue.get()
            if item is None:
                self._embed_queue.task_done()
                break
            mid, title, content = item
            try:
                if not self._closing:
                    with self._lock:
                        row = self._conn.execute(
                            "SELECT title, content, status FROM memories WHERE id = ?", (mid,)
                        ).fetchone()
                    if row and row["status"] == "active":
                        import embed

                        use_title = row["title"] or title
                        use_content = row["content"] or content
                        vecs = embed.embed([f"{use_title}\n{use_content}"])
                        if vecs and not self._closing:
                            dim, raw = _pack_f32(vecs[0])
                            with self._lock:
                                row2 = self._conn.execute(
                                    "SELECT status FROM memories WHERE id = ?", (mid,)
                                ).fetchone()
                                if row2 and row2["status"] == "active":
                                    try:
                                        self._conn.execute(
                                            """INSERT OR REPLACE INTO vectors(memory_id, model, dim, vec, updated_at)
                                               VALUES (?,?,?,?,?)""",
                                            (mid, embed.MODEL_NAME, dim, raw, schema.now_iso()),
                                        )
                                        self._conn.commit()
                                    except Exception:
                                        self._conn.rollback()
                                        raise
                                    self._invalidate_vec_cache()
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._embed_cond:
                    left = self._embed_pending.get(mid, 1) - 1
                    if left <= 0:
                        self._embed_pending.pop(mid, None)
                    else:
                        self._embed_pending[mid] = left
                    if not self._embed_pending:
                        self._embed_cond.notify_all()
                self._embed_queue.task_done()

    def schedule_reembed(self, memory_id: int, title: str, content: str) -> bool:
        """将向量重算投递到后台队列；ASYNC_EMBED 关闭时回退同步执行。"""
        import embed

        if embed.BACKEND == "off":
            return False
        async_flag = envcfg.get("ASYNC_EMBED", "1").strip().lower()
        if async_flag in ("0", "false", "no", "off"):
            self._reembed(int(memory_id), title, content)
            return True
        mid = int(memory_id)
        with self._embed_cond:
            if self._closing or self._closed:
                return False
            if self._embed_thread is None or not self._embed_thread.is_alive():
                self._embed_thread = threading.Thread(
                    target=self._embed_worker,
                    name="wm-embed-worker",
                    daemon=True,
                )
                self._embed_thread.start()
            try:
                self._embed_queue.put_nowait((mid, title, content))
            except queue.Full:
                return False
            self._embed_pending[mid] = self._embed_pending.get(mid, 0) + 1
        return True

    def embed_queue_size(self) -> int:
        with self._embed_cond:
            return sum(self._embed_pending.values())

    def flush_embed_queue(self, timeout: float = 5.0) -> bool:
        import time as _time

        deadline = _time.monotonic() + max(0.0, float(timeout))
        with self._embed_cond:
            while self._embed_pending:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    return False
                self._embed_cond.wait(timeout=remaining)
            return True

    def close(self) -> None:
        """停止后台向量线程并关闭 SQLite 连接（幂等）。"""
        thread: threading.Thread | None = None
        with self._embed_cond:
            if self._closed:
                return
            self._closing = True
            thread = self._embed_thread
            if thread is not None and thread.is_alive():
                try:
                    self._embed_queue.put_nowait(None)
                except queue.Full:
                    pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._embed_cond:
            self._closed = True
            self._embed_pending.clear()
            self._embed_cond.notify_all()
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _reembed(self, memory_id: int, title: str, content: str) -> None:
        """重算一条记忆的向量。

        失败不算错：关键词检索仍然可用，下次 reembed/backfill 会补上。
        所有「改了正文」的路径都该走这里，漏一个就会「改了还按旧内容召回」。
        """
        try:
            import embed  # 延迟导入：纯文本操作不必付这份开销

            vecs = embed.embed([f"{title}\n{content}"])
            if vecs:
                self.add_vector(int(memory_id), vecs[0], embed.MODEL_NAME)
        except Exception:  # noqa: BLE001
            pass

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

    def set_status(self, memory_id: int, status: str, superseded_by: int | None = None) -> None:
        mid = int(memory_id)
        with self._lock:
            try:
                self._conn.execute(
                    "UPDATE memories SET status=?, superseded_by=?, updated_at=? WHERE id=?",
                    (status, superseded_by, now_iso(), mid),
                )
                if status in ("superseded", "archived"):
                    self._conn.execute("DELETE FROM vectors WHERE memory_id=?", (mid,))
                if status == "archived":
                    self._conn.execute("DELETE FROM memories_fts WHERE rowid=?", (mid,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        if status in ("superseded", "archived"):
            self._invalidate_vec_cache()

    # ----------------------------------------------------------------- read


    # ----------------------------------------------------------------- pack


    # ----------------------------------------------------------------- 总览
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

    def get_handoff(self, project: str) -> Memory | None:
        project = self.normalize_project(project)
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM memories WHERE project=? AND kind='handoff' AND status='active' "
                "ORDER BY id DESC LIMIT 1",
                (project,),
            ).fetchone()
        return Memory.from_row(r) if r else None

    def projects(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM v_project_stats ORDER BY last_update DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def recent(self, project: str | None = None, limit: int = 20) -> list[Memory]:
        sql = "SELECT * FROM memories WHERE status='active'"
        params: list[Any] = []
        if project:
            sql += " AND project=?"
            params.append(self.normalize_project(project))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [Memory.from_row(r) for r in rows]

    def recent_by_kinds(
        self, project: str | None, kinds: tuple[str, ...] | list[str], limit: int = 50,
    ) -> list[Memory]:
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
        return [Memory.from_row(r) for r in rows]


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

    # ------------------------------------------------- snapshots & work claims


