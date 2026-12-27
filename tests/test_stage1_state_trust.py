"""Stage 1 state-trust regression tests: identity, drift guard, manual honesty, and backups."""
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
        store.checkpoint_put("ghost-proj", {"goal": "v1"}, render_handoff=True)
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
        store.checkpoint_put("crash-proj", {"goal": "v1"}, render_handoff=True)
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


def test_manual_board_direction_is_not_inferred(tmp_path: Path, monkeypatch):
    import freshness

    _, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    (ws / "board").mkdir()
    store = Store(db)
    try:
        store.checkpoint_put("board", {"goal": "old"})
        assert store.publish_state("board")["state"] == "synced"
        board = ws / "board" / "HANDOFF.md"
        board.write_text("# Manual\n## Next\nnew task\n", encoding="utf-8")
        pub = store.snapshot_handoff("board")["publishState"]
        assert pub["state"] == "manual_diverged" and not pub["has_unpublished_checkpoint"]
        assert "last published revision" in freshness.format_publish_status(pub)
        assert "new task" in store.handoff_pack("board")["text"]
        store.checkpoint_put("board", {"goal": "db only"})
        pub = store.publish_state("board")
        assert pub["state"] == "manual_unpublished"
        assert "Recency unknown" in freshness.format_publish_status(pub)
        assert "newer" not in pub["detail"]
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "zh")
        assert "无法判断" in freshness.format_publish_status(pub)
        assert "new task" in board.read_text(encoding="utf-8")
        old = store.get_checkpoint("board")
        snapshot = store.snapshot_handoff("board", worktree=str(ws / "board"), clear_unpublished=True)
        assert snapshot["snapshotSaved"] and snapshot["clearedUnpublished"] == 1
        assert snapshot["publishState"]["state"] == "manual_file_only"
        assert store.get_memory(old.id).status == "superseded"
        assert store.get_memory(old.id).content == old.content
        assert store.get_snapshot("board", snapshot["revision"])
        assert "new task" in board.read_text(encoding="utf-8")
    finally:
        store.close()


def test_verified_pack_across_entrypoints(tmp_path: Path, monkeypatch):
    import wm_hooks

    env, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    for key in ("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "DSH_RAG_PROJECT_AUTHORITY", "RAG_PROJECT_AUTHORITY"):
        monkeypatch.delenv(key, raising=False)
        env.pop(key, None)
    repo = ws / "repo"
    _init_repo(repo)
    nested = repo / "nested"
    _init_repo(nested)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "--detach", str(linked))
    store = Store(db)
    try:
        store.remember("repo", "decision", "KEEP_ME", "always check")
        store.remember("repo", "pitfall", "OLD_RULE", "expired", meta={"expires_at": "2000-01-01"})
        store.remember("repo", "decision", "PATH_RULE", "bound", meta={"paths": ["src/a.py"]})
        store.remember("repo", "fact", "EXPLICIT", "ordinary")
        store.remember("repo", "decision", "ARCHIVED_SOURCE", "unverified", source="archive")
        store.remember("repo", "decision", "INFERRED", "legacy", meta={"inferred": True})
        assert "KEEP_ME" in store.handoff_pack("repo", worktree=str(repo), fact_limit=1)["text"]
        store.remember("repo", "decision", "RETIRED", "old", status="superseded")
        for worktree in (None, ".", str(ws), str(nested), str(tmp_path / "missing")):
            pack = store.handoff_pack("repo", worktree=worktree)
            assert not pack["projectAuthority"] and "KEEP_ME" not in pack["text"]
        for root in (repo, linked):
            pack = store.handoff_pack("repo", worktree=str(root))
            assert pack["factCount"] == 1 and "KEEP_ME" in pack["text"]
            assert "KEEP_ME" in wm_hooks.context(store, "repo", root)
            result = _make_handlers(store)["handoff_pack"]({"project": "repo", "worktree": str(root)})
            assert "KEEP_ME" in result["content"][0]["text"]
        run = subprocess.run([sys.executable, "-B", str(CLI), "pack", "--project", "repo",
                              "--worktree", str(repo)], env=env, capture_output=True, check=True)
        assert "KEEP_ME" in json.loads(run.stdout)["text"]
        projects_mod.register_project("child", nested)
        store.remember("child", "decision", "CHILD_ONLY", "registered")
        assert "KEEP_ME" not in store.handoff_pack("repo", worktree=str(nested))["text"]
        assert "CHILD_ONLY" in store.handoff_pack("child", worktree=str(nested))["text"]
        monkeypatch.setenv("RAG_PROJECT_AUTHORITY", "on")
        monkeypatch.setenv("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "off")
        assert not store.handoff_pack("repo", worktree=str(repo))["projectAuthority"]
        monkeypatch.setenv("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "on")
        pack = store.handoff_pack("repo")
        assert "EXPLICIT" in pack["text"] and "OLD_RULE" not in pack["text"]
    finally:
        store.close()


def test_pack_skips_oversize_records_and_reserves_decisions():
    import card

    facts = [
        {"kind": "decision", "title": "IMPORTANT", "content": "rule A\n\nrule B"},
        {"kind": "fact", "title": "LARGE", "content": "x" * 5000 + "\n\norphan paragraph"},
    ]
    for board in ("## Next\nresume", "## Next\nresume\n\n## History\n" + "word " * 2000):
        pack = card.build_pack("p", board, {}, facts, budget_tokens=1000)
        assert "IMPORTANT" in pack["text"] and "rule A\n\nrule B" in pack["text"]
        assert "orphan paragraph" not in pack["text"] and "LARGE" not in pack["text"]
        assert "resume" in pack["text"] and "facts" in pack["truncated"]
        assert pack["estTokens"] <= 1000


def test_resolution_lifecycle(tmp_path, monkeypatch):
    env, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "auto")
    env["WORKSPACE_MEMORY_PROJECT_AUTHORITY"] = "auto"
    repo = ws / "demo"
    _init_repo(repo)
    other = ws / "other"
    _init_repo(other)
    store = Store(db)
    try:
        tools = _make_handlers(store)
        mid, _ = store.remember("demo", "pitfall", "phantomerror", "previous defect")
        bound, _ = store.remember("demo", "pitfall", "bounderror", "rule", meta={"paths": ["src/a.py"]})
        rule, _ = store.remember("demo", "decision", "guard", "keep")
        req = {"id": mid, "project": "demo", "resolution": "resolve", "evidence": "regression case passed"}
        update = tools["memory_update"]
        for bad in ({"id": rule}, {"project": "other"}, {"evidence": ""}, {"content": "rewrite"},
                    {"resolution": "reopen"}, {"id": True}):
            assert update({**req, **bad}).get("isError")
        assert "phantomerror" in store.handoff_pack("demo", worktree=str(repo), budget_tokens=6000)["text"]
        assert store.recall("", project="demo", path="src/a.py")
        for identifier in (mid, bound, mid):
            assert not update({**req, "id": identifier}).get("isError")
        assert not store.recall("", project="demo", path="src/a.py")
        assert not store.recall("phantomerror", project="demo")
        assert "phantomerror" not in store.handoff_pack("demo", worktree=str(repo), budget_tokens=6000)["text"]
        assert not store.get_memories_by_ids("demo", [mid, bound])
        assert store.recall("phantomerror", project="demo", include_superseded=True)[0].id == mid
        old = tools["recall"]({"project": "demo", "ids": [mid], "include_superseded": True})
        assert "regression case passed" in old["content"][0]["text"]
        assert len(store.get_memory(mid).meta["resolution_history"]) == 1
        assert store.get_memory(mid).content == "previous defect"
        assert store.remember("demo", "pitfall", "phantomerror", "previous defect") == (mid, False)
        assert store.get_memory(mid).status == "superseded"
        with pytest.raises(ValueError):
            store.remember("demo", "pitfall", "phantomerror", "previous defect", revive=True)
        assert not update({**req, "resolution": "reopen", "evidence": "failed again"}).get("isError")
        assert store.recall("phantomerror", project="demo")[0].id == mid
        assert len(store.get_memory(mid).meta["resolution_history"]) == 2
        cmd = [sys.executable, "-B", str(CLI), "pitfall", "reopen", "--project", "demo",
               "--id", str(bound), "--evidence", "reproduced"]
        assert json.loads(subprocess.check_output(cmd, env=env))["ok"]
        assert store.recall("", project="demo", path="src/a.py")[0].id == bound
    finally:
        store.close()


def test_explicit_pack_query(tmp_path, monkeypatch):
    _, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECT_AUTHORITY", "auto")
    repo = ws / "demo"
    _init_repo(repo)
    (repo / "HANDOFF.md").write_text("## Next\n" + "current tasks\n" * 500 +
        "旧检索评测中原词 100% top-3，改说法 33% top-1，无关问题也有强制排名。", encoding="utf8")
    store = Store(db)
    try:
        tools = _make_handlers(store)
        args = dict(project="demo", worktree=str(repo), budget_tokens=1000)
        query = "只看当时的模型单轮排名就改主聊模型可靠吗？上次多轮复核有什么具体现象？"
        mid, _ = store.remember("demo", "pitfall", "主聊模型", "多轮耗时 55–115s",
                                meta={"paths": ["model.py"]})
        store.remember("other", "pitfall", "主聊模型", "多轮 secret")
        store.remember("demo", "pitfall", "主聊模型", "多轮 expired", meta={"expires_at": "2001-01-01"})
        plain = store.handoff_pack(**args)
        assert "33%" not in plain["text"] and "55–115" not in plain["text"]
        assert store.handoff_pack(**args, query=" ") == plain
        assert store.handoff_pack(**args, query="zzzznotfound") == plain
        assert store.handoff_pack(**args, query="模型多轮之外哪些条件值得重新检查？") == plain
        assert "55–115" not in store.handoff_pack("demo", query=query)["text"]
        with patch.object(store, "_touch_usage", side_effect=AssertionError):
            text = tools["handoff_pack"]({**args, "query": query})["content"][0]["text"]
        assert "55–115" in text and "secret" not in text and "多轮 expired" not in text
        result = store.handoff_pack(**args, query="旧检索评测中原词和改说法各有什么数字、统计口径？")
        assert "33% top-1" in result["text"] and "current tasks" in result["text"]
        assert result["estTokens"] <= 1000
        tools["memory_update"](dict(project="demo", id=mid, resolution="resolve", evidence="tested"))
        assert "55–115" not in store.handoff_pack(**args, query=query)["text"]
    finally:
        store.close()


def test_focused_handoff_and_shared_writes(tmp_path, monkeypatch):
    _, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    repo = ws / "demo"
    _init_repo(repo)
    store = Store(db)
    try:
        tools = _make_handlers(store)
        args = dict(project="demo", worktree=str(repo))
        rule = dict(title="deploy gate", content="original evidence " * 60, priority="guardrail",
                    summary="only after approval", revisit_when="policy changes", kind="decision")
        invalid = dict(title="do not pin", content="temporary", expires_at="invalid")
        assert tools["checkpoint_put"]({**args, "stage": "authorized", "next": ["ship"]})["isError"]
        result = tools["checkpoint_put"]({**args, "stage": "discussion", "goal": "release",
                                          "pin_decisions": [rule, invalid, dict(rule, scope="workspace")]})
        assert result["structuredContent"]["skipped_pins"] == [2, 3]
        mid, = result["structuredContent"]["pinned_decisions"]
        assert store.get_memory(mid).content == rule["content"].strip()
        assert not store.recall("temporary", project="demo")
        assert tools["remember"]({**invalid, "project": "demo"})["isError"]
        assert not tools["remember"]({**rule, "project": "demo", "title": "direct"}).get("isError")
        assert store.recent(project="demo", limit=1)[0].meta == store.get_memory(mid).meta
        for n in range(43):
            store.remember("demo", "decision", f"history {n}", f"ordinary note {n}")
        text = store.handoff_pack(**args)["text"]
        for term in ("[discussion] release", "[guardrail]", "only after approval", "policy changes", "history 42"):
            assert term in text
        assert "original evidence" not in text and "history 41" not in text
        assert "history 41" in store.handoff_pack(**args, budget_tokens=3000)["text"]
        rev = store.handoff_pack(**args)["handoffRevision"]
        tools["checkpoint_put"]({**args, "expected_revision": rev, "goal": "different task"})
        assert "[discussion]" not in store.handoff_pack(**args)["text"]
        old, _ = store.remember("demo", "pitfall", "old lesson", "longkeyword " * 100, meta={"paths": ["a.py"]})
        assert f"recall #{old}" in store.handoff_pack(**args, query="longkeyword")["text"]
    finally:
        store.close()
