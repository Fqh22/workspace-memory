"""Regression tests covering all 32 verified findings from the 4-way Carbon High code audit."""
from __future__ import annotations

import http.client
import importlib
import json
import os
import socket
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import backup_ops  # noqa: E402
import bundle as bundle_mod  # noqa: E402
import card as card_mod  # noqa: E402
import cleanup as cleanup_mod  # noqa: E402
import envcfg  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import server as server_mod  # noqa: E402
import store_search  # noqa: E402
import transport_http  # noqa: E402
import wm_antigravity as ag  # noqa: E402
import wm_hooks  # noqa: E402
from engine.contracts import MemoryRecord  # noqa: E402
from store import Store  # noqa: E402


def _iso_env(tmp_path: Path, monkeypatch, lang: str = "en") -> tuple[Store, Path, Path, Path]:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ho_dir = tmp_path / "handoffs"
    data_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    ho_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "memory.db"
    for k, v in {
        "WORKSPACE_MEMORY_DATA": str(data_dir),
        "DSH_RAG_DATA": str(data_dir),
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_PROJECTS_ROOT": str(ws_dir),
        "DSH_RAG_PROJECTS_ROOT": str(ws_dir),
        "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(ho_dir),
        "DSH_RAG_HANDOFFS_ROOT": str(ho_dir),
        "WORKSPACE_MEMORY_EMBED": "off",
        "DSH_RAG_EMBED": "off",
        "WORKSPACE_MEMORY_LANG": lang,
        "DSH_RAG_LANG": lang,
    }.items():
        monkeypatch.setenv(k, v)
    importlib.reload(envcfg)
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    store = Store(db_path)
    hooks_db = db_path.with_name(db_path.name + ".hooks.sqlite3")
    monkeypatch.setattr(wm_hooks, "_state", lambda db_path=None, _p=hooks_db: _p)
    return store, ws_dir, ho_dir, db_path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_empty_db_drift_revive_and_disk_rollback(tmp_path: Path, monkeypatch):
    store, ws_dir, _, _ = _iso_env(tmp_path, monkeypatch)
    try:
        p = ws_dir / "repo"
        p.mkdir()
        ho = p / "HANDOFF.md"
        # 1) Empty DB + managed HANDOFF.md on disk must be flagged disk_drifted.
        ho.write_text(
            f"{projects_mod.HANDOFF_MARKER}\n{projects_mod.CHECKPOINT_MARKER}\n"
            f"# repo · Shared Handoff\n\nUpdated: 2026-12-01T00:00:00+08:00\n\n"
            f"## Baseline (stable)\nPy 3.12{projects_mod.CHECKPOINT_CARD_SEPARATOR}### Goal\nKeep me\n",
            encoding="utf-8",
        )
        assert store.publish_state("repo")["state"] == "disk_drifted"
        with pytest.raises(projects_mod.HandoffConflict) as ei:
            store.checkpoint_put("repo", {"doing": ["oops"]}, publication={})
        assert ei.value.code == "disk_drifted"

        # 2) Revive identical superseded checkpoint body instead of dropping SQLite write.
        ho.unlink()
        pub: dict[str, str] = {}
        mid1, _, _ = store.checkpoint_put("repo", {"goal": "Same goal", "next": ["step"]}, publication=pub)
        assert pub["status"] == "synced"
        store._supersede_active_checkpoints("repo", "2026-12-27T00:00:00+08:00")
        assert store.get_checkpoint("repo") is None
        _, rev = store.published_handoff("repo")
        mid2, _, _ = store.checkpoint_put("repo", {"goal": "Same goal", "next": ["step"]}, expected_revision=rev, publication=pub, realign=True)
        assert mid2 == mid1
        assert store.get_checkpoint("repo") is not None

        # 3) Disk rollback when SQLite write fails after HANDOFF.md was replaced.
        before = ho.read_bytes()
        _, cur_rev = store.published_handoff("repo")
        orig_put = store.put_handoff

        def boom(*args, **kwargs):
            raise RuntimeError("simulated sqlite failure")

        monkeypatch.setattr(store, "put_handoff", boom)
        with pytest.raises(RuntimeError, match="simulated sqlite failure"):
            store.checkpoint_put("repo", {"goal": "Should rollback"}, expected_revision=cur_rev, publication={})
        monkeypatch.setattr(store, "put_handoff", orig_put)
        assert ho.read_bytes() == before

        # 4) Draft revive after drop_draft with identical content.
        d1 = store.checkpoint_draft("repo", {"goal": "Draft A"}, source="test-draft")
        assert store.drop_draft("repo") == 1
        d2 = store.checkpoint_draft("repo", {"goal": "Draft A"}, source="test-draft")
        assert d2 == d1 and store.get_draft("repo") is not None
    finally:
        store.close()


def test_linked_worktree_register_migration_legacy_parts_and_card_parse(tmp_path: Path, monkeypatch):
    store, ws_dir, ho_dir, _ = _iso_env(tmp_path, monkeypatch)
    try:
        # Linked Git worktree inside project dir must NOT be rejected as nested repo.
        proj = ws_dir / "mainrepo"
        (proj / ".git" / "worktrees" / "wt1").mkdir(parents=True)
        wt_inside = proj / ".claude" / "worktrees" / "wt1"
        wt_inside.mkdir(parents=True)
        gd = proj / ".git" / "worktrees" / "wt1"
        (gd / "commondir").write_text("../..\n", encoding="utf-8")
        (wt_inside / ".git").write_text(f"gitdir: {gd}\n", encoding="utf-8")
        assert projects_mod.nested_git_root(wt_inside, proj) is None

        # Sibling linked worktree under PROJECTS_ROOT keeps its own dir name in project_from_cwd,
        # while resolve_project still allows pairing it with mainrepo.
        wt_sibling = ws_dir / "mainrepo-wt"
        wt_sibling.mkdir()
        (wt_sibling / ".git").write_text(f"gitdir: {gd}\n", encoding="utf-8")
        assert projects_mod.project_from_cwd(str(wt_sibling)) == "mainrepo-wt"
        assert projects_mod.resolve_project("mainrepo", str(wt_sibling))["status"] == "ok"

        # register_project migrates fallback card even when top-level dir already exists, and dedups case.
        (ho_dir / "foo.md").write_text("# fallback foo\n", encoding="utf-8")
        foo_dir = ws_dir / "foo"
        foo_dir.mkdir()
        projects_mod.REGISTRY_FILE.write_text(json.dumps({"FOO": "foo"}), encoding="utf-8")
        projects_mod.register_project("foo", "foo")
        assert (foo_dir / "HANDOFF.md").read_text(encoding="utf-8") == "# fallback foo\n"
        reg_keys = list(json.loads(projects_mod.REGISTRY_FILE.read_text(encoding="utf-8")).keys())
        assert reg_keys == ["foo"]

        # Legacy _LEGACY_STORE_NOTE header splits cleanly; broken baseline separator returns None.
        legacy = (
            f"{projects_mod.LEGACY_HANDOFF_MARKER}\n# repo · 共享交接\n\n"
            f"{projects_mod._LEGACY_STORE_NOTE}\n更新时间：2026-12-01\n\n### Goal\nOld ok\n"
        )
        assert projects_mod.checkpoint_handoff_parts(legacy) == ("", "### Goal\nOld ok")
        broken = (
            f"{projects_mod.HANDOFF_MARKER}\n{projects_mod.CHECKPOINT_MARKER}\n"
            "# r\n\nUpdated: 2026-12-01\n\n## Baseline (stable)\nBase\n\n---\n\none\n\n---\n\ntwo\n"
        )
        assert projects_mod.checkpoint_handoff_parts(broken) is None

        # Indented child bullets stay attached; preamble / #### headings flagged unrecognized.
        md = "### Done\n- Parent\n  - Child A\n  - Child B\n"
        parsed, unrec = card_mod.parse_card_checked(md)
        assert unrec == []
        assert parsed["done"] == ["Parent\n- Child A\n- Child B"]
        _, unrec2 = card_mod.parse_card_checked("Preamble line\n\n### Done\n- ok\n#### Note\n- sub\n")
        assert "(preamble text)" in unrec2 and "#### Note" in unrec2
    finally:
        store.close()


def test_snapshot_drift_sync_trim_and_server_disk_drifted(tmp_path: Path, monkeypatch):
    store, ws_dir, _, _ = _iso_env(tmp_path, monkeypatch)
    try:
        p = ws_dir / "proj"
        p.mkdir()
        (p / "app.py").write_text("x = 1\n", encoding="utf-8")
        store.checkpoint_put("proj", {"goal": "G1", "next": ["n1"]}, publication={})
        ho = p / "HANDOFF.md"
        edited = ho.read_text(encoding="utf-8").replace("G1", "G2")
        ho.write_text(edited, encoding="utf-8")

        # snapshot_handoff refuses drifted managed board.
        with pytest.raises(ValueError, match="drifted"):
            store.snapshot_handoff("proj")

        # sync_from_file does NOT mark aligned when list trimming dropped items.
        over = edited.replace("- n1", "\n".join(f"- item {i}" for i in range(8)))
        ho.write_text(over, encoding="utf-8")
        sres = store.sync_from_file("proj")
        assert sres["alignedDisk"] is False and sres["trimmed"]
        assert store.publish_state("proj")["state"] == "disk_drifted"

        # server.dispatch preserves code="disk_drifted" without misleading merge hint.
        log_dir = tmp_path / "data" / "logs"
        monkeypatch.setattr(server_mod, "_LOG_DIR", log_dir)
        monkeypatch.setattr(server_mod, "_LOG_FILE", log_dir / "mcp.log")
        monkeypatch.setattr(server_mod, "_ERROR_LOG_FILE", log_dir / "errors.log")
        server_mod._configure_logging()
        monkeypatch.setattr(server_mod, "store", store)
        resp = server_mod.dispatch({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "checkpoint_put", "arguments": {"project": "proj", "doing": ["x"], "expected_revision": sres["revision"]}},
        })
        sc = resp["result"]["structuredContent"]
        assert sc["code"] == "disk_drifted"
        assert "Merge hint:" not in resp["result"]["content"][0]["text"]
    finally:
        server_mod.close_logging()
        store.close()


def test_corrupt_db_cli_restore_unc_uri_and_bundle_fixes(tmp_path: Path, monkeypatch):
    store, ws_dir, _, db_path = _iso_env(tmp_path, monkeypatch)
    try:
        p = ws_dir / "bproj"
        p.mkdir()
        (p / "f.py").write_text("v=1\n", encoding="utf-8")
        store.remember("bproj", "decision", "Keep", "Important")
        home_str = str(Path.home())
        store.checkpoint_put("bproj", {"baseline": f"Home {home_str}", "goal": "Redacted"}, publication={})
        store.save_publish_snapshot("bproj", include_checkpoint_meta=True)
        bak_dir = tmp_path / "snaps"
        bak = backup_ops.backup_workspace_data(store, dest_dir=bak_dir, keep=2)
        assert Path(bak["path"]).is_dir()

        # Mirror failure with allow_mirror_failure=True preserves primary snapshot.
        bad_mirror = tmp_path / "not-a-dir"
        bad_mirror.write_text("blocker", encoding="utf-8")
        bak2 = backup_ops.backup_workspace_data(store, dest_dir=bak_dir, keep=2, mirror_dir=bad_mirror, allow_mirror_failure=True)
        assert bak2["ok"] is False and bak2["primaryOk"] is True and bak2["mirrorOk"] is False

        # UNC URI helper produces four slashes.
        class _FakeUnc:
            def resolve(self):
                return self

            def as_uri(self):
                return "file://nas/share/memory.db"

        assert backup_ops._sqlite_ro_uri(_FakeUnc()) == "file:////nas/share/memory.db?mode=ro"

        # Bundle export redacts and updates handoff/snapshot revision together.
        out_bundle = tmp_path / "b.json"
        bundle_mod.export_project(store, "bproj", out_bundle, redact=True)
        bdata = json.loads(out_bundle.read_text(encoding="utf-8"))
        import hashlib
        exp_rev = hashlib.sha256(bdata["handoff"]["markdown"].encode("utf-8")).hexdigest()
        assert bdata["handoff"]["revision"] == exp_rev
        assert any(s["revision"] == exp_rev for s in bdata["snapshots"])

        # Bilingual _handoff_matches_checkpoint works across zh/en.
        cp_meta = store.get_checkpoint("bproj").meta
        zh_md = (p / "HANDOFF.md").read_text(encoding="utf-8")
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "zh")
        monkeypatch.setenv("DSH_RAG_LANG", "zh")
        assert bundle_mod._handoff_matches_checkpoint("bproj", zh_md, cp_meta) is True
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "en")
        monkeypatch.setenv("DSH_RAG_LANG", "en")

        # write_handoff=False protects differing active checkpoint.
        other_b = tmp_path / "other.json"
        bdata["checkpoint"]["goal"] = "Different goal"
        other_b.write_text(json.dumps(bdata), encoding="utf-8")
        with pytest.raises(projects_mod.HandoffConflict):
            bundle_mod.import_project(store, other_b, target_project="bproj", write_handoff=False)
    finally:
        store.close()

    # Corrupt live DB header completely and prove cli.py backup-restore --apply recovers it!
    db_path.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE" * 10)
    extra_reg = db_path.parent / "project-registry.json"
    extra_reg.write_text('{"ghost":"x"}', encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_DATA": str(db_path.parent),
        "DSH_RAG_DATA": str(db_path.parent),
    })
    proc = subprocess.run(
        [sys.executable, "-B", str(SRC / "cli.py"), "backup-restore", "--snapshot", bak["path"], "--apply"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    res = json.loads(proc.stdout)
    assert res["ok"] is True and res["replacedRaw"] is True
    assert "project-registry.json" in res["removedMeta"]
    s2 = Store(db_path)
    try:
        assert any(m.title == "Keep" for m in s2.recent("bproj", 10))
    finally:
        s2.close()


def test_search_cleanup_ledger_and_hooks_fixes(tmp_path: Path, monkeypatch):
    store, ws_dir, _, _ = _iso_env(tmp_path, monkeypatch)
    try:
        # 1) Naive ISO & Z suffix timestamps never crash _rerank or cleanup._age_days.
        mid_naive, _ = store.remember("p", "changelog", "Old naive", "x", ts="2025-01-01T10:00:00")
        m_naive = store.get_memory(mid_naive)
        m_naive.score = 1.0
        assert store._rerank([m_naive], limit=5, diversify=False)[0].score < 1.0
        assert (cleanup_mod._age_days("2025-01-01T00:00:00Z") or 0) > 100

        # 2) Literal Next.js bracket route directory matches descendants & resists false stale-path.
        assert store_search.path_score(["app/users/[id]"], "app/users/[id]/page.tsx") > 0

        # 3) scope="workspace" via MCP handler lands in workspace namespace and matches sibling project.
        handlers = mcp_tools.make_handlers(
            get_store=lambda: store,
            get_runtime=lambda: {"db_path": store.db_path, "transport": "stdio"},
            log_fn=lambda _m: None,
        )
        handlers["remember"]({
            "project": "app-a", "kind": "pitfall", "title": "WS Rule", "content": "Watch CRLF",
            "paths": ["**/*.py"], "scope": "workspace",
        })
        hits_b = store.recall("", project="app-b", path="main.py", include_workspace=True, record_usage=False)
        assert any(h.title == "WS Rule" for h in hits_b)

        # 4) draft-expired uses updated_at, not stale created_at.
        fresh_upd = datetime.now().astimezone().isoformat(timespec="seconds")
        old_cre = (datetime.now().astimezone() - timedelta(days=20)).isoformat(timespec="seconds")

        class _Repo:
            def scan(self, *, kinds=None, status="active", namespace=None):
                if kinds == ["checkpoint"] and status == "draft":
                    return [MemoryRecord(1, "p", "checkpoint", "d", "x", "draft", old_cre, fresh_upd)]
                return []

        assert cleanup_mod.plan(repo=_Repo())["candidates"] == []

        # 5) Ledger counts expired across ALL active heads before limit truncation & prioritizes expired.
        old_exp, _ = store.remember("ld", "decision", "Expired Old", "e", meta={"expires_at": "2025-01-01"})
        for i in range(12):
            store.remember("ld", "decision", f"Revisit {i}", "r", meta={"revisit_when": "later"})
        led = ledger_mod.decision_ledger(store, "ld", only_revisit=True, limit=3)
        assert led["expiredCount"] == 1
        assert led["items"][0]["id"] == old_exp
        brief = ledger_mod.reopen_brief(store, "ld")
        assert "Expired Old" in brief["text"] and "Recent decisions & pitfalls" in brief["text"]

        # 6) _stop_draft refuses file-only managed board without active checkpoint.
        fo_dir = ws_dir / "fileonly"
        fo_dir.mkdir()
        (fo_dir / "HANDOFF.md").write_text(
            f"{projects_mod.HANDOFF_MARKER}\n{projects_mod.FILE_ONLY_MARKER}\n# fileonly\n\nBody\n",
            encoding="utf-8",
        )
        assert wm_hooks._stop_draft(store, "fileonly", fo_dir, "claude", "s1") is False

        # 7) Empty pack SessionStart returns "" on remote helper.
        assert ag._pack_is_empty("# Project Context Pack · x\n(No handoff yet for this project.)\n") is True
    finally:
        store.close()


def test_transport_http_asgi_and_stdlib_security_parity():
    dispatched: list[dict] = []

    def _dispatch(req):
        dispatched.append(req)
        if req.get("method") == "initialize":
            ver = (req.get("params") or {}).get("protocolVersion") or "2025-06-18"
            return {"jsonrpc": "2.0", "id": req.get("id"), "result": {"protocolVersion": ver}}
        return {"jsonrpc": "2.0", "id": req.get("id"), "result": {"ok": True}}

    # Sanitizer strips CRLF / non-ASCII injection.
    assert transport_http.sanitize_protocol_version("2025-06-18\r\nX-Evil: 1") == "2025-06-18"
    assert transport_http.sanitize_protocol_version("中文") == "2025-06-18"

    # Stdlib server tests: HEAD 405, [] 400, batch init mints session, 404 closes, truncated body 400.
    port = _free_port()
    srv_box: list[object] = []

    def _run():
        class _CapSrv(transport_http.LocalThreadingHTTPServer):
            def __init__(self, addr, handler):
                super().__init__(addr, handler)
                srv_box.append(self)

        transport_http.serve_http(
            "127.0.0.1", port, dispatch_fn=_dispatch,
            health_fn=lambda: {"ok": True}, log_fn=lambda _m: None,
            server_class=_CapSrv,
        )

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    for _ in range(40):
        if srv_box:
            break
        threading.Event().wait(0.05)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("HEAD", "/mcp")
        r = conn.getresponse()
        r.read()
        assert r.status == 405
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/mcp", body=b"[]", headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        assert r.status == 400
        conn.close()

        # CRLF in protocolVersion must not inject X-Injected header.
        bad_init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18\r\nX-Injected: yes"}})
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/mcp", body=bad_init, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        assert r.status == 200 and r.getheader("X-Injected") is None
        conn.close()

        # Batch init mints Mcp-Session-Id; dead sid + non-init batch returns 404.
        batch = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/mcp", body=batch, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        assert r.status == 200 and r.getheader("Mcp-Session-Id")
        conn.close()

        mixed = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "initialize"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/mcp", body=mixed, headers={"Content-Type": "application/json", "Mcp-Session-Id": "dead"})
        r = conn.getresponse()
        r.read()
        assert r.status == 404
        conn.close()

        # 404 POST closes keep-alive connection.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/unknown", body=b"{}", headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        assert r.status == 404 and (r.getheader("Connection") or "").lower() == "close"
        conn.close()

        # Truncated body returns 400.
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 200\r\n\r\n{}")
        s.shutdown(socket.SHUT_WR)
        raw_resp = s.recv(4096).decode("utf-8", "replace")
        s.close()
        assert " 400 " in raw_resp.splitlines()[0]
    finally:
        if srv_box:
            srv_box[0].shutdown()
            srv_box[0].server_close()

    # ASGI server test: HEAD /mcp must return 405 and NEVER invoke dispatch_fn.
    import uvicorn
    dispatched.clear()
    aport = _free_port()
    app = transport_http.build_asgi_app("127.0.0.1", dispatch_fn=_dispatch, health_fn=lambda: {"ok": True}, log_fn=lambda _m: None)
    cfg = uvicorn.Config(app, host="127.0.0.1", port=aport, log_level="critical", access_log=False)
    us = uvicorn.Server(cfg)
    ut = threading.Thread(target=us.run, daemon=True)
    ut.start()
    for _ in range(40):
        if us.started:
            break
        threading.Event().wait(0.05)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", aport, timeout=5)
        conn.request("HEAD", "/mcp", headers={"Content-Type": "text/plain"})
        r = conn.getresponse()
        r.read()
        assert r.status == 405
        assert dispatched == []
        conn.close()
    finally:
        us.should_exit = True
        ut.join(timeout=5)
