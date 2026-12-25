"""Read-only production DB snapshot rehearsal (never modifies source DB or workspace HANDOFF.md).

Usage:
    python -B scripts/rehearse_prod_db.py [path/to/memory.db]
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    src = Path(argv[1]).resolve() if len(argv) > 1 else (ROOT / "data" / "memory.db").resolve()
    if not src.is_file():
        print(f"source db not found: {src}", file=sys.stderr)
        return 1

    rehearse_parent = ROOT / "build" / "rehearse-tmp"
    rehearse_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=rehearse_parent, prefix="wm-rehearse-") as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        proj_dir = tmp / "projects"
        ho_dir = tmp / "handoffs"
        home_dir = tmp / "home"
        for d in (data_dir, proj_dir, ho_dir, home_dir):
            d.mkdir(parents=True, exist_ok=True)
        copy_db = data_dir / "memory.db"

        src_conn = sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(copy_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        # Isolate ALL paths and disable embeddings BEFORE importing runtime modules
        os.environ["HOME"] = str(home_dir)
        os.environ["USERPROFILE"] = str(home_dir)
        os.environ["CODEX_HOME"] = str(home_dir / ".codex")
        os.environ["WORKSPACE_MEMORY_DATA"] = str(data_dir)
        os.environ["DSH_RAG_DATA"] = str(data_dir)
        os.environ["WORKSPACE_MEMORY_DB"] = str(copy_db)
        os.environ["DSH_RAG_DB"] = str(copy_db)
        os.environ["WORKSPACE_MEMORY_PROJECTS_ROOT"] = str(proj_dir)
        os.environ["DSH_RAG_PROJECTS_ROOT"] = str(proj_dir)
        os.environ["WORKSPACE_MEMORY_HANDOFFS_ROOT"] = str(ho_dir)
        os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(ho_dir)
        os.environ["WORKSPACE_MEMORY_EMBED"] = "off"
        os.environ["DSH_RAG_EMBED"] = "off"
        os.environ["WORKSPACE_MEMORY_STARTUP_ARCHIVE"] = "0"
        os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
        os.environ["WORKSPACE_MEMORY_LANG"] = "zh"
        os.environ["DSH_RAG_LANG"] = "zh"

        sys.path.insert(0, str(ROOT / "src"))
        import bundle as bundle_mod
        import cleanup as cleanup_mod
        import doctor as doctor_mod
        from store import Store

        s = Store(copy_db)
        try:
            qc1 = [tuple(r) for r in s._conn.execute("PRAGMA quick_check").fetchall()]
            print(f"[rehearse] initial quick_check: {qc1}")
            assert qc1 == [("ok",)], qc1

            rep1 = doctor_mod.run(s, session_probe=0)
            print("[rehearse] initial doctor:")
            print(doctor_mod.format_report(rep1))
            assert rep1["errors"] == 0, f"initial doctor errors: {rep1['errors']}"

            r1 = s.recall("handoff", limit=5)
            r2 = s.recall("记忆", limit=5)
            print(f"[rehearse] recall('handoff')={len(r1)}, recall('记忆')={len(r2)}")

            top_row = s._conn.execute(
                "SELECT project, COUNT(*) c FROM memories WHERE status='active' GROUP BY project ORDER BY c DESC LIMIT 1"
            ).fetchone()
            top_proj = top_row["project"] if top_row else "workspace"
            mid, created, _ = s.checkpoint_put(
                top_proj,
                {"goal": f"Rehearsal checkpoint for {top_proj}"},
                render_handoff=True,
                reembed=False,
            )
            print(f"[rehearse] checkpoint_put({top_proj}) -> id={mid}, created={created}")

            # Exercise v1.5 expiry, feedback, and portable bundle round-trip on real data copy
            due_now = s.expiring_memories(within_days=7)
            print(f"[rehearse] expiring_memories(7d): {len(due_now)}")
            fb_target = s._conn.execute(
                "SELECT id FROM memories WHERE project=? AND status='active' "
                "AND kind IN ('decision','fact','pitfall','note') ORDER BY id DESC LIMIT 1",
                (top_proj,),
            ).fetchone()
            if fb_target:
                fb_res = s.record_feedback(int(fb_target["id"]), "stale")
                print(f"[rehearse] record_feedback({fb_target['id']}, 'stale') -> {fb_res['feedback']}")

            bundle_path = tmp / f"{top_proj}.bundle.json"
            exp = bundle_mod.export_project(s, top_proj, bundle_path, redact=True)
            print(f"[rehearse] bundle export: {exp['memories']} memories, snaps={exp['snapshots']}")
            fresh_db = data_dir / "bundle-check.db"
            fresh_store = Store(fresh_db)
            try:
                dry = bundle_mod.import_project(fresh_store, bundle_path, dry_run=True)
                imp1 = bundle_mod.import_project(fresh_store, bundle_path, write_handoff=False)
                imp2 = bundle_mod.import_project(fresh_store, bundle_path, write_handoff=False)
                print(f"[rehearse] bundle import dry={dry['wouldCreate']} imp1={imp1['created']} imp2={imp2['created']}")
                assert dry["wouldCreate"] == imp1["created"] and imp2["created"] == 0
            finally:
                fresh_store.close()

            pl = cleanup_mod.plan(s, include_stale_feedback=True)
            print(
                f"[rehearse] cleanup plan candidates: {pl['stats']['count']}, "
                f"neverUsedOld={pl['neverUsedOld']['count']} (items={len(pl['neverUsedOld']['items'])}), "
                f"staleFeedback={pl['staleFeedback']['count']}"
            )
            done = cleanup_mod.apply(s, pl)
            print(f"[rehearse] cleanup apply: {done}")

            qc2 = [tuple(r) for r in s._conn.execute("PRAGMA quick_check").fetchall()]
            print(f"[rehearse] post-op quick_check: {qc2}")
            assert qc2 == [("ok",)], qc2

            rep2 = doctor_mod.run(s, session_probe=0)
            print("[rehearse] post-op doctor:")
            print(doctor_mod.format_report(rep2))
            assert rep2["errors"] == 0, f"post-op doctor errors: {rep2['errors']}"
        finally:
            s.close()

    print("[rehearse] PASS (source DB untouched)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
