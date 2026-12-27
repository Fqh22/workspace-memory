"""Bound repeated work without timing assertions or persistent project caches."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_stage1_state_trust import Store, _git, _init_repo, _make_handlers, _setup_env

import freshness
import projects
import wm_hooks


def test_pack_read_scope_and_immediate_edits(tmp_path, monkeypatch):
    _, db, ws, _ = _setup_env(tmp_path, monkeypatch)
    root = ws / "sample"
    _init_repo(root)
    board = root / "HANDOFF.md"
    board.write_text("first board", encoding="utf8")
    store = Store(db)
    try:
        handler = _make_handlers(store)["handoff_pack"]
        queries = []
        store._conn.set_trace_callback(queries.append)
        with patch.object(projects, "read_handoff_md", wraps=projects.read_handoff_md) as reader:
            assert "first board" in handler({"worktree": str(root)})["content"][0]["text"]
            assert reader.call_count == 1
            assert sum("SELECT name FROM projects" in q for q in queries) == 1
            board.write_text("other board", encoding="utf8")
            assert "other board" in handler({"worktree": str(root)})["content"][0]["text"]
            assert reader.call_count == 2
        with ThreadPoolExecutor(max_workers=1) as pool, projects.pack_reads():
            previous = store.published_handoff("sample")
            board.write_text("third board", encoding="utf8")
            assert pool.submit(store.published_handoff, "sample").result()[0] == "third board"
            assert store.published_handoff("sample") == previous
        assert store.published_handoff("sample")[0] == "third board"
        monkeypatch.setattr(wm_hooks, "_state", lambda: tmp_path / "activity.db")
        with patch.object(wm_hooks, "Store", side_effect=lambda: Store(db)) as opens:
            event = {"cwd": str(root), "hook_event_name": "SessionStart", "session_id": "perf-test"}
            assert "third board" in wm_hooks.hook_output(event)["hookSpecificOutput"]["additionalContext"]
            assert opens.call_count == 1
    finally:
        store.close()


def test_git_process_count_and_snapshot_changes(tmp_path, monkeypatch):
    _, _, ws, _ = _setup_env(tmp_path, monkeypatch)
    root = ws / "sample"
    _init_repo(root)
    sub = root / "nested dir"
    sub.mkdir()
    f = sub / "示例.txt"
    f.write_text("one")
    with patch.object(freshness, "_git", wraps=freshness._git) as git:
        saved = freshness.capture_snapshot(sub)
        assert git.call_count == 2
    assert saved["scope"] == sub.name and saved["branch"] == "main"
    assert freshness.evaluate_freshness(saved, sub)["state"] == "fresh"
    f.write_text("two")
    assert freshness.evaluate_freshness(saved, sub)["state"] == "stale"
    _git(root, "switch", "--detach")
    detached = freshness.capture_snapshot(sub)
    assert detached["branch"] == "HEAD" and detached["head_commit"] == saved["head_commit"]
    with patch.object(freshness, "_git", return_value=(-1, "")):
        assert freshness.evaluate_freshness(saved, sub)["state"] == "unknown"
