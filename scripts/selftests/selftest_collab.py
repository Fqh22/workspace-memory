"""多 Agent 协作与交接新鲜度自测（schema v7、快照、打卡、红绿灯）。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

scratch = tempfile.TemporaryDirectory(prefix="dshrag-collab-")
tmp = Path(scratch.name)
os.environ["DSH_RAG_DATA"] = str(tmp)
os.environ["DSH_RAG_DB"] = str(tmp / "collab.db")
FIXTURE_ROOT = tmp / "projects"
(FIXTURE_ROOT / "demo").mkdir(parents=True, exist_ok=True)
os.environ["DSH_RAG_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["DSH_RAG_EMBED"] = "off"
os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
os.environ["WORKSPACE_MEMORY_LANG"] = "zh"

import schema as schema_mod  # noqa: E402
from store import Store  # noqa: E402


def main() -> int:
    failed = 0

    def check(name, fn):
        nonlocal failed
        try:
            fn()
            print("  ✓", name)
        except Exception as e:
            failed += 1
            print("  ✗", name, "->", f"{type(e).__name__}: {e}")

    print("== Schema v7 迁移与快照/打卡存储 ==")

    def t_schema_v7():
        assert schema_mod.SCHEMA_VERSION >= 7, f"期望 SCHEMA_VERSION>=7，实际 {schema_mod.SCHEMA_VERSION}"
        # 模拟一个 v6 库升级到 v7
        v6_db = tmp / "v6_upgrade.db"
        conn = sqlite3.connect(str(v6_db))
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE projects (name TEXT PRIMARY KEY, dir_path TEXT, first_seen TEXT NOT NULL, updated_at TEXT NOT NULL, archived_at TEXT);
            CREATE TABLE memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, kind TEXT NOT NULL,
                title TEXT NOT NULL, content TEXT NOT NULL, meta_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'active', superseded_by INTEGER, session_id TEXT,
                source TEXT NOT NULL DEFAULT 'manual', use_count INTEGER NOT NULL DEFAULT 0,
                last_used_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                content_hash TEXT NOT NULL UNIQUE
            );
            CREATE TABLE vectors (memory_id INTEGER PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE sessions (session_id TEXT PRIMARY KEY, project TEXT, title TEXT, cwd TEXT, origin TEXT, started_at TEXT, last_seen_at TEXT, archived_at TEXT, memory_id INTEGER, compact_count INTEGER NOT NULL DEFAULT 0, detail_json TEXT NOT NULL DEFAULT '{}');
            PRAGMA user_version=6;
        """)
        conn.commit()
        res = schema_mod.ensure(conn, v6_db)
        assert res["from"] == 6 and res["to"] == schema_mod.SCHEMA_VERSION, res
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "handoff_snapshots" in tables and "work_claims" in tables, tables
        conn.close()

    check("v6 库可纯加法迁移至 v7 并建立快照与打卡表", t_schema_v7)

    s = Store()
    with closing(s._conn):
        def t_snapshot_crud():
            snap = {
                "kind": "git",
                "worktree": str(FIXTURE_ROOT / "demo"),
                "branch": "main",
                "head_commit": "abc1234",
                "dirty_digest": "0000",
                "tracked_files": {"a.py": "1111"},
                "actor": "codex",
            }
            s.save_snapshot("demo", "rev-1", snap)
            got = s.get_snapshot("demo", "rev-1")
            assert got is not None and got["head_commit"] == "abc1234" and got["actor"] == "codex", got
            assert s.get_snapshot("demo", "rev-other") is None

        check("快照按 (project, revision) 存取隔离", t_snapshot_crud)

        def t_claims_lifecycle():
            c1 = s.claim_work("demo", "codex", "修复缓存前缀", files=["src/prompt.py"], ttl_minutes=60)
            c2 = s.claim_work("demo", "antigravity", "补文档", ttl_minutes=0)  # 立即过期
            time.sleep(0.05)
            actives = s.active_claims("demo")
            assert len(actives) == 1, f"过期声明应被过滤: {actives}"
            assert actives[0]["claim_id"] == c1["claim_id"]
            assert actives[0]["actor"] == "codex"
            assert actives[0]["files"] == ["src/prompt.py"]

            # 释放无效 ID 不影响 c1
            assert s.release_work(claim_id="non-existent") == 0
            assert len(s.active_claims("demo")) == 1

            # 显式按 claim_id 释放
            assert s.release_work(claim_id=c1["claim_id"]) == 1
            assert s.active_claims("demo") == []

        check("在途打卡创建、TTL 自动过期与显式 claim_id 释放", t_claims_lifecycle)

    print("== 现场指纹与三态红绿灯 ==")

    def t_freshness_git_and_worktrees():
        import subprocess
        import freshness as F

        def git(cwd: Path, *args: str) -> str:
            r = subprocess.run(
                ["git", "-C", str(cwd), *args],
                capture_output=True, text=True, check=True, encoding="utf-8",
            )
            return r.stdout.strip()

        repo = tmp / "git_repo"
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-b", "main")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")
        (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
        (repo / "HANDOFF.md").write_text("# init\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "init commit")

        # 1. 刚采集快照，修改 HANDOFF.md 自身不应自触发 stale
        snap1 = F.capture_snapshot(repo, tracked_files=["app.py"], actor="codex")
        (repo / "HANDOFF.md").write_text("# updated handoff\n", encoding="utf-8")
        res_fresh = F.evaluate_freshness(snap1, repo, tracked_files=["app.py"])
        assert res_fresh["state"] == "fresh", f"修改 HANDOFF.md 不应触发 stale: {res_fresh}"
        tail_fresh = F.format_tail(res_fresh, [])
        assert len(tail_fresh) == 1 and "🟢" in tail_fresh[0], tail_fresh

        # 2. 修改脏文件 app.py -> stale；再改第二次仍能检测到变化
        (repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
        res_dirty1 = F.evaluate_freshness(snap1, repo, tracked_files=["app.py"])
        assert res_dirty1["state"] == "stale" and "app.py" in res_dirty1["changed_files"], res_dirty1

        snap_dirty = F.capture_snapshot(repo, tracked_files=["app.py"], actor="codex")
        (repo / "app.py").write_text("print('v3-second-edit')\n", encoding="utf-8")
        res_dirty2 = F.evaluate_freshness(snap_dirty, repo, tracked_files=["app.py"])
        assert res_dirty2["state"] == "stale", f"同一脏文件二次修改应检出 stale: {res_dirty2}"

        # 3. 提交新 commit -> stale 且报告 commits_behind >= 1
        git(repo, "add", "app.py")
        git(repo, "commit", "-m", "feat: update app to v3")
        res_ahead = F.evaluate_freshness(snap1, repo, tracked_files=["app.py"])
        assert res_ahead["state"] == "stale" and res_ahead["commits_behind"] == 1, res_ahead
        assert any("update app to v3" in subj for subj in res_ahead["commit_subjects"]), res_ahead

        # 4. 另开独立 Git worktree 分叉提交 -> 跨 worktree 分叉必须返回 unknown（绝不假绿灯）
        wt2 = tmp / "git_repo_wt2"
        git(repo, "worktree", "add", "-b", "feat-b", str(wt2), "HEAD~1")
        (wt2 / "other.py").write_text("x = 1\n", encoding="utf-8")
        git(wt2, "add", "other.py")
        git(wt2, "commit", "-m", "feat: branch b work")
        snap_main = F.capture_snapshot(repo, actor="codex")
        res_div = F.evaluate_freshness(snap_main, wt2)
        assert res_div["state"] == "unknown", f"分叉 worktree 必须返回 unknown: {res_div}"

        # 5. 无快照（如手工编辑改变 revision）-> unknown
        res_none = F.evaluate_freshness(None, repo)
        assert res_none["state"] == "unknown", res_none

    check("Git 三态红绿灯：防自触发、脏文件二次修改、落后提交、分叉 worktree 诚实 unknown", t_freshness_git_and_worktrees)

    def t_freshness_non_git():
        import freshness as F

        nogit = tmp / "plain_dir"
        nogit.mkdir(parents=True, exist_ok=True)
        (nogit / "notes.txt").write_text("hello", encoding="utf-8")
        old_ceiling = os.environ.get("GIT_CEILING_DIRECTORIES")
        os.environ["GIT_CEILING_DIRECTORIES"] = str(tmp)
        try:
            snap = F.capture_snapshot(nogit, actor="antigravity")
            assert snap["kind"] == "fs", snap
            assert F.evaluate_freshness(snap, nogit)["state"] == "fresh"

            time.sleep(0.05)
            (nogit / "notes2.txt").write_text("world", encoding="utf-8")
            res = F.evaluate_freshness(snap, nogit)
            assert res["state"] == "unknown", f"非 Git 目录变动应给弱信号 unknown: {res}"
        finally:
            if old_ceiling is None:
                os.environ.pop("GIT_CEILING_DIRECTORIES", None)
            else:
                os.environ["GIT_CEILING_DIRECTORIES"] = old_ceiling

    check("非 Git 目录：未变时 fresh，变化时给弱信号 unknown", t_freshness_non_git)

    print("== MCP 工具集分流与双 Agent 接力端到端 ==")

    def t_mcp_profile_and_relay():
        import json
        import subprocess
        import server as srv

        srv.store = Store()
        with closing(srv.store._conn):
            # 1. core vs full 工具集分流与 schema 净减负
            srv.ACTIVE_TOOL_PROFILE = "full"
            full_tools = srv.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            full_names = {t["name"] for t in full_tools}
            assert "archive_sessions" in full_names and "cache_stats" in full_names and "work_claim" in full_names

            srv.ACTIVE_TOOL_PROFILE = "core"
            core_tools = srv.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
            core_names = {t["name"] for t in core_tools}
            assert "work_claim" in core_names and "handoff_pack" in core_names
            assert "archive_sessions" not in core_names and "cache_stats" not in core_names
            full_bytes = len(json.dumps(full_tools, ensure_ascii=False).encode("utf-8"))
            core_bytes = len(json.dumps(core_tools, ensure_ascii=False).encode("utf-8"))
            assert core_bytes < full_bytes, f"core schema 应更轻: core={core_bytes}, full={full_bytes}"
            print(f"    (schema 净减负: full={full_bytes}B -> core={core_bytes}B, 省 {full_bytes - core_bytes}B)")

            # core 模式下直接调用被隐藏的旧工具必须拒绝
            denied = srv.dispatch({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "archive_sessions", "arguments": {}},
            })
            assert "error" in denied and "未启用" in denied["error"]["message"], denied

            # 2. 双 Agent 接力：codex 打卡 -> 发布 -> antigravity 读到最新 -> codex 提交新 commit -> antigravity 读到红灯
            relay_repo = FIXTURE_ROOT / "relay-proj"
            relay_repo.mkdir(parents=True, exist_ok=True)

            def git(cwd: Path, *args: str) -> str:
                return subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    capture_output=True, text=True, check=True, encoding="utf-8",
                ).stdout.strip()

            git(relay_repo, "init", "-b", "main")
            git(relay_repo, "config", "user.email", "test@example.com")
            git(relay_repo, "config", "user.name", "Test")
            (relay_repo / "main.py").write_text("v = 1\n", encoding="utf-8")
            git(relay_repo, "add", ".")
            git(relay_repo, "commit", "-m", "init relay")

            # Codex 打卡
            c_res = srv.tool_work_claim({
                "project": "relay-proj", "actor": "codex", "focus": "重构核心模块",
                "files": ["main.py"], "worktree": str(relay_repo),
            })
            claim_id = c_res["structuredContent"]["claim"]["claim_id"]

            # Antigravity 开场看到在途打卡
            p0 = srv.tool_handoff_pack({"project": "relay-proj", "worktree": str(relay_repo)})["content"][0]["text"]
            assert "🟡 在途声明：[codex] 重构核心模块" in p0, p0

            # Codex 完成并发布（自动释放打卡 + 锚定现场快照）
            put1 = srv.tool_checkpoint_put({
                "project": "relay-proj", "goal": "完成 v1", "done": ["初始化"],
                "validation": ["Codex: 单元测试通过"], "files": [{"path": "main.py", "why": "入口"}],
                "worktree": str(relay_repo), "actor": "codex", "claim_id": claim_id,
            })
            assert put1["structuredContent"]["publication"]["status"] == "synced", put1
            assert srv.store.active_claims("relay-proj") == [], "synced 后应自动释放显式 claim_id"

            # Antigravity 读到绿灯与最新 revision
            p1 = srv.tool_handoff_pack({"project": "relay-proj", "worktree": str(relay_repo)})["content"][0]["text"]
            assert "交接新鲜度：🟢 最新" in p1, p1
            _, rev1 = srv.store.published_handoff("relay-proj")

            # Codex 又提交了新改动但忘了更新交接 -> Antigravity 复核立即亮红灯
            (relay_repo / "main.py").write_text("v = 2\n", encoding="utf-8")
            git(relay_repo, "add", "main.py")
            git(relay_repo, "commit", "-m", "fix: hotfix v2")
            p2 = srv.tool_handoff_pack({"project": "relay-proj", "worktree": str(relay_repo)})["content"][0]["text"]
            assert "交接新鲜度：🔴 已过期" in p2 and "hotfix v2" in p2, p2

            # 并发冲突测试：使用过期 revision 提交时返回冲突提示，且不释放活跃打卡
            c_ag = srv.tool_work_claim({"project": "relay-proj", "actor": "antigravity", "focus": "补验收"})
            ag_cid = c_ag["structuredContent"]["claim"]["claim_id"]
            conflict = srv.dispatch({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {
                    "name": "checkpoint_put",
                    "arguments": {
                        "project": "relay-proj", "expected_revision": "stale-rev-000",
                        "validation": ["Antigravity: 集成测试通过"], "claim_id": ag_cid,
                    },
                },
            })["result"]
            assert conflict["structuredContent"]["publication"]["status"] == "conflict", conflict
            assert "validation" in conflict["content"][0]["text"] and rev1 in conflict["content"][0]["text"], conflict
            assert len(srv.store.active_claims("relay-proj")) == 1, "冲突时不应释放打卡"

            # 用正确 revision 合并双方验收并发布
            put2 = srv.tool_checkpoint_put({
                "project": "relay-proj", "expected_revision": rev1,
                "validation": ["Codex: 单元测试通过", "Antigravity: 集成测试通过"],
                "worktree": str(relay_repo), "actor": "antigravity", "claim_id": ag_cid,
            })
            assert put2["structuredContent"]["publication"]["status"] == "synced", put2
            assert srv.store.active_claims("relay-proj") == []
            final_text = srv.tool_handoff_pack({"project": "relay-proj", "worktree": str(relay_repo)})["content"][0]["text"]
            assert "Codex: 单元测试通过" in final_text and "Antigravity: 集成测试通过" in final_text
            assert "交接新鲜度：🟢 最新" in final_text

            # 3. 增量追加模式 (append=True) + 按 worktree 自动反推项目名（不传 project）
            _, rev2 = srv.store.published_handoff("relay-proj")
            put3 = srv.tool_checkpoint_put({
                "worktree": str(relay_repo),
                "expected_revision": rev2,
                "append": True,
                "done": ["初始化", "Grok 独立复核完成"],
                "validation": ["Grok: 边界检查通过"],
                "files": [{"path": "main.py", "why": "入口（已复核）"}, {"path": "extra.py", "why": "新增"}],
                "actor": "grok",
            })
            assert put3["structuredContent"]["publication"]["status"] == "synced", put3
            # 只传 worktree 自动识别项目
            auto_pack = srv.tool_handoff_pack({"worktree": str(relay_repo)})["content"][0]["text"]
            assert "Codex: 单元测试通过" in auto_pack and "Antigravity: 集成测试通过" in auto_pack and "Grok: 边界检查通过" in auto_pack, auto_pack
            assert "Grok 独立复核完成" in auto_pack and "extra.py" in auto_pack, auto_pack
            assert auto_pack.count("- 初始化") == 1, "append 模式应去重，不重复写入相同条目"

    check("HTTP core / stdio full 分流、schema 净减负、双 Agent 接力、增量追加与目录自动识别", t_mcp_profile_and_relay)

    print()
    print("结果:", "全部通过" if failed == 0 else f"{failed} 项失败")
    if "server" in sys.modules:
        sys.modules["server"].close_logging()
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    with scratch:
        sys.exit(main())
