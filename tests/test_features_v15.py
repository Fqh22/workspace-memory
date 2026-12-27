"""Feature tests for v1.5 additions: expiry reminders and feedback loop."""
from __future__ import annotations

import importlib
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import cleanup  # noqa: E402
import doctor  # noqa: E402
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
    monkeypatch.setenv("WORKSPACE_MEMORY_SAVE_LAST_PACK", "0")
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    return ws, proj_dir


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
