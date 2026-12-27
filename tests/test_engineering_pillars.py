"""Regression tests for bidirectional sync, backup/restore, denoising, ledger, hooks, and transport_http split."""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import backup_ops  # noqa: E402
import card as card_mod  # noqa: E402
import cleanup as cleanup_mod  # noqa: E402
import envcfg  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import store_search  # noqa: E402
import transport_http  # noqa: E402
import wm_hooks  # noqa: E402
from engine.contracts import MemoryRecord  # noqa: E402
from store import Store  # noqa: E402


def _setup_iso(tmp_path: Path, monkeypatch) -> tuple[Store, Path, Path]:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ho_dir = tmp_path / "handoffs"
    data_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    ho_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "memory.db"
    for k, v in {
        "WORKSPACE_MEMORY_DATA": str(data_dir),
        "DSH_RAG_DATA": str(data_dir),
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_PROJECTS_ROOT": str(ws_dir),
        "DSH_RAG_PROJECTS_ROOT": str(ws_dir),
        "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(ho_dir),
        "DSH_RAG_HANDOFFS_ROOT": str(ho_dir),
        "WORKSPACE_MEMORY_EMBED": "off",
        "DSH_RAG_EMBED": "off",
        "WORKSPACE_MEMORY_LANG": "en",
        "DSH_RAG_LANG": "en",
    }.items():
        monkeypatch.setenv(k, v)
    importlib.reload(envcfg)
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    s = Store(db_path)
    return s, ws_dir, db_path


def _days_ago(days: int) -> str:
    return (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")


def test_parse_card_checked_roundtrip_and_unknown_heading(monkeypatch):
    monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "en")
    monkeypatch.setenv("DSH_RAG_LANG", "en")
    importlib.reload(envcfg)
    meta = {
        "goal": "Keep bidirectional sync lossless.",
        "next": ["Add mirror test", "Verify restore"],
        "validation": ["pytest green"],
        "done": ["Implemented parser"],
        "doing": ["Checking edge cases"],
        "files": [{"path": "src/card.py", "why": "parser & renderer"}],
        "source_refs": [{"session_id": "sess-1", "seq": 7}],
        "open_questions": ["Should unknown headings fail?"],
    }
    rendered = card_mod.render_card("demo", meta)
    parsed, unknown = card_mod.parse_card_checked(rendered)
    assert unknown == []
    assert parsed["goal"] == meta["goal"]
    assert parsed["next"] == meta["next"]
    assert parsed["validation"] == meta["validation"]
    assert parsed["done"] == meta["done"]
    assert parsed["doing"] == meta["doing"]
    assert parsed["files"] == meta["files"]
    assert parsed["source_refs"] == meta["source_refs"]
    assert parsed["open_questions"] == meta["open_questions"]

    with_custom = rendered + "\n\n### Custom Notes\n- keep me\n"
    _, unknown2 = card_mod.parse_card_checked(with_custom)
    assert unknown2 == ["### Custom Notes"]


def test_sync_from_file_and_manual_snapshot(tmp_path: Path, monkeypatch):
    store, ws_dir, _ = _setup_iso(tmp_path, monkeypatch)
    try:
        proj_dir = ws_dir / "alpha"
        proj_dir.mkdir()
        (proj_dir / "app.py").write_text("v = 1\n", encoding="utf-8")
        pub: dict[str, str] = {}
        store.checkpoint_put(
            "alpha",
            {"baseline": "Python 3.12", "goal": "Goal V1", "next": ["step 1"], "files": [{"path": "app.py", "why": "main"}]},
            publication=pub,
        )
        assert pub["status"] == "synced"
        ho = proj_dir / "HANDOFF.md"
        edited = ho.read_text(encoding="utf-8").replace("Goal V1", "Goal V2-edited")
        ho.write_text(edited, encoding="utf-8")
        assert store.publish_state("alpha")["state"] == "disk_drifted"

        # Unknown heading blocks lossless sync unless force=True.
        ho.write_text(edited + "\n\n### Extra Unmapped\n- note\n", encoding="utf-8")
        try:
            store.sync_from_file("alpha")
            raise AssertionError("expected ValueError on unrecognized heading")
        except ValueError as exc:
            assert "Extra Unmapped" in str(exc)

        # Clean edit syncs back into SQLite without touching disk bytes.
        ho.write_text(edited, encoding="utf-8")
        res = store.sync_from_file("alpha")
        assert res["ok"] is True and res["mode"] == "managed_synced"
        assert res["snapshotSaved"] is True
        assert ho.read_text(encoding="utf-8") == edited
        assert store.publish_state("alpha")["state"] == "synced"
        assert store.get_checkpoint("alpha").meta["goal"] == "Goal V2-edited"

        # Manual board: snapshot clears stale unpublished checkpoint and makes freshness green.
        beta_dir = ws_dir / "beta"
        beta_dir.mkdir()
        (beta_dir / "main.py").write_text("x = 1\n", encoding="utf-8")
        (beta_dir / "HANDOFF.md").write_text("# Manual Beta\n\n## Current State\nPaused.\n", encoding="utf-8")
        store.checkpoint_put("beta", {"goal": "Old DB goal"}, publication={})
        assert store.publish_state("beta")["state"] == "manual_unpublished"
        snap_res = store.snapshot_handoff("beta", clear_unpublished=True)
        assert snap_res["ok"] is True and snap_res["clearedUnpublished"] == 1
        assert store.publish_state("beta")["state"] == "manual_file_only"
        pv = store.handoff_preview("beta")
        assert pv["freshness"]["state"] == "fresh"
    finally:
        store.close()


def test_readonly_preview_cross_project_inside_another_repo(tmp_path: Path, monkeypatch):
    store, ws_dir, db_path = _setup_iso(tmp_path, monkeypatch)
    try:
        p1 = ws_dir / "proj1"
        p2 = ws_dir / "proj2"
        p1.mkdir()
        p2.mkdir()
        (p2 / "HANDOFF.md").write_text("# Proj2\n\n## Current State\nReady.\n", encoding="utf-8")
        store.sync_projects()
    finally:
        store.close()
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["DSH_RAG_DB"] = str(db_path)
    env["WORKSPACE_MEMORY_DB"] = str(db_path)
    proc = subprocess.run(
        [sys.executable, "-B", str(SRC / "cli.py"), "preview", "--project", "proj2", "--plain"],
        cwd=str(p1),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "Workspace Memory · proj2" in proc.stdout


def test_backup_mirror_verify_tamper_and_restore(tmp_path: Path, monkeypatch):
    store, _ws_dir, _db_path = _setup_iso(tmp_path, monkeypatch)
    try:
        store.remember("proj", "decision", "Original", "Value V1")
        primary = tmp_path / "primary-snaps"
        mirror = tmp_path / "mirror-snaps"
        bak = backup_ops.backup_workspace_data(store, dest_dir=primary, keep=3, mirror_dir=mirror)
        assert bak["ok"] is True
        assert Path(bak["path"]).is_dir()
        assert Path(bak["mirrorPath"]).is_dir()
        assert backup_ops.verify_backup_snapshot(bak["mirrorPath"])["ok"] is True

        # Tamper detection on primary snapshot copy.
        tamper = tmp_path / "tampered"
        import shutil
        shutil.copytree(bak["path"], tamper)
        (tamper / "project-registry.json").write_text('{"corrupt":true}', encoding="utf-8") if (tamper / "project-registry.json").exists() else (tamper / "memory.db").write_bytes(b"corrupt")
        vbad = backup_ops.verify_backup_snapshot(tamper)
        assert vbad["ok"] is False and vbad["errors"]

        # Mutate live DB, then verify-only must leave mutation; apply must restore and save pre-restore backup.
        store.remember("proj", "decision", "AfterBackup", "Value V2")
        assert len(store.recent("proj", 10)) == 2
        dry = backup_ops.restore_workspace_backup(store, bak["mirrorPath"], verify_only=True)
        assert dry["ok"] is True and dry["applied"] is False
        assert len(store.recent("proj", 10)) == 2

        restored = backup_ops.restore_workspace_backup(store, bak["mirrorPath"])
        assert restored["ok"] is True and restored["applied"] is True
        assert Path(restored["preRestoreBackup"]).is_dir()
        titles = [m.title for m in store.recent("proj", 10)]
        assert titles == ["Original"]
    finally:
        store.close()


def test_path_score_no_reverse_prefix_and_rerank_denoising(tmp_path: Path, monkeypatch):
    # No reverse prefix: rule bound to deep leaf must NOT match querying its parent dir.
    assert store_search.path_score(["src"], "src/deep/file.py") > 0
    assert store_search.path_score(["src/deep/file.py"], "src") == 0.0

    store, _ws_dir, _ = _setup_iso(tmp_path, monkeypatch)
    try:
        mid_fresh, _ = store.remember("demo", "decision", "Fresh rule alpha", "alpha retry policy")
        mid_exp, _ = store.remember(
            "demo", "decision", "Expired rule alpha", "alpha retry policy",
            meta={"expires_at": "2025-01-01"},
        )
        mid_log, _ = store.remember(
            "demo", "changelog", "Changelog alpha", "alpha retry policy",
            ts=_days_ago(120),
        )
        items = [store.get_memory(mid_fresh), store.get_memory(mid_exp), store.get_memory(mid_log)]
        for m in items:
            m.score = 1.0
        ranked = store._rerank(items, limit=3, diversify=False)
        assert ranked[0].id == mid_fresh
        assert ranked[1].id == mid_exp and ranked[1].score < ranked[0].score
        assert ranked[2].id == mid_log and ranked[2].score < ranked[1].score
    finally:
        store.close()


def test_cleanup_changelog_expired_and_test_noise():
    class FakeRepo:
        def __init__(self, rows):
            self.rows = list(rows)

        def scan(self, *, kinds=None, status="active", namespace=None):
            return [
                r for r in self.rows
                if (status is None or r.status == status)
                and (namespace is None or r.namespace == namespace)
                and (not kinds or r.kind in kinds)
            ]

    rows = [
        MemoryRecord(1, "p", "changelog", "old unused log", "x", "active", _days_ago(70), _days_ago(70), use_count=0),
        MemoryRecord(2, "p", "changelog", "recent log", "x", "active", _days_ago(20), _days_ago(20), use_count=0),
        MemoryRecord(3, "p", "decision", "old expired", "x", "active", _days_ago(100), _days_ago(100), use_count=1, meta={"expires_at": "2025-01-01"}),
        MemoryRecord(4, "p", "fact", "【自检】连通性", "x", "active", _days_ago(10), _days_ago(10), use_count=0),
    ]
    default_plan = cleanup_mod.plan(repo=FakeRepo(rows))
    assert [c["id"] for c in default_plan["candidates"]] == [1]
    assert default_plan["expiredReview"]["count"] == 1
    assert default_plan["testNoise"]["count"] == 1

    full_plan = cleanup_mod.plan(repo=FakeRepo(rows), include_expired=True, include_test_noise=True)
    reasons = {c["id"]: c["reason"] for c in full_plan["candidates"]}
    assert reasons == {1: "changelog-old", 3: "expired-review", 4: "test-noise"}


def test_ledger_reopen_sessionstart_sent_and_transport_split(tmp_path: Path, monkeypatch):
    store, ws_dir, _ = _setup_iso(tmp_path, monkeypatch)
    try:
        pdir = ws_dir / "fw"
        pdir.mkdir()
        store.sync_projects()
        old_id, _ = store.remember("fw", "decision", "Use sync I/O", "Initial choice")
        new_id, _ = store.remember(
            "fw", "decision", "Use async I/O", "Switched for concurrency",
            supersedes_id=old_id, meta={"revisit_when": "if latency regresses"},
        )
        store.remember("fw", "pitfall", "Old limit", "Check later", meta={"expires_at": "2025-01-01"})
        store.checkpoint_put("fw", {"goal": "Paused project", "open_questions": ["Need WebGPU?"]}, publication={})

        led = ledger_mod.decision_ledger(store, "fw")
        top = next(it for it in led["items"] if it["id"] == new_id)
        assert [r["id"] for r in top["replaces"]] == [old_id]
        assert top["revisitWhen"] == "if latency regresses"
        assert led["expiredCount"] == 1

        brief = ledger_mod.reopen_brief(store, "fw")
        assert brief["ok"] is True
        assert "Need WebGPU?" in brief["text"]
        assert "if latency regresses" in brief["text"]

        # SessionStart context_sent=1 is persisted and formatted cleanly.
        hooks_db = tmp_path / "hooks.sqlite3"
        monkeypatch.setattr(wm_hooks, "_state", lambda db_path=None: hooks_db)
        wm_hooks._record("fw", "claude", "SessionStart", "s1", [], context_sent=1)
        rows = wm_hooks.activity("fw")
        assert rows and rows[0]["sent"] == 1
        assert "1 context returned" in wm_hooks.summary(rows[0])

        # transport_http subpackage preserves expected exports.
        for sym in (
            "evaluate_request", "header_hostname", "bind_is_loopback", "parse_http_addr",
            "configured_token", "LocalThreadingHTTPServer", "build_asgi_app", "serve_uvicorn",
            "serve_http", "_read_chunked", "_wants_sse_only", "_is_quiet_probe",
        ):
            assert hasattr(transport_http, sym), f"missing transport_http.{sym}"
        assert Path(transport_http.__file__).name == "__init__.py"
    finally:
        store.close()
