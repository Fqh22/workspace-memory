"""Feature tests for v1.5 additions: async embed queue, expiry reminders, feedback loop, and bundles."""
from __future__ import annotations

import importlib
import json
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import bundle  # noqa: E402
import cleanup  # noqa: E402
import doctor  # noqa: E402
import embed as embed_mod  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
from store import Store  # noqa: E402

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _iso_days(delta_days: int) -> str:
    return (datetime.now().astimezone().date() + timedelta(days=delta_days)).isoformat()


def _setup_workspace(tmp_path: Path, monkeypatch, lang: str = "en"):
    ws = tmp_path / "ws"
    proj_dir = ws / "demo-proj"
    proj_dir.mkdir(parents=True)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECTS_ROOT", str(ws))
    monkeypatch.setenv("DSH_RAG_PROJECTS_ROOT", str(ws))
    monkeypatch.setenv("WORKSPACE_MEMORY_DATA", str(data_dir))
    monkeypatch.setenv("DSH_RAG_DATA", str(data_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_LANG", lang)
    monkeypatch.setenv("DSH_RAG_LANG", lang)
    monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "off")
    monkeypatch.setenv("DSH_RAG_EMBED", "off")
    monkeypatch.setenv("WORKSPACE_MEMORY_DOCTOR_DSH", "0")
    monkeypatch.setenv("DSH_RAG_DOCTOR_DSH", "0")
    monkeypatch.setenv("WORKSPACE_MEMORY_SAVE_LAST_PACK", "0")
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    importlib.reload(embed_mod)
    return ws, proj_dir


def test_async_embed_queue_and_archive_guard(tmp_path: Path, monkeypatch):
    _setup_workspace(tmp_path, monkeypatch, lang="en")
    gate = threading.Event()
    calls: list[list[str]] = []
    block_second = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            texts = body.get("input") or []
            calls.append(list(texts))
            if any("archived-before-flush" in t for t in texts):
                block_second.set()
                gate.wait(timeout=5.0)
            else:
                time.sleep(0.05)
            data = [{"index": i, "embedding": [0.1, 0.2, 0.3, 0.4]} for i in range(len(texts))]
            raw = json.dumps({"data": data}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format, *args):
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    store = Store(tmp_path / "async.db")
    try:
        # When backend is off, schedule_reembed returns False immediately
        assert store.schedule_reembed(1, "t", "c") is False

        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "openai")
        monkeypatch.setenv("DSH_RAG_EMBED", "openai")
        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_BASE_URL", f"http://127.0.0.1:{port}/v1")
        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_MODEL", "mock-emb")
        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_DIM", "4")
        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_API_KEY", "test-key")
        monkeypatch.setenv("WORKSPACE_MEMORY_ASYNC_EMBED", "1")
        importlib.reload(embed_mod)

        handlers = mcp_tools.make_handlers(
            get_store=lambda: store,
            get_runtime=lambda: {"pid": 1, "code_rev": "test", "src_digest": "abc", "started_at": "now", "db_path": str(store.db_path), "transport": "http"},
            log_fn=lambda _: None,
        )
        res = handlers["remember"]({
            "project": "demo-proj",
            "kind": "fact",
            "title": "Queue test",
            "content": "First async item",
        })
        txt = res["content"][0]["text"]
        assert "embedding queued" in txt
        assert not _CJK_RE.search(txt)
        assert store.flush_embed_queue(timeout=5.0) is True
        assert store.embed_queue_size() == 0
        with store._lock:
            vec_count = store._conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
        assert vec_count == 1

        # Archive while embedding request is in flight: vector must NOT be written
        mid2, _ = store.remember("demo-proj", "note", "Race note", "archived-before-flush")
        assert store.schedule_reembed(mid2, "Race note", "archived-before-flush") is True
        assert block_second.wait(timeout=3.0)
        store.archive_memories([mid2])
        gate.set()
        assert store.flush_embed_queue(timeout=5.0) is True
        with store._lock:
            vec2 = store._conn.execute("SELECT COUNT(*) FROM vectors WHERE memory_id=?", (mid2,)).fetchone()[0]
        assert vec2 == 0
    finally:
        gate.set()
        store.close()
        srv.shutdown()
        srv.server_close()
        monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "off")
        monkeypatch.setenv("DSH_RAG_EMBED", "off")
        importlib.reload(embed_mod)


def test_expiry_reminders_in_pack_and_doctor(tmp_path: Path, monkeypatch):
    _setup_workspace(tmp_path, monkeypatch, lang="en")
    store = Store(tmp_path / "expiry.db")
    try:
        handlers = mcp_tools.make_handlers(
            get_store=lambda: store,
            get_runtime=lambda: {"pid": 1, "code_rev": "test", "src_digest": "abc", "started_at": "now", "db_path": str(store.db_path), "transport": "http"},
            log_fn=lambda _: None,
        )
        bad = handlers["remember"]({
            "project": "demo-proj",
            "kind": "decision",
            "title": "Bad date",
            "content": "Should fail validation",
            "expires_at": "not-a-date",
        })
        assert bad["isError"] is True

        soon_id, _ = store.remember("demo-proj", "decision", "Soon review", "Needs review soon", meta={"expires_at": _iso_days(2)})
        past_id, _ = store.remember("demo-proj", "pitfall", "Past due", "Already expired item", meta={"review_by": _iso_days(-1)})
        far_id, _ = store.remember("demo-proj", "fact", "Far future", "Not due yet", meta={"expires_at": _iso_days(30)})

        due = store.expiring_memories("demo-proj", within_days=7)
        due_ids = [d["id"] for d in due]
        assert past_id in due_ids and soon_id in due_ids and far_id not in due_ids

        pack = store.handoff_pack("demo-proj")
        assert len(pack["expiring"]) == 2

        pack_res = handlers["handoff_pack"]({"project": "demo-proj"})
        pack_text = pack_res["content"][0]["text"]
        assert "Review/expiry reminder" in pack_text
        assert not _CJK_RE.search(pack_text)

        rep = doctor.run(store, session_probe=0)
        exp_check = next(c for c in rep["checks"] if c["name"] == "Expiring memories")
        assert exp_check["level"] == "warn"
        assert not _CJK_RE.search(doctor.format_report(rep))

        # Clear expiry via memory_update tool
        upd1 = handlers["memory_update"]({"id": soon_id, "expires_at": ""})
        upd2 = handlers["memory_update"]({"id": past_id, "expires_at": ""})
        assert upd1["isError"] is False and upd2["isError"] is False
        assert store.expiring_memories("demo-proj", within_days=7) == []
        rep2 = doctor.run(store, session_probe=0)
        exp_check2 = next(c for c in rep2["checks"] if c["name"] == "Expiring memories")
        assert exp_check2["level"] == "ok"
    finally:
        store.close()


def test_feedback_rerank_and_cleanup_review(tmp_path: Path, monkeypatch):
    _setup_workspace(tmp_path, monkeypatch, lang="en")
    store = Store(tmp_path / "feedback.db")
    try:
        id_a, _ = store.remember("demo-proj", "fact", "Cache strategy alpha", "shared token betagamma strategy note one")
        id_b, _ = store.remember("demo-proj", "fact", "Cache strategy beta", "shared token betagamma strategy note two")
        id_old, _ = store.remember("demo-proj", "note", "Very old unused note", "x" * 200)
        old_ts = (datetime.now().astimezone() - timedelta(days=120)).isoformat(timespec="seconds")
        with store._lock:
            store._conn.execute("UPDATE memories SET created_at=?, updated_at=?, use_count=0 WHERE id=?", (old_ts, old_ts, id_old))
            store._conn.commit()

        for _ in range(3):
            store.record_feedback(id_a, "helpful")
            store.update_memory(id_b, feedback="stale")

        hits = store.recall("betagamma strategy", project="demo-proj", record_usage=False)
        assert [m.id for m in hits[:2]] == [id_a, id_b]
        assert hits[0].score > hits[1].score

        p_default = cleanup.plan(store)
        assert p_default["neverUsedOld"]["count"] >= 1
        assert any(it["id"] == id_old for it in p_default["neverUsedOld"]["items"])
        assert p_default["staleFeedback"]["count"] == 1
        assert p_default["staleFeedback"]["items"][0]["id"] == id_b
        assert all(c["id"] != id_b for c in p_default["candidates"])
        assert not _CJK_RE.search(cleanup.format_plan(p_default))

        p_inc = cleanup.plan(store, include_stale_feedback=True)
        fb_cand = [c for c in p_inc["candidates"] if c["id"] == id_b]
        assert len(fb_cand) == 1 and fb_cand[0]["reason"] == "stale-feedback"
    finally:
        store.close()


def test_bundle_export_redact_and_idempotent_import(tmp_path: Path, monkeypatch):
    _setup_workspace(tmp_path, monkeypatch, lang="en")
    src_store = Store(tmp_path / "src.db")
    dst_store = Store(tmp_path / "dst.db")
    try:
        home_str = str(Path.home())
        secret_sk = "sk-" + "1234567890" + "abcdefghijklmnop"
        secret_gh = "ghp_" + "abcdefghijklmnopqrstuvwxyz" + "123456"
        secret_bearer = "Bearer " + "superSecretTokenValue999"

        src_store.remember(
            "demo-proj",
            "decision",
            "Keep secrets out",
            f"Never store {secret_sk} or {secret_gh} or {secret_bearer} from {home_str}\\file.txt",
        )
        src_store.remember("demo-proj", "pitfall", "Windows temp", "Use MEMORY temp_store")
        src_store.checkpoint_put(
            "demo-proj",
            {"goal": "Ship v1.5", "next": ["Verify bundles"]},
            render_handoff=True,
            reembed=False,
        )
        src_store.save_publish_snapshot("demo-proj", actor="tester", include_checkpoint_meta=True)

        bundle_redacted = tmp_path / "out" / "bundle.json"
        exp_res = bundle.export_project(src_store, "demo-proj", bundle_redacted, redact=True)
        assert exp_res["ok"] is True and exp_res["memories"] == 2 and exp_res["hasCheckpoint"] is True
        raw_text = bundle_redacted.read_text(encoding="utf-8")
        assert secret_sk not in raw_text
        assert secret_gh not in raw_text
        assert "superSecretTokenValue999" not in raw_text
        assert home_str not in raw_text
        assert "<USER_HOME>" in raw_text
        assert "[REDACTED" in raw_text

        bundle_raw = tmp_path / "out" / "bundle-raw.json"
        bundle.export_project(src_store, "demo-proj", bundle_raw, redact=False)
        assert secret_sk in bundle_raw.read_text(encoding="utf-8")

        dry = bundle.import_project(dst_store, bundle_redacted, dry_run=True)
        assert dry["dryRun"] is True and dry["wouldCreate"] == 2
        assert dst_store.stats()["total"] == 0

        imp1 = bundle.import_project(dst_store, bundle_redacted, write_handoff=True)
        assert imp1["created"] == 2
        assert imp1["skipped"] == 0
        assert imp1["checkpointImported"] is True
        assert imp1["handoffWritten"] is True
        assert imp1["snapshotsImported"] == 1

        imp2 = bundle.import_project(dst_store, bundle_redacted, write_handoff=True)
        assert imp2["created"] == 0
        assert imp2["skipped"] == 2
        assert imp2["checkpointImported"] is False
        assert imp2["snapshotsImported"] == 0
    finally:
        src_store.close()
        dst_store.close()
