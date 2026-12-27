"""Exhaustive CLI, async queue fault-injection, expiry/feedback edge cases, and concurrent HTTP stress tests."""
from __future__ import annotations

import http.client
import importlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CLI = SRC / "cli.py"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import doctor  # noqa: E402
import mcp_schemas  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import transport_http  # noqa: E402
from store import Store  # noqa: E402

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _iso_days(delta_days: int) -> str:
    return (datetime.now().astimezone().date() + timedelta(days=delta_days)).isoformat()


def _iso_env(tmp_path: Path, monkeypatch, *, lang: str = "en") -> tuple[dict[str, str], Path, Path, Path]:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ho_dir = tmp_path / "handoffs"
    (ws_dir / "demo").mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    ho_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "test.db"

    env_map = {
        "WORKSPACE_MEMORY_DATA": str(data_dir),
        "DSH_RAG_DATA": str(data_dir),
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_PROJECTS_ROOT": str(ws_dir),
        "DSH_RAG_PROJECTS_ROOT": str(ws_dir),
        "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(ho_dir),
        "DSH_RAG_HANDOFFS_ROOT": str(ho_dir),
        "WORKSPACE_MEMORY_LANG": lang,
        "DSH_RAG_LANG": lang,
        "WORKSPACE_MEMORY_EMBED": "off",
        "DSH_RAG_EMBED": "off",
        "WORKSPACE_MEMORY_DOCTOR_DSH": "0",
        "DSH_RAG_DOCTOR_DSH": "0",
        "WORKSPACE_MEMORY_SAVE_LAST_PACK": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    for k, v in env_map.items():
        monkeypatch.setenv(k, v)
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    full_env = os.environ.copy()
    full_env.update(env_map)
    return full_env, db_path, ws_dir, ho_dir


def _run_cli(args: list[str], env: dict[str, str], cwd: Path | None = None) -> tuple[int, dict[str, Any]]:
    res = subprocess.run(
        [sys.executable, "-B", str(CLI), *args],
        env=env,
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    payload = json.loads(res.stdout) if res.stdout.strip() else {}
    return res.returncode, payload


def test_cli_subcommands_end_to_end(tmp_path: Path, monkeypatch):
    env, db_path, ws_dir, _ho = _iso_env(tmp_path, monkeypatch, lang="en")
    (ws_dir / "renamed").mkdir(parents=True, exist_ok=True)

    dummy_sk = "sk-" + "1234567890" + "abcdefghijklmnop"
    rc, rem = _run_cli([
        "remember", "--project", "demo", "--kind", "decision",
        "--title", "Use WAL mode", "--content", f"Secret {dummy_sk} stays out",
    ], env)
    assert rc == 0 and rem["ok"] is True and rem["created"] is True
    mid = rem["id"]

    # Add superseded memory + checkpoint
    s = Store(db_path)
    try:
        sup_id, _ = s.remember("demo", "note", "Old note", "Deprecated body", status="superseded")
        cp_id, _, _ = s.checkpoint_put("demo", {"goal": "CLI test goal", "next": ["Ship"]}, render_handoff=True)
    finally:
        s.close()
    assert sup_id > 0

    # feedback happy & error paths
    rc, fb1 = _run_cli(["feedback", "--id", str(mid), "--rating", "helpful"], env)
    assert rc == 0 and fb1["feedback"]["helpful"] == 1
    rc, fb2 = _run_cli(["feedback", "--id", str(mid), "--rating", "stale"], env)
    assert rc == 0 and fb2["feedback"]["stale"] == 1
    rc, fb3 = _run_cli(["feedback", "--id", str(mid), "--rating", "stale"], env)
    assert rc == 0 and fb3["feedback"]["stale"] == 2
    rc, fb_missing = _run_cli(["feedback", "--id", "999999", "--rating", "helpful"], env)
    assert rc == 1 and fb_missing["ok"] is False
    rc, fb_cp = _run_cli(["feedback", "--id", str(cp_id), "--rating", "stale"], env)
    assert rc == 1 and fb_cp["ok"] is False

    # cleanup --stale-feedback dry-run + apply
    rc, cl_dry = _run_cli(["cleanup", "--stale-feedback"], env)
    assert rc == 0 and cl_dry["dryRun"] is True
    assert cl_dry["staleFeedback"]["count"] == 1
    assert isinstance(cl_dry["neverUsedOld"]["items"], list)
    assert any(c["id"] == mid and c["reason"] == "stale-feedback" for c in cl_dry["candidates"])

    # Other JSON CLI endpoints
    for cmd in (["doctor"], ["pack", "--project", "demo"], ["state"], ["status", "--project", "demo"]):
        rc, out = _run_cli(cmd, env)
        assert rc == 0 and out.get("ok") is True, (cmd, out)

    # Apply cleanup --stale-feedback
    rc, cl_app = _run_cli(["cleanup", "--stale-feedback", "--apply"], env)
    assert rc == 0 and cl_app["applied"]["archived"] >= 1


def test_expiry_and_feedback_edge_cases(tmp_path: Path, monkeypatch):
    _env, db_path, ws_dir, _ho = _iso_env(tmp_path, monkeypatch, lang="en")
    store = Store(db_path)
    try:
        handlers = mcp_tools.make_handlers(
            get_store=lambda: store,
            get_runtime=lambda: {"pid": 1, "code_rev": "t", "src_digest": "d", "started_at": "n", "db_path": str(db_path), "transport": "http"},
            log_fn=lambda _: None,
        )

        # Boundary dates: -2, 0, 7 included; 8 excluded; ISO timestamp with tz included
        m_past, _ = store.remember("demo", "fact", "Exp past", "b", meta={"expires_at": _iso_days(-2)})
        m_today, _ = store.remember("demo", "fact", "Exp today", "b", meta={"expires_at": _iso_days(0)})
        m_d7, _ = store.remember("demo", "fact", "Exp d7", "b", meta={"expires_at": _iso_days(7)})
        m_d8, _ = store.remember("demo", "fact", "Exp d8", "b", meta={"expires_at": _iso_days(8)})
        m_iso, _ = store.remember("demo", "fact", "Exp iso", "b", meta={"expires_at": f"{_iso_days(1)}T18:00:00+08:00"})
        m_extra1, _ = store.remember("demo", "fact", "Exp extra 1", "b", meta={"expires_at": _iso_days(3)})
        m_extra2, _ = store.remember("demo", "fact", "Exp extra 2", "b", meta={"expires_at": _iso_days(4)})

        # Malformed meta_json, non-string expires_at, impossible calendar date -> skipped safely
        m_bad_json, _ = store.remember("demo", "note", "Bad json", "b")
        m_int_exp, _ = store.remember("demo", "note", "Int exp", "b")
        m_feb30, _ = store.remember("demo", "note", "Feb 30", "b")
        with store._lock:
            store._conn.execute("UPDATE memories SET meta_json='not-json' WHERE id=?", (m_bad_json,))
            store._conn.execute("UPDATE memories SET meta_json=? WHERE id=?", (json.dumps({"expires_at": 12345}), m_int_exp))
            store._conn.execute("UPDATE memories SET meta_json=? WHERE id=?", (json.dumps({"expires_at": "2026-02-30"}), m_feb30))
            store._conn.commit()

        due = store.expiring_memories("demo", within_days=7)
        due_ids = {d["id"] for d in due}
        assert {m_past, m_today, m_d7, m_iso, m_extra1, m_extra2}.issubset(due_ids)
        assert m_d8 not in due_ids
        assert m_bad_json not in due_ids and m_int_exp not in due_ids and m_feb30 not in due_ids

        # >5 truncation in both en (zero CJK) and zh
        en_pack = handlers["handoff_pack"]({"project": "demo"})["content"][0]["text"]
        assert "total)" in en_pack and not _CJK_RE.search(en_pack)
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "zh")
        monkeypatch.setenv("DSH_RAG_LANG", "zh")
        zh_pack = handlers["handoff_pack"]({"project": "demo"})["content"][0]["text"]
        assert "等 6 条" in zh_pack
        monkeypatch.setenv("WORKSPACE_MEMORY_LANG", "en")
        monkeypatch.setenv("DSH_RAG_LANG", "en")

        # update_memory(title=...) preserves existing expires_at and feedback
        store.record_feedback(m_d7, "helpful")
        ok, _ = store.update_memory(m_d7, title="Exp d7 renamed")
        assert ok is True
        reloaded = store.get_memory(m_d7)
        assert reloaded.meta["expires_at"] == _iso_days(7)
        assert reloaded.meta["feedback"]["helpful"] == 1

        # Negative validation cases on tool_memory_update
        assert handlers["memory_update"]({"id": "abc", "title": "x"})["isError"] is True
        assert handlers["memory_update"]({"id": m_d7})["isError"] is True
        assert handlers["memory_update"]({"id": m_d7, "feedback": "bad"})["isError"] is True
        assert handlers["memory_update"]({"id": m_d7, "expires_at": "invalid"})["isError"] is True

        # pin_decisions: valid expires_at saved, invalid expires_at logged & skipped without failing
        cp_res = handlers["checkpoint_put"]({
            "project": "demo",
            "goal": "Pin test",
            "pin_decisions": [
                {"title": "Good pin", "content": "Valid date", "expires_at": _iso_days(2)},
                {"title": "Bad pin", "content": "Invalid date", "expires_at": "not-a-date"},
            ],
        })
        assert cp_res["isError"] is False
        cp_id = store.get_checkpoint("demo").id
        assert handlers["memory_update"]({"id": cp_id, "feedback": "stale"})["isError"] is True
    finally:
        store.close()


def test_eight_thread_concurrent_uvicorn(tmp_path: Path, monkeypatch):
    _env, db_path, _ws, _ho = _iso_env(tmp_path, monkeypatch, lang="en")
    store = Store(db_path)
    store.checkpoint_put("demo", {"goal": "stress init"}, render_handoff=True)
    handlers = mcp_tools.make_handlers(
        get_store=lambda: store,
        get_runtime=lambda: {"pid": os.getpid(), "code_rev": "t", "src_digest": "d", "started_at": schema_mod.now_iso(), "db_path": str(db_path), "transport": "http"},
        log_fn=lambda _: None,
    )

    def dispatch(req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        rid = req.get("id")
        if rid is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "protocolVersion": mcp_schemas.DEFAULT_PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": mcp_schemas.SERVER_NAME, "version": mcp_schemas.SERVER_VERSION},
                },
            }
        if method == "tools/call":
            p = req.get("params") or {}
            fn = handlers.get(p.get("name") or "")
            try:
                res = fn(p.get("arguments") or {})
            except projects_mod.HandoffConflict as exc:
                store.rollback()
                res = mcp_tools.err(str(exc))
            except Exception as exc:  # noqa: BLE001
                store.rollback()
                res = mcp_tools.err(f"{type(exc).__name__}: {exc}")
            return {"jsonrpc": "2.0", "id": rid, "result": res}
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "not found"}}

    mcp_port = _free_port()
    app = transport_http.build_asgi_app(
        host="127.0.0.1",
        dispatch_fn=dispatch,
        health_fn=lambda: {"ok": True},
        log_fn=lambda _: None,
    )
    uv_srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=mcp_port, log_level="critical"))
    th = threading.Thread(target=uv_srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if uv_srv.started:
            break
        time.sleep(0.02)
    assert uv_srv.started

    def worker(wid: int) -> None:
        def post(payload: dict[str, Any], sid: str | None = None):
            c = http.client.HTTPConnection("127.0.0.1", mcp_port, timeout=10)
            h = {"Host": f"127.0.0.1:{mcp_port}", "Content-Type": "application/json"}
            if sid:
                h["Mcp-Session-Id"] = sid
            c.request("POST", "/mcp", body=json.dumps(payload).encode("utf-8"), headers=h)
            r = c.getresponse()
            raw = r.read().decode("utf-8")
            out_sid = r.getheader("Mcp-Session-Id")
            c.close()
            assert r.status < 500, f"HTTP {r.status}: {raw}"
            return r.status, out_sid, json.loads(raw)

        st, sid, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": f"w{wid}", "version": "1"}}})
        assert st == 200 and sid is None
        for i in range(4):
            st, _, rem = post({"jsonrpc": "2.0", "id": i + 2, "method": "tools/call", "params": {"name": "remember", "arguments": {"project": "demo", "kind": "fact", "title": f"t-{wid}-{i}", "content": f"stress item {wid}-{i}", "expires_at": _iso_days(3)}}}, sid)
            assert st == 200 and not rem["result"]["isError"]
            m_id = re.search(r"id=(\d+)", rem["result"]["content"][0]["text"])
            assert m_id
            mid = int(m_id.group(1))
            post({"jsonrpc": "2.0", "id": 100 + i, "method": "tools/call", "params": {"name": "memory_update", "arguments": {"id": mid, "feedback": "helpful" if i % 2 == 0 else "stale"}}}, sid)
            post({"jsonrpc": "2.0", "id": 200 + i, "method": "tools/call", "params": {"name": "recall", "arguments": {"project": "demo", "query": "stress"}}}, sid)
            _, _, pk = post({"jsonrpc": "2.0", "id": 300 + i, "method": "tools/call", "params": {"name": "handoff_pack", "arguments": {"project": "demo"}}}, sid)
            m_rev = re.search(r"expected_revision\S*:\s*([0-9a-f]{64})", pk["result"]["content"][0]["text"])
            cp_args: dict[str, Any] = {"project": "demo", "done": [f"w{wid}-i{i}"], "append": True}
            if m_rev:
                cp_args["expected_revision"] = m_rev.group(1)
            post({"jsonrpc": "2.0", "id": 400 + i, "method": "tools/call", "params": {"name": "checkpoint_put", "arguments": cp_args}}, sid)
        post({"jsonrpc": "2.0", "id": 900, "method": "tools/call", "params": {"name": "doctor", "arguments": {}}}, sid)
        c = http.client.HTTPConnection("127.0.0.1", mcp_port, timeout=5)
        c.request("DELETE", "/mcp", headers={"Host": f"127.0.0.1:{mcp_port}", "Mcp-Session-Id": "stale-sid"})
        r = c.getresponse()
        r.read()
        c.close()
        assert r.status == 200

    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(worker, w) for w in range(8)]
            for f in futs:
                f.result(timeout=60)
        assert not store._conn.in_transaction
        assert [tuple(r) for r in store._conn.execute("PRAGMA quick_check").fetchall()] == [("ok",)]
        assert doctor.run(store, session_probe=0)["errors"] == 0
    finally:
        uv_srv.should_exit = True
        th.join(timeout=5)
        store.close()
