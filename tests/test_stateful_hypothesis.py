"""Hypothesis stateful fuzzing for Store invariants and property tests for 3-way merge."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def _isolate_env(base: Path) -> None:
    os.environ["HOME"] = str(base / "home")
    os.environ["USERPROFILE"] = str(base / "home")
    os.environ["CODEX_HOME"] = str(base / "home" / ".codex")
    os.environ["WORKSPACE_MEMORY_DATA"] = str(base / "data")
    os.environ["DSH_RAG_DATA"] = str(base / "data")
    os.environ["WORKSPACE_MEMORY_DB"] = str(base / "data" / "hyp.db")
    os.environ["DSH_RAG_DB"] = str(base / "data" / "hyp.db")
    os.environ["WORKSPACE_MEMORY_PROJECTS_ROOT"] = str(base / "projects")
    os.environ["DSH_RAG_PROJECTS_ROOT"] = str(base / "projects")
    os.environ["WORKSPACE_MEMORY_HANDOFFS_ROOT"] = str(base / "handoffs")
    os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(base / "handoffs")
    os.environ["WORKSPACE_MEMORY_EMBED"] = "off"
    os.environ["DSH_RAG_EMBED"] = "off"
    os.environ["WORKSPACE_MEMORY_STARTUP_ARCHIVE"] = "0"
    os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
    (base / "projects").mkdir(parents=True, exist_ok=True)
    (base / "handoffs").mkdir(parents=True, exist_ok=True)
    (base / "data").mkdir(parents=True, exist_ok=True)


class StoreStateMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        hyp_parent = ROOT / "build" / "hyp-tmp"
        hyp_parent.mkdir(parents=True, exist_ok=True)
        self._td = Path(tempfile.mkdtemp(dir=hyp_parent, prefix="wm-hyp-"))
        _isolate_env(self._td)
        import cleanup as cleanup_mod
        import paths as paths_mod
        import projects as projects_mod
        import store as store_mod
        import importlib

        importlib.reload(paths_mod)
        importlib.reload(projects_mod)
        self._cleanup = cleanup_mod
        self.store = store_mod.Store(self._td / "data" / "hyp.db")
        self.ids: list[int] = []

    def teardown(self) -> None:
        try:
            self.store.close()
        finally:
            shutil.rmtree(self._td, ignore_errors=True)

    @rule(
        project=st.sampled_from(["alpha", "beta"]),
        kind=st.sampled_from(["decision", "fact", "pitfall", "todo", "session"]),
        title=st.sampled_from(["规则A", "规则B", "记录C", "坑D"]),
        body=st.sampled_from(["内容一", "内容二", "内容三", "项目记忆验证"]),
        old=st.booleans(),
    )
    def op_remember(self, project: str, kind: str, title: str, body: str, old: bool) -> None:
        ts = "2020-01-01T00:00:00+08:00" if old and kind == "session" else None
        mid, _ = self.store.remember(
            project, kind, title, body,
            session_id="s-hyp" if kind == "session" else None,
            ts=ts,
        )
        if mid not in self.ids:
            self.ids.append(mid)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def op_add_vector(self, idx: int) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        row = self.store._conn.execute("SELECT status FROM memories WHERE id=?", (mid,)).fetchone()
        if row and row["status"] == "active":
            self.store.add_vector(mid, [1.0, float(idx % 5), 0.25], "hyp-model")

    @rule(
        project=st.sampled_from(["alpha", "beta"]),
        goal=st.sampled_from(["目标1", "目标2", "目标3"]),
    )
    def op_checkpoint_put(self, project: str, goal: str) -> None:
        mid, _, _ = self.store.checkpoint_put(
            project, {"goal": goal}, render_handoff=False, reembed=False,
        )
        if mid and mid not in self.ids:
            self.ids.append(mid)

    @rule(
        project=st.sampled_from(["alpha", "beta"]),
        body=st.sampled_from(["交接卡v1", "交接卡v2", "交接卡v3"]),
    )
    def op_put_handoff(self, project: str, body: str) -> None:
        mid = self.store.put_handoff(project, body, _write_file=False)
        if mid and mid not in self.ids:
            self.ids.append(mid)

    @rule(idx=st.integers(min_value=0, max_value=20))
    def op_archive(self, idx: int) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        row = self.store._conn.execute("SELECT kind FROM memories WHERE id=?", (mid,)).fetchone()
        if row and row["kind"] not in ("handoff", "checkpoint"):
            self.store.archive_memories([mid])

    @rule(idx=st.integers(min_value=0, max_value=20))
    def op_restore(self, idx: int) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        row = self.store._conn.execute("SELECT kind FROM memories WHERE id=?", (mid,)).fetchone()
        if row and row["kind"] not in ("handoff", "checkpoint"):
            self.store.restore_memory(mid)

    @rule(project=st.sampled_from(["alpha", "beta"]))
    def op_supersede_kind(self, project: str) -> None:
        self.store.supersede_kind(project, "fact")

    @rule(
        idx=st.integers(min_value=0, max_value=20),
        status=st.sampled_from(["superseded", "archived"]),
    )
    def op_set_status(self, idx: int, status: str) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        self.store.set_status(mid, status)

    @rule()
    def op_cleanup_apply(self) -> None:
        pl = self._cleanup.plan(self.store, include_stale_feedback=True)
        if pl["candidates"]:
            self._cleanup.apply(self.store, pl)

    @rule(
        idx=st.integers(min_value=0, max_value=20),
        exp=st.sampled_from([None, "2020-01-01", "2099-12-31", ""]),
        fb=st.sampled_from([None, "helpful", "stale"]),
        new_body=st.sampled_from([None, "更新内容A", "更新内容B"]),
    )
    def op_update_memory(self, idx: int, exp: str | None, fb: str | None, new_body: str | None) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        self.store.update_memory(mid, content=new_body, reembed=False, expires_at=exp, feedback=fb)

    @rule(
        idx=st.integers(min_value=0, max_value=20),
        rating=st.sampled_from(["helpful", "stale"]),
    )
    def op_record_feedback(self, idx: int, rating: str) -> None:
        if not self.ids:
            return
        mid = self.ids[idx % len(self.ids)]
        try:
            self.store.record_feedback(mid, rating)
        except ValueError:
            pass

    @rule(
        project=st.sampled_from(["alpha", "beta"]),
        action=st.sampled_from(["draft", "promote", "drop"]),
        goal=st.sampled_from(["草稿目标1", "草稿目标2"]),
    )
    def op_draft_lifecycle(self, project: str, action: str, goal: str) -> None:
        if action == "draft":
            self.store.checkpoint_draft(project, {"goal": goal})
        elif action == "promote":
            try:
                self.store.promote_draft(project)
            except Exception:  # noqa: BLE001
                pass
        else:
            self.store.drop_draft(project)

    @rule(
        project=st.sampled_from(["alpha", "beta"]),
        actor=st.sampled_from(["codex", "claude"]),
        action=st.sampled_from(["claim", "release", "list"]),
    )
    def op_work_claim_release(self, project: str, actor: str, action: str) -> None:
        if action == "claim":
            self.store.claim_work(project, actor, "fuzz focus", files=["src/a.py"], ttl_minutes=30)
        elif action == "release":
            self.store.release_work(project=project, actor=actor)
        else:
            self.store.active_claims(project)

    @rule()
    def op_cleanup_purge(self) -> None:
        pl = self._cleanup.plan(self.store, include_stale_feedback=True)
        if pl["candidates"]:
            self._cleanup.apply(self.store, pl)
        self._cleanup.purge(self.store, days=0)

    @invariant()
    def check_engine_invariants(self) -> None:
        conn = self.store._conn
        assert not conn.in_transaction, "uncommitted transaction leaked"
        dups = conn.execute(
            "SELECT project, kind, COUNT(*) c FROM memories "
            "WHERE status='active' AND kind IN ('handoff', 'checkpoint') "
            "GROUP BY project, kind HAVING c > 1"
        ).fetchall()
        assert not dups, f"duplicate active singletons: {[tuple(r) for r in dups]}"
        bad_vecs = conn.execute(
            "SELECT COUNT(*) FROM vectors v LEFT JOIN memories m ON m.id=v.memory_id "
            "WHERE m.id IS NULL OR m.status IN ('superseded', 'archived')"
        ).fetchone()[0]
        assert bad_vecs == 0, f"orphan or inactive vectors found: {bad_vecs}"
        missing_fts = conn.execute(
            "SELECT COUNT(*) FROM memories m LEFT JOIN memories_fts f ON f.rowid=m.id "
            "WHERE f.rowid IS NULL AND m.status IN ('active', 'draft')"
        ).fetchone()[0]
        stray_fts = conn.execute(
            "SELECT COUNT(*) FROM memories_fts f LEFT JOIN memories m ON m.id=f.rowid "
            "WHERE m.id IS NULL"
        ).fetchone()[0]
        assert missing_fts == 0 and stray_fts == 0, (missing_fts, stray_fts)


def test_store_stateful_machine() -> None:
    from hypothesis.stateful import run_state_machine_as_test

    run_state_machine_as_test(
        StoreStateMachine,
        settings=settings(max_examples=40, stateful_step_count=20, deadline=None),
    )


_text_val = st.text(alphabet="abcdefghij0123456789_-", min_size=1, max_size=8)
_list_val = st.lists(_text_val, min_size=0, max_size=4, unique=True)


@settings(max_examples=60, deadline=None)
@given(
    base_goal=_text_val,
    a_goal=_text_val,
    b_done=_list_val,
)
def test_three_way_merge_disjoint_never_conflicts(base_goal: str, a_goal: str, b_done: list[str]) -> None:
    import merge as merge_mod

    base = {"goal": base_goal, "done": ["init"]}
    cur = {"goal": a_goal, "done": ["init"]}
    patch = {"done": ["init", *b_done]}
    merged, _auto, conflicts = merge_mod.three_way_merge(base, cur, patch)
    assert not conflicts, (base, cur, patch, conflicts)
    assert "goal" not in merged
    for item in b_done:
        assert item in merged["done"]


@settings(max_examples=40, deadline=None)
@given(
    base_goal=_text_val,
    shared_goal=_text_val,
)
def test_three_way_merge_identical_edit_converges(base_goal: str, shared_goal: str) -> None:
    import merge as merge_mod

    base = {"goal": base_goal}
    merged, _auto, conflicts = merge_mod.three_way_merge(base, {"goal": shared_goal}, {"goal": shared_goal})
    assert not conflicts
    assert merged["goal"] == shared_goal


@settings(max_examples=40, deadline=None)
@given(
    base_goal=st.just("base"),
    a_goal=st.just("branch-a"),
    b_goal=st.just("branch-b"),
)
def test_three_way_merge_conflicting_scalar_reports_conflict(base_goal: str, a_goal: str, b_goal: str) -> None:
    import merge as merge_mod

    _merged, _auto, conflicts = merge_mod.three_way_merge(
        {"goal": base_goal}, {"goal": a_goal}, {"goal": b_goal}
    )
    assert "goal" in conflicts
