"""4-process concurrency stress test against shared SQLite DB and HANDOFF.md FileLock."""
from __future__ import annotations

import multiprocessing
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")


def _worker(
    db_path_str: str,
    handoffs_dir_str: str,
    projects_dir_str: str,
    data_dir_str: str,
    home_dir_str: str,
    worker_id: int,
    iters: int,
    err_queue: multiprocessing.Queue,
) -> None:
    try:
        os.environ["HOME"] = home_dir_str
        os.environ["USERPROFILE"] = home_dir_str
        os.environ["CODEX_HOME"] = str(Path(home_dir_str) / ".codex")
        os.environ["WORKSPACE_MEMORY_DATA"] = data_dir_str
        os.environ["DSH_RAG_DATA"] = data_dir_str
        os.environ["WORKSPACE_MEMORY_DB"] = db_path_str
        os.environ["DSH_RAG_DB"] = db_path_str
        os.environ["WORKSPACE_MEMORY_PROJECTS_ROOT"] = projects_dir_str
        os.environ["DSH_RAG_PROJECTS_ROOT"] = projects_dir_str
        os.environ["WORKSPACE_MEMORY_HANDOFFS_ROOT"] = handoffs_dir_str
        os.environ["DSH_RAG_HANDOFFS_ROOT"] = handoffs_dir_str
        os.environ["WORKSPACE_MEMORY_EMBED"] = "off"
        os.environ["DSH_RAG_EMBED"] = "off"
        os.environ["WORKSPACE_MEMORY_STARTUP_ARCHIVE"] = "0"
        os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
        if SRC not in sys.path:
            sys.path.insert(0, SRC)

        import cleanup as cleanup_mod
        import projects as P
        from store import Store

        s = Store(Path(db_path_str))
        try:
            for i in range(iters):
                mid, _ = s.remember("mp-p", "fact", f"w{worker_id}-{i}", f"concurrent body {worker_id}-{i}")
                s.recall("concurrent", project="mp-p", limit=5)
                if i % 3 == 0:
                    s.update_memory(mid, content=f"concurrent body {worker_id}-{i} rev2", reembed=False, expires_at="2026-12-30")
                    s.record_feedback(mid, "helpful" if (worker_id + i) % 2 == 0 else "stale")
                    s.handoff_pack("mp-p")
                if i == iters - 1 and worker_id == 0:
                    pl = cleanup_mod.plan(s, include_stale_feedback=True)
                    if pl["candidates"]:
                        cleanup_mod.apply(s, pl)
                try:
                    _, rev = s.published_handoff("mp-p")
                    s.checkpoint_put(
                        "mp-p",
                        {"goal": f"worker {worker_id} iter {i}"},
                        expected_revision=rev,
                        render_handoff=True,
                        reembed=False,
                    )
                except P.HandoffConflict:
                    pass
        finally:
            s.close()
    except BaseException as exc:  # noqa: BLE001
        err_queue.put((worker_id, f"{type(exc).__name__}: {exc}"))


def test_four_process_concurrency_stress(monkeypatch) -> None:
    mp_parent = ROOT / "build" / "mp-tmp"
    mp_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=mp_parent, prefix="wm-mp-") as td:
        base = Path(td)
        data_dir = base / "data"
        proj_dir = base / "projects"
        mp_proj = proj_dir / "mp-p"
        ho_dir = base / "handoffs"
        home_dir = base / "home"
        for d in (data_dir, mp_proj, ho_dir, home_dir):
            d.mkdir(parents=True, exist_ok=True)
        db_path = data_dir / "mp.db"

        # Pre-initialize schema so workers hit WAL contention instead of cold DDL race
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        for k, v in {
            "HOME": str(home_dir),
            "USERPROFILE": str(home_dir),
            "WORKSPACE_MEMORY_DATA": str(data_dir),
            "DSH_RAG_DATA": str(data_dir),
            "WORKSPACE_MEMORY_DB": str(db_path),
            "DSH_RAG_DB": str(db_path),
            "WORKSPACE_MEMORY_PROJECTS_ROOT": str(proj_dir),
            "DSH_RAG_PROJECTS_ROOT": str(proj_dir),
            "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(ho_dir),
            "DSH_RAG_HANDOFFS_ROOT": str(ho_dir),
            "WORKSPACE_MEMORY_EMBED": "off",
            "DSH_RAG_EMBED": "off",
        }.items():
            monkeypatch.setenv(k, v)
        import importlib

        import doctor as doctor_mod
        import handoff_io as handoff_io_mod
        import paths as paths_mod
        import projects as projects_mod
        import store as store_mod

        importlib.reload(paths_mod)
        importlib.reload(handoff_io_mod)
        importlib.reload(projects_mod)
        importlib.reload(store_mod)
        Store = store_mod.Store

        init_store = Store(db_path)
        try:
            init_store.sync_projects()
            init_store.checkpoint_put("mp-p", {"goal": "initial"}, render_handoff=True, reembed=False)
        finally:
            init_store.close()

        ctx = multiprocessing.get_context("spawn")
        err_q: multiprocessing.Queue = ctx.Queue()
        procs = [
            ctx.Process(
                target=_worker,
                args=(
                    str(db_path), str(ho_dir), str(proj_dir), str(data_dir), str(home_dir),
                    wid, 12, err_q,
                ),
            )
            for wid in range(4)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=60)
            assert not p.is_alive(), f"worker {p.pid} timed out"
            assert p.exitcode == 0, f"worker {p.pid} exited {p.exitcode}"

        errors = []
        while not err_q.empty():
            errors.append(err_q.get_nowait())
        assert not errors, f"worker errors: {errors}"

        check_store = Store(db_path)
        try:
            qc = [tuple(r) for r in check_store._conn.execute("PRAGMA quick_check").fetchall()]
            assert qc == [("ok",)], qc
            rep = doctor_mod.run(check_store, session_probe=0)
            assert rep["errors"] == 0, rep
        finally:
            check_store.close()

        ho_file = mp_proj / "HANDOFF.md"
        assert ho_file.is_file()
        content = ho_file.read_text(encoding="utf-8")
        assert content.strip(), "HANDOFF.md should be non-empty"

        # Verify SQLite file is valid even on a fresh read-only handle
        ro = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
        try:
            cnt = ro.execute("SELECT COUNT(*) FROM memories WHERE project='mp-p' AND kind='fact'").fetchone()[0]
            assert cnt == 48, f"expected 48 facts (4x12), got {cnt}"
        finally:
            ro.close()
