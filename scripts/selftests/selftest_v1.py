"""v1.0.0 专项自测：字段级三路自动合并、路径绑定决策召回、孤儿项目提示、cli status Hook。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

scratch = tempfile.TemporaryDirectory(prefix="dshrag-v1-")
tmp = Path(scratch.name)
os.environ["DSH_RAG_DATA"] = str(tmp)
os.environ["DSH_RAG_DB"] = str(tmp / "v1.db")
FIXTURE_ROOT = tmp / "projects"
DEMO_DIR = FIXTURE_ROOT / "demo"
DEMO_DIR.mkdir(parents=True, exist_ok=True)
os.environ["DSH_RAG_PROJECTS_ROOT"] = str(FIXTURE_ROOT)
os.environ["DSH_RAG_HANDOFFS_ROOT"] = str(tmp / "handoffs")
os.environ["DSH_RAG_EMBED"] = "off"
os.environ["DSH_RAG_STARTUP_ARCHIVE"] = "0"
os.environ["WORKSPACE_MEMORY_LANG"] = "zh"

import merge as merge_mod  # noqa: E402
import server as srv  # noqa: E402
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

    print("== 1. 纯逻辑：字段级三路合并 ==")

    def t_merge_pure():
        base = {"goal": "v1", "done": ["a"], "validation": ["t1"]}
        cur = {"goal": "v1", "done": ["a", "b"], "validation": ["t1"]}
        # B 基于 base 只改 validation -> 自动合并成功
        merged, auto, conflicts = merge_mod.three_way_merge(base, cur, {"validation": ["t1", "t2"]})
        assert not conflicts and "validation" in auto, (merged, auto, conflicts)
        assert merged["validation"] == ["t1", "t2"]

        # B 基于 base 同样改 goal（而 cur 也把 goal 改成了 v2）-> 真实冲突
        cur2 = {"goal": "v2", "done": ["a"]}
        _, _, conflicts2 = merge_mod.three_way_merge(base, cur2, {"goal": "v3"})
        assert conflicts2 == ["goal"], conflicts2

    check("非重叠字段与列表追加自动合并，同标量并发修改报冲突", t_merge_pure)

    print("== 2. MCP 端到端：双 Agent 并发写自动合并 + 真实冲突拦截 ==")

    def t_mcp_auto_merge():
        srv.store = Store()
        with closing(srv.store._conn):
            # 初始发布 rev0
            r0 = srv.dispatch({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "demo", "goal": "初始目标", "done": ["step1"], "validation": ["check1"],
                }},
            })["result"]
            assert not r0["isError"], r0
            _, rev0 = srv.store.published_handoff("demo")
            assert rev0

            # Agent A 持 rev0 更新 done -> rev1
            r1 = srv.dispatch({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "demo", "expected_revision": rev0,
                    "done": ["step2-by-A"], "append": True,
                }},
            })["result"]
            assert not r1["isError"], r1
            _, rev1 = srv.store.published_handoff("demo")
            assert rev1 != rev0

            # Agent B 仍持旧 rev0 更新 validation（互不重叠）-> 应服务端三路自动合并成功！
            r2 = srv.dispatch({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "demo", "expected_revision": rev0,
                    "validation": ["check2-by-B"], "append": True,
                }},
            })["result"]
            assert not r2["isError"], r2
            assert r2["structuredContent"].get("auto_merged") is True, r2
            cp = srv.store.get_checkpoint("demo")
            assert "step2-by-A" in cp.meta["done"] and "check2-by-B" in cp.meta["validation"], cp.meta

            # Agent C 持旧 rev0 把 goal 改成 G1，同时先让 A 持当前版本把 goal 改成 G2 -> C 必须冲突
            _, rev2 = srv.store.published_handoff("demo")
            srv.dispatch({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "demo", "expected_revision": rev2, "goal": "目标-A",
                }},
            })
            r_conflict = srv.dispatch({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "checkpoint_put", "arguments": {
                    "project": "demo", "expected_revision": rev2, "goal": "目标-C",
                }},
            })["result"]
            assert r_conflict["isError"] is True, r_conflict
            assert r_conflict["structuredContent"]["publication"]["status"] == "conflict", r_conflict

    check("双 Agent 持旧版本修改不同字段自动合并，并发改同一 goal 准确拦截冲突", t_mcp_auto_merge)

    print("== 3. 路径绑定决策记忆（零向量精准召回）与孤儿项目提示 ==")

    def t_path_recall_and_orphan_hint():
        srv.store = Store()
        with closing(srv.store._conn):
            r_mem = srv.dispatch({
                "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {"name": "remember", "arguments": {
                    "project": "demo",
                    "kind": "decision",
                    "title": "存储层禁止顶层硬依赖 numpy",
                    "content": "未装 numpy 时自动退化为纯 Python array/math。",
                    "paths": ["src/store*.py", "app_core/memory"],
                }},
            })["result"]
            assert not r_mem["isError"] and "已绑定路径" in r_mem["content"][0]["text"], r_mem

            # 纯按 path 召回（query 留空，DSH_RAG_EMBED=off 零向量）
            r_hit = srv.dispatch({
                "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                "params": {"name": "recall", "arguments": {
                    "query": "", "project": "demo", "path": "src/store_search.py",
                }},
            })["result"]
            assert not r_hit["isError"] and "禁止顶层硬依赖 numpy" in r_hit["content"][0]["text"], r_hit

            # 目录前缀匹配
            r_dir = srv.dispatch({
                "jsonrpc": "2.0", "id": 12, "method": "tools/call",
                "params": {"name": "recall", "arguments": {
                    "query": "", "project": "demo", "path": "app_core/memory/port.py",
                }},
            })["result"]
            assert not r_dir["isError"] and "禁止顶层硬依赖 numpy" in r_dir["content"][0]["text"], r_dir

            # 孤儿项目名温和提示
            r_orp = srv.dispatch({
                "jsonrpc": "2.0", "id": 13, "method": "tools/call",
                "params": {"name": "remember", "arguments": {
                    "project": "typo-proj", "kind": "fact", "title": "测试", "content": "内容",
                }},
            })["result"]
            assert "未在工作区登记" in r_orp["content"][0]["text"], r_orp

    check("按文件路径/目录前缀零向量精准召回 + 未登记项目名提示", t_path_recall_and_orphan_hint)

    print("== 4. 轻量 Hook CLI status 输出 ==")

    def t_cli_status():
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "src" / "cli.py"), "status", "--worktree", str(DEMO_DIR), "--plain"],
            capture_output=True, text=True, encoding="utf-8", env=dict(os.environ), timeout=10,
        )
        assert proc.returncode == 0, proc.stderr
        assert "[workspace-memory:demo]" in proc.stdout, proc.stdout

        proc_j = subprocess.run(
            [sys.executable, "-B", str(ROOT / "src" / "cli.py"), "status", "--worktree", str(DEMO_DIR)],
            capture_output=True, text=True, encoding="utf-8", env=dict(os.environ), timeout=10,
        )
        assert proc_j.returncode == 0, proc_j.stderr
        payload = json.loads(proc_j.stdout)
        assert payload["ok"] is True and payload["project"] == "demo", payload

    check("cli.py status 支持 --plain 与 JSON 模式供外部 Hook 调用", t_cli_status)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 项失败'}")
    srv.close_logging()
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        scratch.cleanup()
