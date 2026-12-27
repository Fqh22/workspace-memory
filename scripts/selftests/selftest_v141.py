"""v1.4.1 regression suite covering all real-world and audit fixes."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

scratch = tempfile.TemporaryDirectory(prefix="wm-v141-")
tmp = Path(scratch.name)
FIXTURE_ROOT = tmp / "projects"
FIXTURE_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["HOME"] = str(tmp / "home")
os.environ["USERPROFILE"] = str(tmp / "home")
os.environ["CODEX_HOME"] = str(tmp / "home" / ".codex")
os.environ["WORKSPACE_MEMORY_DATA"] = str(tmp / "data")
os.environ["DSH_RAG_DATA"] = str(tmp / "data")
os.environ["WORKSPACE_MEMORY_DB"] = str(tmp / "data" / "v141.db")
os.environ["DSH_RAG_DB"] = str(tmp / "data" / "v141.db")
os.environ["WORKSPACE_MEMORY_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["DSH_RAG_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["WORKSPACE_MEMORY_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["WORKSPACE_MEMORY_EMBED"] = "off"
os.environ["DSH_RAG_EMBED"] = "off"
os.environ["WORKSPACE_MEMORY_STARTUP_ARCHIVE"] = "0"
os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
os.environ["WORKSPACE_MEMORY_LANG"] = "zh"
os.environ["DSH_RAG_LANG"] = "zh"

import card as card_mod  # noqa: E402
import cleanup as cleanup_mod  # noqa: E402
import doctor as doctor_mod  # noqa: E402
import freshness as F  # noqa: E402
import merge as merge_mod  # noqa: E402
import projects as P  # noqa: E402
import server as srv  # noqa: E402
import transport_http  # noqa: E402
from store import Store  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=True, encoding="utf-8",
    )
    return r.stdout.strip()


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("# init\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "init")


def main() -> int:
    failed = 0

    def check(name: str, fn) -> None:
        nonlocal failed
        try:
            fn()
            print("  ✓", name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("  ✗", name, "->", f"{type(exc).__name__}: {exc}")

    # 1. 手工 HANDOFF.md 下 checkpoint_put 释放 claim、存快照、清晰提醒
    def t_manual_handoff_claim_and_snapshot():
        proj_dir = FIXTURE_ROOT / "manual-p"
        _init_repo(proj_dir)
        (proj_dir / "HANDOFF.md").write_text("# 手工看板\n保留手工内容\n", encoding="utf-8")
        srv.store = Store()
        with closing(srv.store._conn):
            c = srv.tool_work_claim({
                "project": "manual-p", "actor": "codex", "focus": "编辑模块", "files": ["a.py"],
            })["structuredContent"]["claim"]
            res = srv.tool_checkpoint_put({
                "project": "manual-p",
                "goal": "测试手工看板",
                "claim_id": c["claim_id"],
                "worktree": str(proj_dir),
                "actor": "codex",
            })
            assert res["structuredContent"]["publication"]["status"] == "manual", res
            txt = res["content"][0]["text"]
            assert "手工 HANDOFF.md 未改写" in txt and "优先读手工文件" in txt, txt
            assert srv.store.active_claims("manual-p") == [], "manual 发布也应释放显式 claim_id"
            _, rev = srv.store.published_handoff("manual-p")
            assert srv.store.get_snapshot("manual-p", rev) is None, "manual 发布未改写文件，不应为旧手工文件拍假新鲜快照"
            assert (proj_dir / "HANDOFF.md").read_text(encoding="utf-8").startswith("# 手工看板")

    check("手工 HANDOFF.md 下自动释放 claim_id、不拍假快照并给出清晰提醒", t_manual_handoff_claim_and_snapshot)

    # 2. 滑窗淘汰三路合并 + 并发删除报冲突与 diff + 手工看板不走自动合并
    def t_merge_sliding_window_and_diffs():
        base = {"goal": "g1", "done": ["d1", "d2", "d3", "d4", "d5", "d6"], "doing": ["t1", "t2"]}
        # Agent A 追加 d7，触发滑窗头部淘汰 d1
        cur = {"goal": "g1", "done": ["d2", "d3", "d4", "d5", "d6", "d7"], "doing": ["t1", "t2", "t3"]}
        merged, auto, conflicts = merge_mod.three_way_merge(
            base, cur, {"done": ["d1", "d2", "d3", "d4", "d5", "d6", "d8"]},
        )
        assert not conflicts and "done" in auto, (merged, auto, conflicts)
        assert "d7" in merged["done"] and "d8" in merged["done"], merged["done"]

        # Agent B 非 append 模式删除了仍在 cur 中的 t1，而 cur 也追加了 t3 -> 冲突而非静默复活
        _, _, conflicts_del = merge_mod.three_way_merge(base, cur, {"doing": ["t2"]})
        assert conflicts_del == ["doing"], conflicts_del

        diffs = merge_mod.conflict_diffs(base, cur, {"doing": ["t2"]}, conflicts_del)
        assert diffs["doing"]["current"] == ["t1", "t2", "t3"] and diffs["doing"]["incoming"] == ["t2"], diffs

        # 端到端：冲突返回 structuredContent.conflict_diffs；手工看板不走自动合并
        proj_dir = FIXTURE_ROOT / "merge-p"
        _init_repo(proj_dir)
        srv.store = Store()
        with closing(srv.store._conn):
            srv.tool_checkpoint_put({"project": "merge-p", "goal": "g0", "doing": ["t1", "t2"]})
            _, rev0 = srv.store.published_handoff("merge-p")
            srv.tool_checkpoint_put({
                "project": "merge-p", "expected_revision": rev0, "doing": ["t1", "t2", "t3"], "append": True,
            })
            c_res = srv.dispatch({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "merge-p", "expected_revision": rev0, "doing": ["t2"],
                }},
            })["result"]
            assert c_res["isError"] is True, c_res
            assert "doing" in c_res["structuredContent"].get("conflict_diffs", {}), c_res

            # 改成手工看板后，即使持旧 rev0 也必须报冲突
            (proj_dir / "HANDOFF.md").write_text("# 纯手工\n", encoding="utf-8")
            try:
                srv.store.try_auto_merge_checkpoint("merge-p", rev0, {"goal": "bad"})
                raise AssertionError("手工看板不应触发自动合并")
            except P.HandoffConflict:
                pass

    check("滑窗淘汰自动合并、并发删除冲突附 diff、手工看板拦自动合并", t_merge_sliding_window_and_diffs)

    # 3. 派生 handoff 镜像不再影响统计 (保留 sync_projects 起步序号)
    def t_stats_without_vectors():
        s = Store()
        with closing(s._conn):
            s.checkpoint_put("vec-p", {"goal": "v1"}, render_handoff=True)
            st = s.stats()
            assert "vectors" not in st and "missing_vectors" not in st, st
            assert st["active"] >= 1

    check("stats 精简掉向量字段且保持基础统计准确", t_stats_without_vectors)

    # 4. sync_projects 使用 registry 真实路径并忽略临时目录前缀
    def t_sync_projects_registry_and_temp_skip():
        sub = FIXTURE_ROOT / "_drafts" / "nested-app"
        sub.mkdir(parents=True, exist_ok=True)
        (FIXTURE_ROOT / "lint-layers-xyz123").mkdir(parents=True, exist_ok=True)
        (FIXTURE_ROOT / "dshrag-selftest-abc").mkdir(parents=True, exist_ok=True)
        P.register_project("nested-app", "_drafts/nested-app")
        s = Store()
        with closing(s._conn):
            s.sync_projects()
            row = s._conn.execute("SELECT dir_path FROM projects WHERE name='nested-app'").fetchone()
            assert row and Path(row["dir_path"]).resolve() == sub.resolve(), row and dict(row)
            bad = s._conn.execute(
                "SELECT name FROM projects WHERE name IN ('lint-layers-xyz123', 'dshrag-selftest-abc')"
            ).fetchall()
            assert not bad, f"临时测试目录不应登记入库: {[r['name'] for r in bad]}"

    check("sync_projects 写回 registry 真实路径并跳过临时目录前缀", t_sync_projects_registry_and_temp_skip)

    # 5. freshness: >25 脏文件不永久 unknown + 截断 dirty_files + 父仓子项目限域
    def t_freshness_scale_and_subproject():
        big_repo = FIXTURE_ROOT / "big-repo"
        _init_repo(big_repo)
        for i in range(45):
            (big_repo / f"f_{i:02d}.txt").write_text(f"v1-{i}\n", encoding="utf-8")
        snap1 = F.capture_snapshot(big_repo, actor="codex")
        assert snap1["partial"] is False, snap1
        assert len(snap1["dirty_files"]) == F.MAX_STORED_DIRTY_FILES, len(snap1["dirty_files"])
        assert snap1["dirty_files_total"] == 45, snap1["dirty_files_total"]
        assert F.evaluate_freshness(snap1, big_repo)["state"] == "fresh"

        # 改动第 42 个文件（不在截断展示列表内）仍应检出 stale 且 changed_total >= 1
        time.sleep(0.05)
        (big_repo / "f_42.txt").write_text("v2-modified-content\n", encoding="utf-8")
        res_mod = F.evaluate_freshness(snap1, big_repo)
        assert res_mod["state"] == "stale" and res_mod["changed_total"] >= 1, res_mod

        # 父仓子项目：修改子项目 HANDOFF.md 不自触发；修改兄弟目录不误报
        parent = FIXTURE_ROOT / "monorepo"
        _init_repo(parent)
        sub_a = parent / "sub" / "a"
        sub_b = parent / "sub" / "b"
        sub_a.mkdir(parents=True, exist_ok=True)
        sub_b.mkdir(parents=True, exist_ok=True)
        (sub_a / "code.py").write_text("a = 1\n", encoding="utf-8")
        (sub_a / "HANDOFF.md").write_text("# A\n", encoding="utf-8")
        (sub_b / "other.py").write_text("b = 1\n", encoding="utf-8")
        _git(parent, "add", ".")
        _git(parent, "commit", "-m", "add subprojects")
        snap_a = F.capture_snapshot(sub_a, actor="codex")
        assert snap_a["scope"] == "sub/a", snap_a

        (sub_a / "HANDOFF.md").write_text("# A updated\n", encoding="utf-8")
        (sub_b / "other.py").write_text("b = 2\n", encoding="utf-8")
        _git(parent, "add", "sub/b/other.py")
        _git(parent, "commit", "-m", "change sub b only")
        res_a = F.evaluate_freshness(snap_a, sub_a)
        assert res_a["state"] == "fresh", f"子项目应忽略自身 HANDOFF.md 与兄弟目录提交: {res_a}"

        (sub_a / "code.py").write_text("a = 2\n", encoding="utf-8")
        res_a2 = F.evaluate_freshness(snap_a, sub_a)
        assert res_a2["state"] == "stale", res_a2

    check("freshness 支持 >25 脏文件绿灯、截断列表及父仓子项目精确限域", t_freshness_scale_and_subproject)

    # 6. delete_project 清空快照/打卡并能删除 0 记忆项目
    def t_delete_project_complete():
        s = Store()
        with closing(s._conn):
            s.save_snapshot("ghost-empty", "rev-x", {"kind": "meta"})
            s.claim_work("ghost-empty", "codex", "任务")
            s._touch_project("ghost-empty")
            s._conn.commit()
            s.delete_project("ghost-empty")
            assert s._conn.execute("SELECT 1 FROM projects WHERE name='ghost-empty'").fetchone() is None
            assert s._conn.execute("SELECT 1 FROM handoff_snapshots WHERE project='ghost-empty'").fetchone() is None
            assert s._conn.execute("SELECT 1 FROM work_claims WHERE project='ghost-empty'").fetchone() is None

    check("delete_project 清空 snapshots/claims 且能删除 0 记忆项目", t_delete_project_complete)

    # 7. 写盘失败不污染 SQLite；checkpoint_promote 生成快照
    def t_atomic_write_and_promote_snapshot():
        proj_dir = FIXTURE_ROOT / "atomic-p"
        _init_repo(proj_dir)
        s = Store()
        with closing(s._conn):
            s.checkpoint_put("atomic-p", {"goal": "stable-goal"}, expected_revision=P.MISSING_REVISION)
            orig_cp = s.get_checkpoint("atomic-p")
            orig_ho = s.get_handoff("atomic-p")
            _, rev = s.published_handoff("atomic-p")
            outcome: dict[str, str] = {}
            with patch.object(P, "write_handoff_md", return_value=("failed", "disk locked")):
                s.checkpoint_put("atomic-p", {"goal": "corrupt-goal"}, expected_revision=rev, publication=outcome)
            assert outcome["status"] == "failed"
            assert s.get_checkpoint("atomic-p").meta["goal"] == "stable-goal", "写盘失败不应改写 SQLite checkpoint"
            assert s.get_handoff("atomic-p").id == orig_ho.id, "写盘失败不应新增 handoff 行"
            assert orig_cp.id == s.get_checkpoint("atomic-p").id

            # promote_draft 在锁内自动保存快照
            s.checkpoint_draft("atomic-p", {"goal": "promoted-goal"}, session_id="s-draft")
            p_out: dict[str, str] = {}
            s.promote_draft("atomic-p", expected_revision=rev, publication=p_out)
            assert p_out["status"] == "synced"
            _, rev2 = s.published_handoff("atomic-p")
            assert rev2 != rev
            assert s.get_snapshot("atomic-p", rev2) is not None, "promote_draft 应生成快照"

    check("写盘失败不污染 SQLite 且 promote_draft 自动生成快照", t_atomic_write_and_promote_snapshot)

    # 8. work_claim 续期、重叠提示、过期落库、超过 10 条过期不遮挡长 TTL 活跃声明
    def t_claims_renew_overlap_expire():
        s = Store()
        with closing(s._conn):
            c_long = s.claim_work("clm-p", "claude", "长期任务", files=["src/core.py"], worktree="/wt/a", ttl_minutes=240)
            # 同一 actor+worktree 续期复用 claim_id
            c_renew = s.claim_work("clm-p", "claude", "长期任务-续", files=["src/core.py"], worktree="/wt/a", ttl_minutes=300)
            assert c_renew["claim_id"] == c_long["claim_id"] and c_renew["renewed"] is True, c_renew

            # 另一 actor 重叠文件
            c_ov = s.claim_work("clm-p", "codex", "协同改 core", files=["src"], worktree="/wt/b", ttl_minutes=120)
            assert c_ov.get("overlaps") and c_ov["overlaps"][0]["claim_id"] == c_long["claim_id"], c_ov

            # 写入 12 条已过期声明，不应遮挡 c_long
            for i in range(12):
                s.claim_work("clm-p", f"bot-{i}", f"expired-{i}", ttl_minutes=0)
            time.sleep(0.05)
            actives = s.active_claims("clm-p", limit=3)
            ids = {x["claim_id"] for x in actives}
            assert c_long["claim_id"] in ids, f"长 TTL 声明不应被过期声明挤出: {actives}"
            exp_cnt = s._conn.execute(
                "SELECT COUNT(*) c FROM work_claims WHERE project='clm-p' AND status='expired'"
            ).fetchone()["c"]
            assert exp_cnt == 12, f"过期声明应落库为 expired，实际 {exp_cnt}"

            # 空参数调用 tool_work_release 必须报错
            srv.store = s
            rel_err = srv.tool_work_release({})
            assert rel_err["isError"] is True, rel_err

    check("work_claim 支持续期、重叠提示、expired 落库且不被过期行挤出", t_claims_renew_overlap_expire)

    # 9. pin_decisions + _shrink_card 边界裁剪 + authority=off 提示语
    def t_pin_decisions_shrink_and_authority_hint():
        proj_dir = FIXTURE_ROOT / "pin-p"
        _init_repo(proj_dir)
        srv.store = Store()
        with closing(srv.store._conn):
            res = srv.tool_checkpoint_put({
                "project": "pin-p",
                "goal": "交付核心修复",
                "pin_decisions": [{
                    "kind": "decision",
                    "title": "禁止绕过文件锁",
                    "content": "快照必须在 handoff_lock 内捕获",
                    "paths": ["src/store_handoff.py"],
                }],
            })
            assert not res["isError"], res
            assert len(res["structuredContent"].get("pinned_decisions", [])) == 1, res
            hits = srv.store.recall("", project="pin-p", path="src/store_handoff.py")
            assert any("禁止绕过文件锁" in h.title for h in hits), hits

            with patch.dict(os.environ, {"RAG_PROJECT_AUTHORITY": "0", "DSH_RAG_PROJECT_AUTHORITY": "0", "WORKSPACE_MEMORY_PROJECT_AUTHORITY": "0"}):
                pack_txt = srv.tool_handoff_pack({"project": "pin-p"})["content"][0]["text"]
            assert 'recall(project="pin-p"' in pack_txt, pack_txt
            assert "要查请直接读仓库根的 HANDOFF.md" not in pack_txt, pack_txt

        # _shrink_card 边界裁剪不拦腰切路径
        section = (
            card_mod.CARD_HEADER
            + "### 当前目标\n测试边界裁剪\n\n### 验收结果\n"
            + "- 第一项检查已通过 ops/verify.py\n"
            + "- 第二项检查已通过 ops/very/long/verification/script.py\n"
            + "- 第三项检查已通过 ops/another/long/path.py\n"
        )
        shrunk = card_mod._shrink_card(section, 95)
        assert "ops/very/long/verif" not in shrunk, f"不应拦腰切路径: {shrunk!r}"

    check("checkpoint_put pin_decisions、_shrink_card 边界裁剪与 authority=off 提示语", t_pin_decisions_shrink_and_authority_hint)

    # 10. resources/read(decisions) 不被 120 条 changelog 截断
    def t_resources_decisions_not_truncated():
        srv.store = Store()
        with closing(srv.store._conn):
            srv.store.remember("res-p", "decision", "关键架构决策", "必须保持纯标准库")
            for i in range(120):
                srv.store.remember("res-p", "changelog", f"变更-{i}", f"第 {i} 条变更记录内容")
            out = srv.PROTOCOL_HANDLERS["resources_read"]("workspace-memory://projects/res-p/decisions")
            txt = out["contents"][0]["text"]
            assert "关键架构决策" in txt, "decisions 资源不应被 120 条 changelog 挤掉"

    check("resources/read(decisions) 在 120 条 changelog 下不漏决策", t_resources_decisions_not_truncated)

    # 11. HTTP Mcp-Session-Id 校验、chunked、负值/超大 CL、query string (ASGI)
    def t_http_hardening():
        import socket
        import uvicorn

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        app = transport_http.build_asgi_app(
            "127.0.0.1",
            dispatch_fn=lambda req: {"jsonrpc": "2.0", "id": req.get("id"), "result": {"protocolVersion": "2025-06-18"}}
            if req.get("method") == "initialize"
            else {"jsonrpc": "2.0", "id": req.get("id"), "result": {}},
            health_fn=lambda: {"ok": True},
            log_fn=lambda _: None,
        )
        uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False))
        th = threading.Thread(target=uv.run, daemon=True)
        th.start()
        for _ in range(50):
            if uv.started:
                break
            time.sleep(0.02)
        try:
            # query string support on /healthz and /mcp
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("GET", "/healthz?t=1")
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 200, r.status

            # Default stateless mode: init omits Mcp-Session-Id, ghost sid & DELETE return 200
            prev_strict = os.environ.get("WORKSPACE_MEMORY_HTTP_STRICT_SESSION")
            prev_legacy_strict = os.environ.get("DSH_RAG_HTTP_STRICT_SESSION")
            try:
                os.environ.pop("WORKSPACE_MEMORY_HTTP_STRICT_SESSION", None)
                os.environ.pop("DSH_RAG_HTTP_STRICT_SESSION", None)
                init_b = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp?x=1", init_b, {"Content-Type": "application/json"})
                r = c.getresponse()
                r.read()
                sid = r.getheader("Mcp-Session-Id")
                c.close()
                assert r.status == 200 and sid is None, (r.status, sid)

                ping_b = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp", ping_b, {"Content-Type": "application/json", "Mcp-Session-Id": "ghost-sid"})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 200, r.status

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("DELETE", "/mcp", headers={"Mcp-Session-Id": "ghost-sid"})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 200, r.status

                # Opt-in strict mode: init -> session id, unknown -> 404, DELETE valid -> 200, reuse -> 404
                os.environ["WORKSPACE_MEMORY_HTTP_STRICT_SESSION"] = "1"
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp?x=1", init_b, {"Content-Type": "application/json"})
                r = c.getresponse()
                r.read()
                sid = r.getheader("Mcp-Session-Id")
                c.close()
                assert r.status == 200 and sid, (r.status, sid)

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp", ping_b, {"Content-Type": "application/json", "Mcp-Session-Id": "ghost-sid"})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 404, r.status

                # no session header -> stateless 200
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp", ping_b, {"Content-Type": "application/json"})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 200, r.status

                # DELETE valid -> 200, then reuse -> 404
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("DELETE", "/mcp", headers={"Mcp-Session-Id": sid})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 200, r.status

                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                c.request("POST", "/mcp", ping_b, {"Content-Type": "application/json", "Mcp-Session-Id": sid})
                r = c.getresponse()
                r.read()
                c.close()
                assert r.status == 404, r.status
            finally:
                if prev_strict is None:
                    os.environ.pop("WORKSPACE_MEMORY_HTTP_STRICT_SESSION", None)
                else:
                    os.environ["WORKSPACE_MEMORY_HTTP_STRICT_SESSION"] = prev_strict
                if prev_legacy_strict is None:
                    os.environ.pop("DSH_RAG_HTTP_STRICT_SESSION", None)
                else:
                    os.environ["DSH_RAG_HTTP_STRICT_SESSION"] = prev_legacy_strict

            # chunked POST -> 200
            payload = ping_b.encode("utf-8")
            chunked = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n0\r\n\r\n"
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.putrequest("POST", "/mcp")
            c.putheader("Content-Type", "application/json")
            c.putheader("Transfer-Encoding", "chunked")
            c.endheaders()
            c.send(chunked)
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 200, r.status

            # negative Content-Length -> 400
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.putrequest("POST", "/mcp")
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", "-1")
            c.endheaders()
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 400, r.status

            # oversized Content-Length -> 413
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.putrequest("POST", "/mcp")
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(transport_http.MAX_BODY_BYTES + 10))
            c.endheaders()
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 413, r.status
        finally:
            uv.should_exit = True
            th.join(timeout=5)

    check("HTTP Mcp-Session-Id 校验、chunked、负值/超大 CL 及 query string 兼容", t_http_hardening)

    # 12. FTS 归档清理与恢复补回 + project merge
    def t_fts_and_project_merge():
        db_file = tmp / "data" / "cross.db"
        s1 = Store(db_file)
        with closing(s1._conn):
            s1.remember("old-name", "fact", "共享知识", "需要迁移到新名字")
            m2, _ = s1.remember("old-name", "fact", "新知识", "另一条记录")

            # cleanup 归档删 FTS，restore 补回 FTS，doctor 不把 archived 报 missing_fts
            s1.archive_memories([m2])
            s1._conn.execute("DELETE FROM memories_fts WHERE rowid=?", (m2,))
            s1._conn.commit()
            rep = doctor_mod.run(s1, session_probe=0)
            fts_chk = next(c for c in rep["checks"] if "FTS" in c["name"] or "全文" in c["name"])
            assert fts_chk["level"] == "ok", fts_chk
            assert s1.restore_memory(m2) is True
            fts_row = s1._conn.execute("SELECT 1 FROM memories_fts WHERE rowid=?", (m2,)).fetchone()
            assert fts_row is not None, "restore_memory 应补回 FTS"

            # project merge
            s1.remember("new-name", "fact", "共享知识", "需要迁移到新名字")  # 制造重复项测试去重
            res = s1.merge_project("old-name", "new-name")
            assert res["deduped"] >= 1 and res["moved"] >= 1, res
            assert s1._conn.execute("SELECT COUNT(*) c FROM memories WHERE project='old-name'").fetchone()["c"] == 0

            # cleanup.apply 删除 FTS
            old_ts = "2020-01-01T00:00:00+08:00"
            ms, _ = s1.remember("new-name", "session", "老会话", "很久以前的测试内容", ts=old_ts)
            pl = cleanup_mod.plan(s1)
            done = cleanup_mod.apply(s1, pl)
            assert done["archived"] >= 1
            assert s1._conn.execute("SELECT 1 FROM memories_fts WHERE rowid=?", (ms,)).fetchone() is None

    check("cleanup/restore FTS 对称及 project merge 去重", t_fts_and_project_merge)

    # 13. 大批量 FTS5 裁剪 + temp_store=MEMORY + put_handoff 回滚不产生双 active
    def t_bulk_fts_prune_and_rollback():
        db_file = tmp / "data" / "bulk_fts.db"
        s = Store(db_file)
        with closing(s._conn):
            ts_val = s._conn.execute("PRAGMA temp_store").fetchone()[0]
            assert ts_val == 2, f"expected PRAGMA temp_store=MEMORY(2), got {ts_val}"
            # 写入 35 条 ~3000 字中英混合的 superseded handoff
            for i in range(35):
                body = f"交接卡版本 #{i} " + ("项目决策与验证记录 abcdef1234567890 " * 110)
                s.remember(
                    "bulk-p", "handoff", "项目交接卡", body,
                    status="superseded", source=f"seed#{i}",
                )
            mid_first = s.put_handoff("bulk-p", "当前有效交接卡内容 " + ("status ok " * 20), _write_file=False)
            assert mid_first > 0
            active_cnt = s._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project='bulk-p' AND kind='handoff' AND status='active'"
            ).fetchone()[0]
            sup_cnt = s._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project='bulk-p' AND kind='handoff' AND status='superseded'"
            ).fetchone()[0]
            assert active_cnt == 1 and sup_cnt == 15, (active_cnt, sup_cnt)
            rep = doctor_mod.run(s, session_probe=0)
            fts_chk = next(c for c in rep["checks"] if "FTS" in c["name"] or "全文" in c["name"])
            assert fts_chk["level"] == "ok", fts_chk

            # _prune_superseded_handoffs 抛异常时：异常透传、无残留事务、仍只有 1 条 active handoff
            with patch.object(s, "_prune_superseded_handoffs", side_effect=RuntimeError("boom")):
                raised = False
                try:
                    s.put_handoff("bulk-p", "新的交接卡内容触发裁剪异常", _write_file=False)
                except RuntimeError as exc:
                    raised = "boom" in str(exc)
                assert raised, "expected RuntimeError('boom')"
            assert not s._conn.in_transaction, "connection left in open transaction after rollback"
            active_after = s._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project='bulk-p' AND kind='handoff' AND status='active'"
            ).fetchone()[0]
            assert active_after == 1, f"expected 1 active handoff, got {active_after}"

    check("大批量 FTS5 裁剪、temp_store=MEMORY 与 put_handoff 回滚防护", t_bulk_fts_prune_and_rollback)

    # 14. HTTP /mcp/.well-known/* 静默过滤（ASGI）
    def t_http_quiet_probe_and_idle_timeout():
        assert transport_http._is_quiet_probe('"GET /mcp/.well-known/oauth-protected-resource HTTP/1.1" 404 -') is True
        assert transport_http._is_quiet_probe('"GET /mcp/.well-known/openid-configuration HTTP/1.1" 404 -') is True

        import socket
        import uvicorn

        logs: list[str] = []
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        app = transport_http.build_asgi_app(
            "127.0.0.1",
            dispatch_fn=lambda req: {"jsonrpc": "2.0", "id": req.get("id"), "result": {}},
            health_fn=lambda: {"ok": True},
            log_fn=logs.append,
        )
        uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False))
        th = threading.Thread(target=uv.run, daemon=True)
        th.start()
        for _ in range(50):
            if uv.started:
                break
            time.sleep(0.02)
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("GET", "/mcp/.well-known/oauth-protected-resource")
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 404, r.status
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("GET", "/healthz")
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 200, r.status
        finally:
            uv.should_exit = True
            th.join(timeout=5)
        assert not any("well-known" in line for line in logs), f"unexpected probe logs: {logs}"

    check("HTTP /mcp/.well-known/* 探测静默过滤", t_http_quiet_probe_and_idle_timeout)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 项失败'}")
    srv.close_logging()
    return 1 if failed else 0


if __name__ == "__main__":
    with scratch:
        sys.exit(main())
