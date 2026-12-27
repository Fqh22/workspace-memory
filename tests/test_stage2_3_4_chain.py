"""Stage 2, 3, and 4 chain tests: trimming, two lamps, preview, interruption clues, workspace rules, hooks."""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CLI = SRC / "cli.py"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import card as card_mod  # noqa: E402
import embed as embed_mod  # noqa: E402
import freshness as freshness_mod  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import wm_hooks  # noqa: E402
from store import Store  # noqa: E402


def _setup_env(tmp_path: Path, monkeypatch, *, lang: str = "en") -> tuple[dict[str, str], Path, Path, Path]:
    home = tmp_path / "home"
    data = tmp_path / "data"
    ws = tmp_path / "ws"
    ho = tmp_path / "handoffs"
    for d in (home, data, ws, ho):
        d.mkdir(parents=True, exist_ok=True)
    db_path = data / "chain.db"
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
    import store as store_mod

    store_mod.DB_PATH = db_path
    wm_hooks.DB_PATH = db_path
    monkeypatch.setattr(
        wm_hooks, "_state", lambda p=None: (p or db_path).with_name((p or db_path).name + ".hooks.sqlite3")
    )
    monkeypatch.setattr(wm_hooks, "Store", lambda: Store(db_path))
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
            "src_digest": "stage234",
            "started_at": "now",
            "db_path": str(store.db_path),
            "transport": "http",
        },
        log_fn=lambda _: None,
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("# repo\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "init")


def test_heading_agnostic_trimming_zh_en_and_exploratory(tmp_path: Path, monkeypatch):
    _setup_env(tmp_path, monkeypatch, lang="zh")
    long_hist = "\n".join(f"- 历史过程记录第 {i} 行，包含大量背景说明与调试细节。" for i in range(120))
    manual_zh = (
        f"# 栀子青草\n\n## 背景过程\n{long_hist}\n\n"
        "## 当前状态（2026-12-06 · 暂停推进）\n项目已明确暂停，等待美术风格重新定调。\n\n"
        "## 下一步\n重启前先核对参考图授权与渲染成本。"
    )
    pack_zh = card_mod.build_pack("gardenia", card=manual_zh, checkpoint=None, facts=[], budget_tokens=450)
    assert "项目已明确暂停" in pack_zh["text"]
    assert "重启前先核对参考图授权" in pack_zh["text"]

    manual_en = (
        f"# Workspace Memory\n\n## History\n{long_hist}\n\n"
        "## Current State\nFrozen on 1.5.x during reliability hardening.\n\n"
        "## Next\nVerify daily usage before any release bump."
    )
    pack_en = card_mod.build_pack("wm", card=manual_en, checkpoint=None, facts=[], budget_tokens=450)
    assert "Frozen on 1.5.x" in pack_en["text"]
    assert "Verify daily usage" in pack_en["text"]

    exploratory = (
        f"# Research Note\n\n## 讨论流水\n{long_hist}\n\n"
        "## 核心问题\n如何避免跨客户端交接静默丢状态。\n\n"
        "## 未决事项\n探索型思考需要哪种最小定格格式。"
    )
    pack_exp = card_mod.build_pack("research", card=exploratory, checkpoint=None, facts=[], budget_tokens=450)
    assert "如何避免跨客户端交接静默丢状态" in pack_exp["text"]
    assert "探索型思考需要哪种最小定格格式" in pack_exp["text"]


def test_two_lamps_nongit_tracked_interruption_and_preview(tmp_path: Path, monkeypatch):
    env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    nogit = ws / "plain-proj"
    deep = nogit / "src" / "inner"
    deep.mkdir(parents=True)
    target = deep / "spec.txt"
    target.write_text("v1\n", encoding="utf-8")

    # 1. Non-Git deep tracked_files detection + honest partial scope
    snap = freshness_mod.capture_snapshot(nogit, tracked_files=["src/inner/spec.txt"])
    assert snap["kind"] == "fs" and snap["partial"] is True
    f_ok = freshness_mod.evaluate_freshness(snap, nogit, tracked_files=["src/inner/spec.txt"])
    assert f_ok["state"] == "fresh" and "checked scope" in f_ok["reason"]
    target.write_text("v2-modified\n", encoding="utf-8")
    f_chg = freshness_mod.evaluate_freshness(snap, nogit, tracked_files=["src/inner/spec.txt"])
    assert f_chg["state"] == "unknown" and "src/inner/spec.txt" in f_chg["changed_files"]

    # 2. Two Lamps + draft/expiring parity + interruption clues + CLI preview
    git_proj = ws / "lamp-proj"
    _init_repo(git_proj)
    store = Store(db_path)
    try:
        handlers = _make_handlers(store)
        handlers["checkpoint_put"]({
            "project": "lamp-proj",
            "goal": "Lamp check",
            "next": ["Finish preview"],
            "worktree": str(git_proj),
        })
        assert store.publish_state("lamp-proj")["state"] == "synced"

        # Add expired unreleased claim + dirty file -> interruption clue surfaces
        expired_iso = (datetime.now(timezone.utc).astimezone() - timedelta(minutes=30)).isoformat(timespec="seconds")
        cl = store.claim_work("lamp-proj", "codex", "Refactor parser", files=["parser.py"], ttl_minutes=60)
        with store._lock:
            store._conn.execute("UPDATE work_claims SET expires_at=? WHERE claim_id=?", (expired_iso, cl["claim_id"]))
            store._conn.commit()
        (git_proj / "parser.py").write_text("x = 1\n", encoding="utf-8")

        # Pending draft + expiring rule
        store.checkpoint_draft("lamp-proj", {"goal": "Draft follow-up"})
        past_date = (datetime.now().astimezone().date() - timedelta(days=2)).isoformat()
        store.remember("lamp-proj", "decision", "Temp workaround", "Old API", meta={"expires_at": past_date})

        pack_txt = handlers["handoff_pack"]({"project": "lamp-proj", "worktree": str(git_proj)})["content"][0]["text"]
        assert "Unpublished draft available" in pack_txt
        assert "Possible interrupted work" in pack_txt and "Refactor parser" in pack_txt

        ctx_txt = wm_hooks.context(store, "lamp-proj", git_proj)
        assert "Review/expiry reminder" in ctx_txt
        assert "Possible interrupted work" in ctx_txt

        # External edit -> Lamp 1 shows disk_drifted
        ho_path = git_proj / "HANDOFF.md"
        ho_path.write_text(ho_path.read_text(encoding="utf-8") + "\nHand edited.\n", encoding="utf-8")
        assert store.publish_state("lamp-proj")["state"] == "disk_drifted"

        # Manual unpublished Lamp 1
        manual_p = ws / "manual-lamp"
        manual_p.mkdir(parents=True)
        (manual_p / "HANDOFF.md").write_text("# Manual\nHuman notes.\n", encoding="utf-8")
        store.checkpoint_put("manual-lamp", {"goal": "DB only"}, render_handoff=True, reembed=False)
        assert store.publish_state("manual-lamp")["state"] == "manual_unpublished"

        # CLI preview (JSON and --plain)
        pv_proc = subprocess.run(
            [sys.executable, "-B", str(CLI), "preview", "--project", "lamp-proj", "--budget", "600"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
        )
        pv = json.loads(pv_proc.stdout)
        assert pv["ok"] is True and pv["publishState"]["state"] == "disk_drifted"
        assert pv["modelAdoption"] == "unknown"
        assert pv["expiredClaims"] and pv["expiredClaims"][0]["focus"] == "Refactor parser"

        pv_plain = subprocess.run(
            [sys.executable, "-B", str(CLI), "preview", "--project", "lamp-proj", "--plain"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
        )
        assert "Publish status:" in pv_plain.stdout and "Entrypoint coverage" in pv_plain.stdout
    finally:
        store.close()


def test_workspace_rules_honest_use_count_expiry_revisit_and_pub_stats(tmp_path: Path, monkeypatch):
    _env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    demo = ws / "demoapp"
    other = ws / "otherapp"
    demo.mkdir(parents=True)
    other.mkdir(parents=True)
    (demo / "main.py").write_text("print(1)\n", encoding="utf-8")
    (other / "main.py").write_text("print(2)\n", encoding="utf-8")

    store = Store(db_path)
    try:
        handlers = _make_handlers(store)
        past_date = (datetime.now().astimezone().date() - timedelta(days=3)).isoformat()

        # Workspace-scoped rule bound to demoapp/main.py + expired workspace guardrail for **/*.py
        r_ws = handlers["remember"]({
            "project": "工作区",
            "kind": "pitfall",
            "title": "Demo main rule",
            "content": "Watch PowerShell quoting",
            "paths": ["demoapp/main.py"],
            "scope": "workspace",
        })
        assert r_ws["isError"] is False
        r_guard = handlers["remember"]({
            "project": "工作区",
            "kind": "decision",
            "title": "Global Python guardrail",
            "content": "Close SQLite handles on Windows",
            "paths": ["**/*.py"],
            "scope": "workspace",
            "priority": "guardrail",
            "expires_at": past_date,
            "revisit_when": "When dropping Windows support",
        })
        assert r_guard["isError"] is False

        # Recall with revisit_when and expired flag
        rec = handlers["recall"]({"project": "工作区", "query": "SQLite"})["content"][0]["text"]
        assert "(expired)" in rec
        assert "revisit: When dropping Windows support" in rec

        # Workspace rule scoped to demoapp/main.py hits in demoapp, NOT in otherapp
        hits_demo = store.recall(
            "", project="demoapp", path="main.py", limit=3, record_usage=False,
            include_workspace=True, workspace_path="demoapp/main.py",
        )
        demo_titles = [h.title for h in hits_demo]
        assert "Demo main rule" in demo_titles and "Global Python guardrail" in demo_titles
        assert hits_demo[0].title == "Global Python guardrail"  # Guardrail prioritized

        hits_other = store.recall(
            "", project="otherapp", path="main.py", limit=3, record_usage=False,
            include_workspace=True, workspace_path="otherapp/main.py",
        )
        other_titles = [h.title for h in hits_other]
        assert "Demo main rule" not in other_titles
        assert "Global Python guardrail" in other_titles

        # Honest use_count: 2 identical Claude edits -> 1 delivered, 1 suppressed -> use_count increments by 1!
        monkeypatch.setattr(wm_hooks, "Store", lambda: Store(db_path))
        guard_id = store.recall("SQLite", project="工作区", record_usage=False)[0].id
        before_cnt = store.get_memory(guard_id).use_count
        ev = {
            "hook_event_name": "PreToolUse",
            "cwd": str(demo),
            "session_id": "s-honest",
            "tool_name": "Edit",
            "tool_input": {"file_path": "main.py"},
        }
        out1 = wm_hooks.hook_output(ev, client="claude")
        out2 = wm_hooks.hook_output(ev, client="claude")
        ctx1 = out1["hookSpecificOutput"]["additionalContext"]
        assert "Global Python guardrail" in ctx1
        assert f"[expired {past_date}; verify]" in ctx1
        assert out2 == {}
        after_cnt = store.get_memory(guard_id).use_count
        assert after_cnt == before_cnt + 1

        # Honest publication_stats includes manual & failed
        wm_hooks.record_publication(db_path, "demoapp", "synced", False)
        wm_hooks.record_publication(db_path, "demoapp", "manual", False)
        wm_hooks.record_publication(db_path, "demoapp", "failed", False)
        wm_hooks.record_publication(db_path, "demoapp", "conflict", False)
        st = wm_hooks.publication_stats("demoapp")
        assert st == {"synced": 1, "merged": 0, "conflicts": 1, "manual": 1, "failed": 1}
    finally:
        store.close()


def test_http_stop_autodraft_when_store_id_matches(tmp_path: Path, monkeypatch):
    _env, db_path, ws, _ho = _setup_env(tmp_path, monkeypatch, lang="en")
    proj = ws / "http-stop-proj"
    _init_repo(proj)
    store = Store(db_path)
    try:
        sid = store.store_id()
        store.checkpoint_put("http-stop-proj", {"goal": "Initial", "next": ["Keep going"]}, render_handoff=True, reembed=False)
        store.save_publish_snapshot("http-stop-proj", actor="tester", include_checkpoint_meta=True)
        (proj / "work.py").write_text("x = 42\n", encoding="utf-8")

        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = json.dumps({"ok": True, "store_id": sid}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            # Point Antigravity global config to our ephemeral loopback HTTP server
            ag_cfg = tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
            ag_cfg.parent.mkdir(parents=True, exist_ok=True)
            ag_cfg.write_text(
                json.dumps({"mcpServers": {"workspace-memory": {"url": f"http://127.0.0.1:{port}/mcp"}}}),
                encoding="utf-8",
            )
            monkeypatch.setattr(wm_hooks, "Store", lambda: Store(db_path))
            wm_hooks.hook_output(
                {"cwd": str(proj), "conversationId": "conv-stop", "hookEventName": "Stop"},
                client="antigravity",
            )
            time.sleep(0.05)
            draft = store.get_draft("http-stop-proj")
            assert draft is not None
            assert "work.py" in draft.content
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        store.close()
