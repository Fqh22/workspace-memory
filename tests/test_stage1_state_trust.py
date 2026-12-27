"""Stage 1 state-trust regression tests: identity, drift guard, manual honesty, bundles, and backups."""
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CLI = SRC / "cli.py"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import bundle as bundle_mod  # noqa: E402
import embed as embed_mod  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
from store import Store  # noqa: E402


def _setup_env(tmp_path: Path, monkeypatch, *, lang: str = "en") -> tuple[dict[str, str], Path, Path, Path]:
    home = tmp_path / "home"
    data = tmp_path / "data"
    ws = tmp_path / "ws"
    ho = tmp_path / "handoffs"
    for d in (home, data, ws, ho):
        d.mkdir(parents=True, exist_ok=True)
    db_path = data / "test.db"
    env_map = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "WORKSPACE_MEMORY_DATA": str(data),
        "DSH_RAG_DATA": str(data),
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_PROJECTS_ROOT": str(ws),
        "DSH_RAG_PROJECTS_ROOT": str(ws),
        "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(ho),
        "DSH_RAG_HANDOFFS_ROOT": str(ho),
        "WORKSPACE_MEMORY_LANG": lang,
        "DSH_RAG_LANG": lang,
        "WORKSPACE_MEMORY_EMBED": "off",
        "DSH_RAG_EMBED": "off",
        "WORKSPACE_MEMORY_STARTUP_ARCHIVE": "0",
        "DSH_RAG_STARTUP_ARCHIVE": "0",
        "WORKSPACE_MEMORY_DOCTOR_DSH": "0",
        "DSH_RAG_DOCTOR_DSH": "0",
        "WORKSPACE_MEMORY_SAVE_LAST_PACK": "0",
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    for k, v in env_map.items():
        monkeypatch.setenv(k, v)
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    importlib.reload(embed_mod)
    projects_mod._CACHE["at"] = 0.0
    projects_mod._CACHE["dirs"] = []
    full_env = os.environ.copy()
    full_env.update(env_map)
    return full_env, db_path, ws, ho


def _make_handlers(store: Store) -> dict[str, Any]:
    return mcp_tools.make_handlers(
        get_store=lambda: store,
        get_runtime=lambda: {
            "pid": 1,
            "code_rev": "test",
            "src_digest": "stage1",
            "started_at": "now",
            "db_path": str(store.db_path),
            "transport": "http",
        },
        log_fn=lambda _: None,
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("# repo\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "init")


def test_unified_identity_nested_git_and_worktree_mismatch(tmp_path: Path, monkeypatch):
    env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    proj_a = ws / "proj-a"
    proj_b = ws / "proj-b"
    nested = proj_a / "nested"
    ext_wt = tmp_path / "external-wt"
    _init_repo(proj_a)
    _init_repo(proj_b)
    _init_repo(nested)
    _init_repo(ext_wt)

    store = Store(db_path)
    try:
        handlers = _make_handlers(store)

        # Unregistered nested git repo is rejected consistently across MCP tools
        res_pack = handlers["handoff_pack"]({"worktree": str(nested)})
        assert res_pack["isError"] is True
        assert "nested" in res_pack["content"][0]["text"].lower()

        res_put = handlers["checkpoint_put"]({"worktree": str(nested), "goal": "should block"})
        assert res_put["isError"] is True

        # Passing project=proj-a with worktree inside proj-b must be rejected (no cross-project snapshot pollution)
        res_mismatch = handlers["checkpoint_put"]({
            "project": "proj-a",
            "worktree": str(proj_b),
            "goal": "must not pollute",
        })
        assert res_mismatch["isError"] is True
        assert "proj-b" in res_mismatch["content"][0]["text"]
        assert store.get_checkpoint("proj-a") is None

        # CLI status also rejects mismatched project vs worktree
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI), "status", "--project", "proj-a", "--worktree", str(proj_b)],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert proc.returncode == 1
        assert json.loads(proc.stdout)["ok"] is False

        # Legitimate external git worktree outside PROJECTS_ROOT is allowed
        res_ext = handlers["checkpoint_put"]({
            "project": "proj-a",
            "worktree": str(ext_wt),
            "goal": "external worktree ok",
        })
        assert res_ext["isError"] is False
        assert res_ext["structuredContent"]["publication"]["status"] == "synced"

        # Registering nested repo resolves cleanly without ambiguity
        projects_mod.register_project("nested-proj", "proj-a/nested")
        res_nested_ok = handlers["checkpoint_put"]({"worktree": str(nested), "goal": "nested ok"})
        assert res_nested_ok["isError"] is False
        assert store.get_checkpoint("nested-proj") is not None
    finally:
        store.close()


def test_nodir_revision_guard_and_register_migration(tmp_path: Path, monkeypatch):
    _env, db_path, ws, ho = _setup_env(tmp_path, monkeypatch, lang="en")
    store = Store(db_path)
    try:
        store.checkpoint_put("ghost-proj", {"goal": "v1"}, render_handoff=True, reembed=False)
        fallback = ho / "ghost-proj.md"
        assert fallback.is_file()

        published, rev = store.published_handoff("ghost-proj")
        assert published is not None and rev and rev != projects_mod.MISSING_REVISION

        # Wrong expected_revision must raise HandoffConflict even for directory-less projects
        with pytest.raises(projects_mod.HandoffConflict):
            with store.handoff_update("ghost-proj", "bad-rev-000"):
                pass

        # Save snapshot against fallback revision
        store.save_snapshot("ghost-proj", rev, {"kind": "meta", "actor": "tester"})

        # Register real directory later: fallback bytes are copied verbatim preserving SHA-256 revision
        new_dir = ws / "_drafts" / "ghost-proj"
        new_dir.mkdir(parents=True, exist_ok=True)
        projects_mod.register_project("ghost-proj", "_drafts/ghost-proj")
        dest_ho = new_dir / "HANDOFF.md"
        assert dest_ho.is_file()
        assert dest_ho.read_bytes() == fallback.read_bytes()
        _, migrated_rev = store.published_handoff("ghost-proj")
        assert migrated_rev == rev
        assert store.get_snapshot("ghost-proj", migrated_rev) is not None

        # Existing HANDOFF.md in target directory must NOT be overwritten on register
        other_dir = ws / "_drafts" / "keep-me"
        other_dir.mkdir(parents=True, exist_ok=True)
        (other_dir / "HANDOFF.md").write_text("# existing manual\n", encoding="utf-8")
        (ho / "keep-me.md").write_text("# fallback old\n", encoding="utf-8")
        projects_mod.register_project("keep-me", "_drafts/keep-me")
        assert (other_dir / "HANDOFF.md").read_text(encoding="utf-8") == "# existing manual\n"
    finally:
        store.close()


def test_managed_drift_guard_automerge_legacy_and_realign(tmp_path: Path, monkeypatch):
    _env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    proj = ws / "drift-proj"
    _init_repo(proj)
    store = Store(db_path)
    try:
        handlers = _make_handlers(store)
        res1 = handlers["checkpoint_put"]({
            "project": "drift-proj",
            "goal": "Plan A",
            "next": ["Step 1"],
            "worktree": str(proj),
        })
        assert res1["isError"] is False
        _, rev_a = store.published_handoff("drift-proj")
        cp1 = store.get_checkpoint("drift-proj")
        assert cp1.meta["published_revision"] == rev_a

        # Directly hand-edit managed HANDOFF.md (Plan A -> Plan B)
        ho_path = proj / "HANDOFF.md"
        edited = ho_path.read_text(encoding="utf-8").replace("Plan A", "Plan B")
        ho_path.write_text(edited, encoding="utf-8")
        _, rev_b = store.published_handoff("drift-proj")
        assert rev_b != rev_a

        # Partial write using LATEST rev_b must be blocked (never revert Plan B to Plan A)
        with pytest.raises(projects_mod.HandoffConflict) as exc_info:
            handlers["checkpoint_put"]({
                "project": "drift-proj",
                "expected_revision": rev_b,
                "done": ["Added note"],
            })
        assert exc_info.value.code == "disk_drifted"
        assert "Plan B" in ho_path.read_text(encoding="utf-8")

        # Stale expected_revision entering try_auto_merge_checkpoint must ALSO be blocked
        with pytest.raises(projects_mod.HandoffConflict) as exc_merge:
            store.try_auto_merge_checkpoint("drift-proj", rev_a, {"done": ["Added via merge"]})
        assert exc_merge.value.code == "disk_drifted"
        assert "Plan B" in ho_path.read_text(encoding="utf-8")

        # Legacy checkpoint (no published_revision key in DB) must STILL block drifted disk edit
        meta_legacy = dict(cp1.meta)
        meta_legacy.pop("published_revision", None)
        with store._lock:
            store._conn.execute(
                "UPDATE memories SET meta_json=? WHERE id=?",
                (json.dumps(meta_legacy, ensure_ascii=False, sort_keys=True), cp1.id),
            )
            store._conn.commit()
        with pytest.raises(projects_mod.HandoffConflict) as exc_legacy:
            store.checkpoint_put("drift-proj", {"done": ["legacy"]}, expected_revision=rev_b)
        assert exc_legacy.value.code == "disk_drifted"
        assert "Plan B" in ho_path.read_text(encoding="utf-8")

        # Explicit realign=True resets stale DB fields and restores normal incremental updates
        res_realign = handlers["checkpoint_put"]({
            "project": "drift-proj",
            "expected_revision": rev_b,
            "goal": "Plan B",
            "realign": True,
        })
        assert res_realign["isError"] is False
        assert res_realign["structuredContent"]["publication"]["status"] == "synced"
        cp_realigned = store.get_checkpoint("drift-proj")
        assert cp_realigned.meta["goal"] == "Plan B"
        assert "next" not in cp_realigned.meta  # Stale DB field was NOT resurrected
        _, rev_c = store.published_handoff("drift-proj")
        assert cp_realigned.meta["published_revision"] == rev_c

        # Normal incremental update works again after realignment
        res_inc = handlers["checkpoint_put"]({
            "project": "drift-proj",
            "expected_revision": rev_c,
            "done": ["After realign"],
        })
        assert res_inc["isError"] is False
        assert "Plan B" in ho_path.read_text(encoding="utf-8")
        assert "After realign" in ho_path.read_text(encoding="utf-8")
    finally:
        store.close()


def test_file_first_crash_safety_and_manual_honesty(tmp_path: Path, monkeypatch):
    _env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    proj = ws / "crash-proj"
    _init_repo(proj)
    manual = ws / "manual-honest"
    _init_repo(manual)
    (manual / "HANDOFF.md").write_text("# Manual Board\nKeep this untouched.\n", encoding="utf-8")

    store = Store(db_path)
    try:
        handlers = _make_handlers(store)

        # 1. File-first crash safety with rollback: DB failure after file write restores v1 & avoids disk_drifted lock
        store.checkpoint_put("crash-proj", {"goal": "v1"}, render_handoff=True, reembed=False)
        _, rev1 = store.published_handoff("crash-proj")
        with patch.object(store, "_touch_project", side_effect=sqlite3.OperationalError("simulated crash")):
            with pytest.raises(sqlite3.OperationalError):
                store.checkpoint_put("crash-proj", {"goal": "v2"}, expected_revision=rev1)
        ho_text, rev2 = store.published_handoff("crash-proj")
        assert "v1" in ho_text and rev2 == rev1
        assert store.get_checkpoint("crash-proj").meta["goal"] == "v1"
        assert store.publish_state("crash-proj")["state"] == "synced"
        # Next valid write with rev1 still succeeds cleanly without getting permanently wedged
        pub_ok: dict[str, str] = {}
        store.checkpoint_put("crash-proj", {"done": ["recovered"]}, expected_revision=rev1, publication=pub_ok)
        assert pub_ok["status"] == "synced"

        # 2. Manual HANDOFF.md honesty: no fake snapshot, draft preserved, published_revision cleared
        did = store.checkpoint_draft("manual-honest", {"goal": "draft goal"})
        res = handlers["checkpoint_put"]({
            "project": "manual-honest",
            "goal": "unpublished db goal",
            "worktree": str(manual),
        })
        assert res["structuredContent"]["publication"]["status"] == "manual"
        assert (manual / "HANDOFF.md").read_text(encoding="utf-8").startswith("# Manual Board")
        _, m_rev = store.published_handoff("manual-honest")
        assert store.get_snapshot("manual-honest", m_rev) is None
        assert store.get_draft("manual-honest").id == did
        assert "published_revision" not in store.get_checkpoint("manual-honest").meta

        # 3. Direct handoff_put supersedes stale active checkpoint
        store.checkpoint_put("crash-proj", {"goal": "v2"}, expected_revision=rev2, realign=True)
        _, rev3 = store.published_handoff("crash-proj")
        assert store.get_checkpoint("crash-proj") is not None
        store.put_handoff("crash-proj", "Free-form replacement", expected_revision=rev3)
        assert store.get_checkpoint("crash-proj") is None
    finally:
        store.close()


def test_bundle_faithful_restore_conflict_and_snapshot_alignment(tmp_path: Path, monkeypatch):
    _env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    src_dir = ws / "src-proj"
    _init_repo(src_dir)
    dst_dir = ws / "dst-proj"
    _init_repo(dst_dir)

    src = Store(tmp_path / "src.db")
    dst = Store(tmp_path / "dst.db")
    try:
        # Case A: Manual board diverged from DB checkpoint -> exact manual content restored, stays manual
        src.checkpoint_put("src-proj", {"goal": "ONLY_DB"}, render_handoff=False, reembed=False)
        manual_text = "# Manual Truth\nONLY_FILE\n"
        (src_dir / "HANDOFF.md").write_text(manual_text, encoding="utf-8")
        b_manual = tmp_path / "manual.json"
        bundle_mod.export_project(src, "src-proj", b_manual, redact=False)

        imp_m = bundle_mod.import_project(dst, b_manual, target_project="dst-proj", write_handoff=True)
        assert imp_m["handoffWritten"] is True
        restored_m = (dst_dir / "HANDOFF.md").read_text(encoding="utf-8")
        assert restored_m == manual_text
        assert not restored_m.startswith("<!--")
        assert "published_revision" not in dst.get_checkpoint("dst-proj").meta

        # Case B1: Existing different manual HANDOFF.md is preserved untouched without force/expected_revision
        (dst_dir / "HANDOFF.md").write_text("# Newer Target\nDO NOT OVERWRITE\n", encoding="utf-8")
        _, newer_rev = dst.published_handoff("dst-proj")
        imp_keep = bundle_mod.import_project(dst, b_manual, target_project="dst-proj", write_handoff=True)
        assert imp_keep["handoffWritten"] is False
        assert imp_keep.get("handoffStatus") == "manual"
        assert "DO NOT OVERWRITE" in (dst_dir / "HANDOFF.md").read_text(encoding="utf-8")

        # Matching expected_revision explicitly overwrites manual target
        imp_ok = bundle_mod.import_project(
            dst, b_manual, target_project="dst-proj", write_handoff=True, expected_revision=newer_rev,
        )
        assert imp_ok["handoffWritten"] is True
        assert (dst_dir / "HANDOFF.md").read_text(encoding="utf-8") == manual_text

        # Case B2: Existing different managed HANDOFF.md raises HandoffConflict unless force or matching rev
        dst_m_conf = ws / "dst-managed-conflict"
        _init_repo(dst_m_conf)
        pub_c: dict[str, str] = {}
        dst.checkpoint_put(
            "dst-managed-conflict", {"goal": "Newer managed goal"},
            render_handoff=True, reembed=False, publication=pub_c,
        )
        assert pub_c["status"] == "synced"
        _, managed_rev = dst.published_handoff("dst-managed-conflict")
        with pytest.raises(projects_mod.HandoffConflict):
            bundle_mod.import_project(dst, b_manual, target_project="dst-managed-conflict", write_handoff=True)
        assert "Newer managed goal" in (dst_m_conf / "HANDOFF.md").read_text(encoding="utf-8")

        imp_force = bundle_mod.import_project(
            dst, b_manual, target_project="dst-managed-conflict", write_handoff=True, force=True,
        )
        assert imp_force["handoffWritten"] is True
        assert (dst_m_conf / "HANDOFF.md").read_text(encoding="utf-8") == manual_text

        # Matching expected_revision also succeeds on managed target (starting from a fresh managed file)
        dst_m_rev = ws / "dst-managed-rev"
        _init_repo(dst_m_rev)
        pub_r: dict[str, str] = {}
        dst.checkpoint_put(
            "dst-managed-rev", {"goal": "Another managed goal"},
            render_handoff=True, reembed=False, publication=pub_r,
        )
        assert pub_r["status"] == "synced"
        _, managed_rev2 = dst.published_handoff("dst-managed-rev")
        assert managed_rev2 != managed_rev
        imp_rev = bundle_mod.import_project(
            dst, b_manual, target_project="dst-managed-rev", write_handoff=True, expected_revision=managed_rev2,
        )
        assert imp_rev["handoffWritten"] is True
        assert (dst_m_rev / "HANDOFF.md").read_text(encoding="utf-8") == manual_text

        # Case C: Managed board hand-edited -> verbatim restore without double markers + drift guard intact
        clean_dir = ws / "clean-managed"
        _init_repo(clean_dir)
        dst_managed = ws / "dst-managed"
        _init_repo(dst_managed)
        src.checkpoint_put("clean-managed", {"goal": "Plan A"}, render_handoff=True, reembed=False)
        edited_managed = (clean_dir / "HANDOFF.md").read_text(encoding="utf-8").replace("Plan A", "Plan B")
        (clean_dir / "HANDOFF.md").write_text(edited_managed, encoding="utf-8")
        b_edited = tmp_path / "edited.json"
        bundle_mod.export_project(src, "clean-managed", b_edited, redact=False)
        bundle_mod.import_project(dst, b_edited, target_project="dst-managed", write_handoff=True)
        got_edited = (dst_managed / "HANDOFF.md").read_text(encoding="utf-8")
        assert got_edited == edited_managed
        assert got_edited.count(projects_mod.HANDOFF_MARKER) == 1
        assert "published_revision" not in dst.get_checkpoint("dst-managed").meta

        # Case D: Unredacted managed round-trip preserves SHA-256 revision matching imported snapshot
        round_src = ws / "round-src"
        _init_repo(round_src)
        round_dst = ws / "round-dst"
        _init_repo(round_dst)
        src.checkpoint_put("round-src", {"goal": "Aligned"}, render_handoff=True, reembed=False)
        src.save_publish_snapshot("round-src", actor="tester", include_checkpoint_meta=True)
        _, orig_rev = src.published_handoff("round-src")
        b_round = tmp_path / "round.json"
        bundle_mod.export_project(src, "round-src", b_round, redact=False)
        imp_r = bundle_mod.import_project(dst, b_round, target_project="round-dst", write_handoff=True)
        assert imp_r["handoffWritten"] is True and imp_r["snapshotsImported"] == 1
        _, dst_rev = dst.published_handoff("round-dst")
        assert dst_rev == orig_rev
        assert dst.get_snapshot("round-dst", dst_rev) is not None
        assert dst.get_checkpoint("round-dst").meta["published_revision"] == dst_rev
    finally:
        src.close()
        dst.close()


def test_backup_workspace_data_and_cli_rotation(tmp_path: Path, monkeypatch):
    env, db_path, _ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    projects_mod.REGISTRY_FILE.write_text(json.dumps({"demo": "demo"}), encoding="utf-8")
    projects_mod.ALIAS_FILE.write_text(json.dumps({"d": "demo"}), encoding="utf-8")

    store = Store(db_path)
    try:
        store.remember("demo", "decision", "Keep backups", "Verify SQLite quick_check on snapshot")
    finally:
        store.close()

    out_dir = tmp_path / "backups"
    res1 = subprocess.run(
        [sys.executable, "-B", str(CLI), "backup", "--output-dir", str(out_dir), "--keep", "2"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
    )
    info1 = json.loads(res1.stdout)
    assert info1["ok"] is True and info1["quickCheck"] == "ok"
    snap1 = Path(info1["path"])
    assert (snap1 / "memory.db").is_file()
    assert (snap1 / "project-registry.json").is_file()
    assert (snap1 / "project-aliases.json").is_file()
    manifest = json.loads((snap1 / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["quick_check"] == "ok"
    assert len(manifest["files"]) == 3

    chk = sqlite3.connect(str(snap1 / "memory.db"))
    try:
        cnt = chk.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        assert cnt == 1
    finally:
        chk.close()

    # Create two more backups and verify --keep 2 prunes the oldest
    for _ in range(2):
        r = subprocess.run(
            [sys.executable, "-B", str(CLI), "backup", "--output-dir", str(out_dir), "--keep", "2"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
        )
        assert json.loads(r.stdout)["ok"] is True
    remaining = sorted(p.name for p in out_dir.iterdir() if p.is_dir() and p.name.startswith("wm-backup-"))
    assert len(remaining) == 2
