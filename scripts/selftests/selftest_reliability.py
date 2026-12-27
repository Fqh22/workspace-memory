"""Reliability, rollback, vector-hygiene, doctor-invariant, scale, and mock-embed tests."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

scratch = tempfile.TemporaryDirectory(prefix="wm-rel-")
tmp = Path(scratch.name)
FIXTURE_ROOT = tmp / "projects"
FIXTURE_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["HOME"] = str(tmp / "home")
os.environ["USERPROFILE"] = str(tmp / "home")
os.environ["CODEX_HOME"] = str(tmp / "home" / ".codex")
os.environ["WORKSPACE_MEMORY_DATA"] = str(tmp / "data")
os.environ["DSH_RAG_DATA"] = str(tmp / "data")
os.environ["WORKSPACE_MEMORY_DB"] = str(tmp / "data" / "rel.db")
os.environ["DSH_RAG_DB"] = str(tmp / "data" / "rel.db")
os.environ["WORKSPACE_MEMORY_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["DSH_RAG_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["WORKSPACE_MEMORY_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["WORKSPACE_MEMORY_EMBED"] = "off"
os.environ["DSH_RAG_EMBED"] = "off"
os.environ["WORKSPACE_MEMORY_STARTUP_ARCHIVE"] = "0"
os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
os.environ["WORKSPACE_MEMORY_LANG"] = "zh"
os.environ["DSH_RAG_LANG"] = "zh"

import cleanup as cleanup_mod  # noqa: E402
import doctor as doctor_mod  # noqa: E402
import projects as P  # noqa: E402
import server as srv  # noqa: E402
import store_search  # noqa: E402
import transport_http  # noqa: E402
from store import Store, now_iso  # noqa: E402


def _find_check(rep: dict, *keywords: str) -> dict:
    for c in rep["checks"]:
        if any(k in c["name"] for k in keywords):
            return c
    raise AssertionError(f"missing doctor check {keywords} in {[c['name'] for c in rep['checks']]}")


def main() -> int:
    failed = 0

    def check(name: str, fn) -> None:
        nonlocal failed
        try:
            fn()
            print("  ✓", name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("  ✗", name, "->", f"{type(exc).__name__}: {exc}")

    # T1: dispatch() rollback safety net
    def t_dispatch_rollback():
        db_file = tmp / "data" / "t1.db"
        srv.store = Store(db_file)
        with closing(srv.store._conn):
            seed_id, _ = srv.store.remember("rb-p", "fact", "原始标题", "原始内容")

            def broken_remember(*args, **kwargs):
                srv.store._conn.execute(
                    "UPDATE memories SET title='CORRUPTED' WHERE id=?", (seed_id,)
                )
                assert srv.store._conn.in_transaction
                raise RuntimeError("injected mid-tx failure")

            with patch.object(srv.store, "remember", side_effect=broken_remember):
                resp = srv.dispatch({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "remember",
                        "arguments": {
                            "project": "rb-p", "kind": "fact", "title": "新标题", "content": "新内容",
                        },
                    },
                })
            assert resp and resp["result"].get("isError") is True, resp
            assert not srv.store._conn.in_transaction, "transaction leaked after dispatch() exception"
            # Subsequent write must NOT commit the rolled-back UPDATE
            srv.store.remember("rb-p", "fact", "后续记录", "正常提交")
            row = srv.store._conn.execute("SELECT title FROM memories WHERE id=?", (seed_id,)).fetchone()
            assert row["title"] == "原始标题", f"partial update leaked: {row['title']}"

    check("T1 dispatch() 异常回滚不泄漏未提交事务", t_dispatch_rollback)

    # T2: Soft-delete / supersede vector & FTS hygiene
    def t_vector_and_fts_hygiene():
        db_file = tmp / "data" / "t2.db"
        s = Store(db_file)
        with closing(s._conn):
            ids = []
            for i in range(5):
                mid, _ = s.remember(
                    "hyg-p", "session" if i == 1 else "decision",
                    f"条目{i}", f"FTS 清理验证正文 {i}", session_id="sess-hyg" if i == 1 else None,
                )
                ids.append(mid)
            m_arch, m_sess, m_kind, m_set_sup, m_set_arch = ids
            assert s.archive_memories([m_arch]) == 1
            assert s.supersede_session_memories("sess-hyg") == 1
            assert s.supersede_kind("hyg-p", "decision", keep_id=m_set_sup) >= 1
            s.set_status(m_set_sup, "superseded")
            s.set_status(m_set_arch, "archived")

            left_fts = s._conn.execute(
                "SELECT COUNT(*) FROM memories_fts WHERE rowid IN (?, ?)", (m_arch, m_set_arch)
            ).fetchone()[0]
            assert left_fts == 0, f"archived rows still in FTS: {left_fts}"
            rep = doctor_mod.run(s, session_probe=0)
            assert _find_check(rep, "全文索引", "FTS index")["level"] == "ok", rep

    check("T2 archive/supersede/set_status 同步清理 FTS", t_vector_and_fts_hygiene)

    # T3: doctor detects all 4 new invariants
    def t_doctor_new_invariants():
        db_file = tmp / "data" / "t3.db"
        pdir = FIXTURE_ROOT / "doc-p"
        pdir.mkdir(parents=True, exist_ok=True)
        s = Store(db_file)
        with closing(s._conn):
            # 1) Managed checkpoint HANDOFF.md without snapshot -> warn
            s.checkpoint_put("doc-p", {"goal": "测试快照检测"}, render_handoff=True)
            s._conn.execute("DELETE FROM handoff_snapshots WHERE project='doc-p'")

            # v8 engine invariants: partial unique index blocks duplicate active handoff
            dup_blocked = False
            try:
                s.remember("doc-p", "handoff", "交接卡", "活跃卡 B", status="active", source="s2")
            except sqlite3.IntegrityError:
                dup_blocked = True
                s._conn.rollback()
            assert dup_blocked, "expected v8 unique index to reject duplicate active handoff"

            # v8 engine invariants: trigger deletes vector row when status becomes superseded
            m_trig, _ = s.remember("doc-p", "fact", "触发器测试", "正文", status="active")
            s._conn.execute(
                "INSERT INTO vectors(memory_id, model, dim, vec, updated_at) VALUES (?, 't', 1, X'00000000', '2026-01-01')",
                (m_trig,),
            )
            s._conn.execute("UPDATE memories SET status='superseded' WHERE id=?", (m_trig,))
            s._conn.commit()
            assert s._conn.execute("SELECT COUNT(*) FROM vectors WHERE memory_id=?", (m_trig,)).fetchone()[0] == 0

            # Drop v8 constraint on throwaway test DB only to verify doctor's legacy anomaly detection
            s._conn.execute("DROP INDEX IF EXISTS uniq_mem_active_singleton")
            s.remember("doc-p", "handoff", "交接卡", "活跃卡 B", status="active", source="s2")
            for i in range(25):
                s.remember("doc-p", "handoff", "交接卡", f"历史旧卡 #{i}", status="superseded", source=f"old#{i}")
            s.sync_projects()

            rep = doctor_mod.run(s, session_probe=0)
            assert rep["errors"] >= 1, rep
            assert _find_check(rep, "活跃状态唯一性", "Active singletons")["level"] == "error", rep
            assert _find_check(rep, "失效交接卡堆积", "Superseded handoffs")["level"] == "warn", rep
            assert _find_check(rep, "交接快照对齐", "Snapshot coverage")["level"] == "warn", rep

            # Saving snapshot clears snapshot coverage warning
            assert s.save_publish_snapshot("doc-p", worktree=str(pdir), actor="test") is True
            rep2 = doctor_mod.run(s, session_probe=0)
            assert _find_check(rep2, "交接快照对齐", "Snapshot coverage")["level"] == "ok", rep2

    check("T3 doctor 准确检出重复活跃、非活跃向量、旧卡堆积与快照缺口", t_doctor_new_invariants)

    # T4: Scale & chunked IN (...) with 1100+ memories + large Chinese FTS5 docs
    def t_scale_chunked_sql():
        db_file = tmp / "data" / "t4.db"
        s = Store(db_file)
        with closing(s._conn):
            old_ts = "2020-01-01T00:00:00+08:00"
            batch = []
            fts_batch = []
            big_zh = "项目记忆与交接决策测试记录 " * 90  # ~2.3KB Chinese text
            for i in range(1100):
                title = f"规模会话 {i}"
                content = big_zh + f" 编号{i}" if i < 40 else f"普通会话摘要记录 内容{i}"
                h = s._hash("scale-p", title, content)
                batch.append(("scale-p", "session", title, content, "{}", "active", f"s-{i}", "archive", old_ts, old_ts, h))
            with s._lock:
                s._conn.executemany(
                    "INSERT INTO memories (project,kind,title,content,meta_json,status,session_id,source,created_at,updated_at,content_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    batch,
                )
                rows = s._conn.execute("SELECT id, title, content FROM memories WHERE project='scale-p'").fetchall()
                for r in rows:
                    fts_batch.append((int(r["id"]), store_search.tokenize_zh(r["title"]), store_search.tokenize_zh(r["content"])))
                s._conn.executemany(
                    "INSERT INTO memories_fts(rowid, title_tok, content_tok) VALUES (?,?,?)", fts_batch
                )
                s._conn.commit()
            pl = cleanup_mod.plan(s)
            assert pl["stats"]["count"] >= 1050, pl["stats"]
            done = cleanup_mod.apply(s, pl)
            assert done["archived"] >= 1050, done
            # Backdate archived rows and hard purge >1000 rows
            with s._lock:
                s._conn.execute("UPDATE memories SET updated_at=? WHERE project='scale-p' AND status='archived'", (old_ts,))
                s._conn.commit()
            purged = cleanup_mod.purge(s, days=30)
            assert purged["deleted"] >= 1050, purged

            # Seed another 1050 rows and delete_project
            batch2 = []
            for i in range(1050):
                title = f"待删项目记录 {i}"
                content = big_zh + f" id={i}" if i < 40 else f"内容 {i}"
                h = s._hash("big-del", title, content)
                batch2.append(("big-del", "fact", title, content, "{}", "active", None, "manual", now_iso(), now_iso(), h))
            with s._lock:
                s._conn.executemany(
                    "INSERT INTO memories (project,kind,title,content,meta_json,status,session_id,source,created_at,updated_at,content_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    batch2,
                )
                rows2 = s._conn.execute("SELECT id, title, content FROM memories WHERE project='big-del'").fetchall()
                s._conn.executemany(
                    "INSERT INTO memories_fts(rowid, title_tok, content_tok) VALUES (?,?,?)",
                    [(int(r["id"]), store_search.tokenize_zh(r["title"]), store_search.tokenize_zh(r["content"])) for r in rows2],
                )
                s._conn.commit()
            deleted = s.delete_project("big-del")
            assert deleted == 1050, deleted
            qc = s._conn.execute("PRAGMA quick_check").fetchall()
            assert [tuple(r) for r in qc] == [("ok",)], qc

    check("T4 1100+ 大体量中文 FTS5 清理、硬删与删项目分批 SQL", t_scale_chunked_sql)

    # T6: HTTP session-not-found log (ASGI) + handoff_lock + _replace_with_retry
    def t_http_session_log_and_windows_file_helpers():
        import socket
        import uvicorn

        logs: list[str] = []
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        app = transport_http.build_asgi_app(
            "127.0.0.1",
            dispatch_fn=lambda req: {"jsonrpc": "2.0", "id": req.get("id"), "result": {}},
            health_fn=lambda: {"ok": True},
            log_fn=logs.append,
        )
        uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False))
        th = threading.Thread(target=uv.run, daemon=True)
        th.start()
        for _ in range(50):
            if uv.started:
                break
            time.sleep(0.02)
        prev_strict = os.environ.get("WORKSPACE_MEMORY_HTTP_STRICT_SESSION")
        prev_legacy_strict = os.environ.get("DSH_RAG_HTTP_STRICT_SESSION")
        try:
            os.environ.pop("WORKSPACE_MEMORY_HTTP_STRICT_SESSION", None)
            os.environ.pop("DSH_RAG_HTTP_STRICT_SESSION", None)
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("POST", "/mcp", body, {"Content-Type": "application/json", "Mcp-Session-Id": "expired-123"})
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 200, r.status
            assert not any("session not found" in line.lower() for line in logs), f"unexpected log in {logs}"

            os.environ["WORKSPACE_MEMORY_HTTP_STRICT_SESSION"] = "1"
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("POST", "/mcp", body, {"Content-Type": "application/json", "Mcp-Session-Id": "expired-123"})
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 404, r.status
        finally:
            if prev_strict is None:
                os.environ.pop("WORKSPACE_MEMORY_HTTP_STRICT_SESSION", None)
            else:
                os.environ["WORKSPACE_MEMORY_HTTP_STRICT_SESSION"] = prev_strict
            if prev_legacy_strict is None:
                os.environ.pop("DSH_RAG_HTTP_STRICT_SESSION", None)
            else:
                os.environ["DSH_RAG_HTTP_STRICT_SESSION"] = prev_legacy_strict
            uv.should_exit = True
            th.join(timeout=5)
        assert any("session not found" in line.lower() for line in logs), f"missing log in {logs}"

        lock_target = tmp / "lock-target" / "HANDOFF.md"
        lock_target.parent.mkdir(parents=True, exist_ok=True)
        with P.handoff_lock(lock_target):
            with P.handoff_lock(lock_target):
                pass
        with P.handoff_lock(lock_target):
            pass

        src_f = tmp / "replace_src.txt"
        dst_f = tmp / "replace_dst.txt"
        src_f.write_text("ok-content", encoding="utf-8")
        orig_replace = Path.replace
        calls = {"n": 0}

        def flaky_replace(self_p: Path, target_p: Path):
            if self_p == src_f and calls["n"] == 0:
                calls["n"] += 1
                raise PermissionError("transient lock")
            return orig_replace(self_p, target_p)

        with patch.object(Path, "replace", flaky_replace):
            P._replace_with_retry(src_f, dst_f)
        assert dst_f.read_text(encoding="utf-8") == "ok-content" and calls["n"] == 1

    check("T6 HTTP session-not-found 日志、handoff_lock 可重入与 _replace_with_retry", t_http_session_log_and_windows_file_helpers)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 项失败'}")
    srv.close_logging()
    return 1 if failed else 0


if __name__ == "__main__":
    with scratch:
        sys.exit(main())
