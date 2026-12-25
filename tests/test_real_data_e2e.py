"""End-to-end tests against read-only snapshots of real production data (never mutates live DB or workspace)."""
from __future__ import annotations

import http.client
import importlib
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = ROOT.parent
LIVE_DB = ROOT / "data" / "memory.db"
LIVE_REGISTRY = ROOT / "data" / "project-registry.json"
DIRTY_V7_BACKUP = ROOT / "data" / "backup" / "repair-handoff-20261225-201058.db"
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import bundle  # noqa: E402
import cleanup  # noqa: E402
import doctor  # noqa: E402
import embed as embed_mod  # noqa: E402
import mcp_schemas  # noqa: E402
import mcp_tools  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import transport_http  # noqa: E402
from store import Store  # noqa: E402

_SECRET_RES = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+(?!\[REDACTED\])[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _backup_ro(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _get_zhipu_key() -> str | None:
    names = ("ZHIPUAI_API_KEY", "ZHIPU_API_KEY", "BIGMODEL_API_KEY")
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    if os.name == "nt":
        import winreg

        for name in names:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                    val, _ = winreg.QueryValueEx(key, name)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            except OSError:
                continue
    return None


def _mirror_real_workspace(tmp_path: Path, monkeypatch, *, lang: str = "zh") -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ho_dir = tmp_path / "handoffs"
    for d in (data_dir, ws_dir, ho_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Mirror top-level non-private workspace dirs and copy only HANDOFF.md
    for child in WORKSPACE_ROOT.iterdir():
        if not child.is_dir() or child.name.startswith("_") or child.name.startswith("."):
            continue
        dst_proj = ws_dir / child.name
        dst_proj.mkdir(parents=True, exist_ok=True)
        src_ho = child / "HANDOFF.md"
        if src_ho.is_file():
            shutil.copy2(src_ho, dst_proj / "HANDOFF.md")

    # Copy project-registry.json and mirror all registered subdirectories
    if LIVE_REGISTRY.is_file():
        shutil.copy2(LIVE_REGISTRY, data_dir / "project-registry.json")
        reg = json.loads(LIVE_REGISTRY.read_text(encoding="utf-8"))
        if isinstance(reg, dict):
            for _name, rel in reg.items():
                if isinstance(rel, str) and rel.strip():
                    src_sub = WORKSPACE_ROOT / rel
                    dst_sub = ws_dir / rel
                    dst_sub.mkdir(parents=True, exist_ok=True)
                    src_ho = src_sub / "HANDOFF.md"
                    if src_ho.is_file():
                        shutil.copy2(src_ho, dst_sub / "HANDOFF.md")

    monkeypatch.setenv("WORKSPACE_MEMORY_DATA", str(data_dir))
    monkeypatch.setenv("DSH_RAG_DATA", str(data_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECTS_ROOT", str(ws_dir))
    monkeypatch.setenv("DSH_RAG_PROJECTS_ROOT", str(ws_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_HANDOFFS_ROOT", str(ho_dir))
    monkeypatch.setenv("DSH_RAG_HANDOFFS_ROOT", str(ho_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_LANG", lang)
    monkeypatch.setenv("DSH_RAG_LANG", lang)
    monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "off")
    monkeypatch.setenv("DSH_RAG_EMBED", "off")
    monkeypatch.setenv("WORKSPACE_MEMORY_DOCTOR_DSH", "0")
    monkeypatch.setenv("DSH_RAG_DOCTOR_DSH", "0")
    monkeypatch.setenv("WORKSPACE_MEMORY_SAVE_LAST_PACK", "0")
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    importlib.reload(embed_mod)
    return data_dir, ws_dir, ho_dir


def _make_mini_dispatcher(store: Store, *, transport: str = "http"):
    handlers = mcp_tools.make_handlers(
        get_store=lambda: store,
        get_runtime=lambda: {
            "pid": os.getpid(),
            "code_rev": "test",
            "src_digest": "e2e",
            "started_at": schema_mod.now_iso(),
            "db_path": str(store.db_path),
            "transport": transport,
        },
        log_fn=lambda _: None,
    )

    def dispatch(req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        rid = req.get("id")
        if rid is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": mcp_schemas.DEFAULT_PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": mcp_schemas.SERVER_NAME, "version": mcp_schemas.SERVER_VERSION},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"tools": mcp_schemas.visible_tools("core")},
            }
        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name") or ""
            args = params.get("arguments") or {}
            fn = handlers.get(name)
            if not fn:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}}
            try:
                res = fn(args)
            except Exception as exc:  # noqa: BLE001
                store.rollback()
                res = mcp_tools.err(f"{type(exc).__name__}: {exc}")
            return {"jsonrpc": "2.0", "id": rid, "result": res}
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}

    return dispatch


def test_real_dirty_v7_backup_migrates_cleanly_to_v8(tmp_path: Path, monkeypatch):
    candidates = sorted((ROOT / "data" / "backup").glob("repair-handoff-*.db")) if (ROOT / "data" / "backup").is_dir() else []
    dirty_backup = candidates[-1] if candidates else DIRTY_V7_BACKUP
    if not dirty_backup.is_file():
        pytest.skip("local dirty v7 backup not present")
    data_dir, _ws_dir, _ho_dir = _mirror_real_workspace(tmp_path, monkeypatch, lang="zh")
    copy_db = data_dir / "dirty-v7.db"
    _backup_ro(dirty_backup, copy_db)

    pre = sqlite3.connect(str(copy_db))
    try:
        pre_ver = pre.execute("PRAGMA user_version").fetchone()[0]
        pre_dups = pre.execute(
            "SELECT COUNT(*) FROM (SELECT project, kind FROM memories "
            "WHERE status='active' AND kind IN ('handoff','checkpoint') "
            "GROUP BY project, kind HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        pre_stale = pre.execute(
            "SELECT COUNT(*) FROM vectors v JOIN memories m ON m.id=v.memory_id "
            "WHERE m.status IN ('superseded','archived')"
        ).fetchone()[0]
    finally:
        pre.close()
    assert pre_ver == 7, f"expected v7 backup, got v{pre_ver}"
    assert pre_dups >= 1 or pre_stale >= 1, "expected real legacy anomalies in dirty backup"

    s = Store(copy_db)
    try:
        assert s.migration["from"] == 7
        assert s.migration["to"] == 8
        assert [tuple(r) for r in s._conn.execute("PRAGMA quick_check").fetchall()] == [("ok",)]
        objs = {
            r[0] for r in s._conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('index','trigger')"
            ).fetchall()
        }
        assert "uniq_mem_active_singleton" in objs
        assert "trg_memories_inactive_del_vec" in objs
        assert "trg_memories_del_cleanup" in objs

        rep = doctor.run(s, session_probe=0)
        assert rep["errors"] == 0, rep
        assert s._conn.execute(
            "SELECT COUNT(*) FROM (SELECT project, kind FROM memories "
            "WHERE status='active' AND kind IN ('handoff','checkpoint') "
            "GROUP BY project, kind HAVING COUNT(*) > 1)"
        ).fetchone()[0] == 0
        assert s._conn.execute(
            "SELECT COUNT(*) FROM vectors v JOIN memories m ON m.id=v.memory_id "
            "WHERE m.status IN ('superseded','archived')"
        ).fetchone()[0] == 0
    finally:
        s.close()


def test_real_prod_db_full_workspace_clone_and_vectors(tmp_path: Path, monkeypatch):
    if not LIVE_DB.is_file():
        pytest.skip("local data/memory.db not present")
    data_dir, _ws_dir, _ho_dir = _mirror_real_workspace(tmp_path, monkeypatch, lang="zh")
    copy_db = data_dir / "memory.db"
    _backup_ro(LIVE_DB, copy_db)

    s = Store(copy_db)
    try:
        rep = doctor.run(s, session_probe=0)
        assert rep["errors"] == 0, doctor.format_report(rep)
        orphan_chk = next(c for c in rep["checks"] if "孤儿项目" in c["name"] or "Orphan" in c["name"])
        assert orphan_chk["level"] == "ok", orphan_chk

        # Exercise numpy cosine search against all real 1024-dim vectors in memory.db
        vec_cnt = s._conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
        assert vec_cnt > 300, f"expected real production vectors, got {vec_cnt}"
        orig_model = embed_mod.MODEL_NAME
        orig_backend = embed_mod.BACKEND
        orig_embed = embed_mod.embed
        try:
            embed_mod.MODEL_NAME = "openai/embedding-3@1024"
            embed_mod.BACKEND = "openai"
            rng = np.random.default_rng(42)
            det_vec = rng.normal(size=1024).astype(np.float32)
            det_vec /= np.linalg.norm(det_vec)
            embed_mod.embed = lambda _texts: [det_vec.tolist()]
            hits = s.recall("handoff checkpoint", limit=8, record_usage=False)
            assert len(hits) > 0
        finally:
            embed_mod.MODEL_NAME = orig_model
            embed_mod.BACKEND = orig_backend
            embed_mod.embed = orig_embed

        # Real BigModel live embedding smoke test (read-only, 1 tiny query when key configured)
        zhipu_key = _get_zhipu_key()
        if zhipu_key:
            monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "openai")
            monkeypatch.setenv("DSH_RAG_EMBED", "openai")
            monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
            monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_MODEL", "embedding-3")
            monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_DIM", "1024")
            monkeypatch.setenv("WORKSPACE_MEMORY_EMBED_API_KEY", zhipu_key)
            importlib.reload(embed_mod)
            try:
                live_vecs = embed_mod.embed(["handoff checkpoint 记忆"])
                assert live_vecs and len(live_vecs[0]) == 1024, f"live embed failed: {embed_mod.error()}"
                live_hits = s.recall("handoff checkpoint 记忆", project="dsh-rag", limit=5, record_usage=False)
                assert len(live_hits) >= 1
            finally:
                monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "off")
                monkeypatch.setenv("DSH_RAG_EMBED", "off")
                importlib.reload(embed_mod)
    finally:
        s.close()


def test_real_prod_db_all_projects_bundle_export_redact_and_reimport(tmp_path: Path, monkeypatch):
    if not LIVE_DB.is_file():
        pytest.skip("local data/memory.db not present")
    data_dir, _ws_dir, _ho_dir = _mirror_real_workspace(tmp_path, monkeypatch, lang="zh")
    copy_db = data_dir / "memory.db"
    _backup_ro(LIVE_DB, copy_db)

    src_store = Store(copy_db)
    fresh_store = Store(tmp_path / "reimport" / "fresh.db")
    try:
        projs = sorted(src_store.projects(), key=lambda r: int(r["total"]), reverse=True)
        assert len(projs) >= 10
        home_win = str(Path.home()).lower()
        home_esc = str(Path.home()).replace("\\", "\\\\").lower()
        home_posix = str(Path.home()).replace("\\", "/").lower()

        exported_paths: list[tuple[str, Path, int]] = []
        out_dir = tmp_path / "bundles"
        for p in projs:
            name = p["project"]
            safe = re.sub(r"[^A-Za-z0-9_.\-]", "_", name)
            bp = out_dir / f"{safe}.json"
            res = bundle.export_project(src_store, name, bp, redact=True)
            assert res["ok"] is True
            raw = bp.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            assert parsed["format"] == bundle.BUNDLE_FORMAT
            raw_l = raw.lower()
            assert home_win not in raw_l, f"raw home leaked in {name}"
            assert home_esc not in raw_l, f"escaped home leaked in {name}"
            assert home_posix not in raw_l, f"posix home leaked in {name}"
            for pat in _SECRET_RES:
                assert not pat.search(raw), f"secret-like pattern {pat.pattern} leaked in {name}"
            exported_paths.append((name, bp, res["memories"]))

        # Re-import top 3 largest real projects into a fresh Store twice (dry-run -> import -> idempotent re-import)
        for name, bp, mem_count in exported_paths[:3]:
            dry = bundle.import_project(fresh_store, bp, dry_run=True)
            assert dry["dryRun"] is True and dry["memoriesTotal"] == mem_count
            imp1 = bundle.import_project(fresh_store, bp, write_handoff=False)
            assert imp1["created"] <= mem_count
            imp2 = bundle.import_project(fresh_store, bp, write_handoff=False)
            assert imp2["created"] == 0, f"re-import of {name} was not idempotent: {imp2}"
            assert imp2["checkpointImported"] is False
            assert imp2["snapshotsImported"] == 0

        assert [tuple(r) for r in fresh_store._conn.execute("PRAGMA quick_check").fetchall()] == [("ok",)]
        assert doctor.run(fresh_store, session_probe=0)["errors"] == 0
    finally:
        src_store.close()
        fresh_store.close()


def test_real_prod_db_live_uvicorn_http_and_cleanup_purge(tmp_path: Path, monkeypatch):
    if not LIVE_DB.is_file():
        pytest.skip("local data/memory.db not present")
    data_dir, ws_dir, _ho_dir = _mirror_real_workspace(tmp_path, monkeypatch, lang="zh")
    copy_db = data_dir / "memory.db"
    _backup_ro(LIVE_DB, copy_db)

    s = Store(copy_db)
    port = _free_port()
    app = transport_http.build_asgi_app(
        host="127.0.0.1",
        dispatch_fn=_make_mini_dispatcher(s),
        health_fn=lambda: {"ok": True, "version": mcp_schemas.SERVER_VERSION},
        log_fn=lambda _: None,
    )
    uv_srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical"))
    th = threading.Thread(target=uv_srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if uv_srv.started:
            break
        time.sleep(0.02)
    assert uv_srv.started

    def rpc(method: str, params: dict[str, Any] | None = None, sid: str | None = None, req_id: int = 1):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if sid:
            headers["Mcp-Session-Id"] = sid
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            body["params"] = params
        conn.request("POST", "/mcp", body=json.dumps(body).encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        out_sid = resp.getheader("Mcp-Session-Id")
        conn.close()
        return resp.status, out_sid, json.loads(raw)

    try:
        st, sid, _ = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1.0"}})
        assert st == 200 and sid

        st, _, tools_resp = rpc("tools/list", sid=sid, req_id=2)
        assert st == 200
        by_name = {t["name"]: t for t in tools_resp["result"]["tools"]}
        assert "expires_at" in by_name["remember"]["inputSchema"]["properties"]
        assert "feedback" in by_name["memory_update"]["inputSchema"]["properties"]
        assert "expires_at" in by_name["checkpoint_put"]["inputSchema"]["properties"]["pin_decisions"]["items"]["properties"]

        st, _, pack_resp = rpc("tools/call", {"name": "handoff_pack", "arguments": {"project": "dsh-rag"}}, sid=sid, req_id=3)
        assert st == 200 and not pack_resp["result"]["isError"]
        pack_txt = pack_resp["result"]["content"][0]["text"]
        m_rev = re.search(r"expected_revision\S*:\s*([0-9a-f]{64})", pack_txt)
        exp_rev = m_rev.group(1) if m_rev else None

        st, _, rem_resp = rpc("tools/call", {
            "name": "remember",
            "arguments": {
                "project": "dsh-rag",
                "kind": "decision",
                "title": "Real-DB HTTP expiry decision",
                "content": "Verify live uvicorn JSON-RPC path with expires_at",
                "expires_at": "2026-12-26",
            },
        }, sid=sid, req_id=4)
        assert st == 200 and not rem_resp["result"]["isError"]
        m_id = re.search(r"id=(\d+)", rem_resp["result"]["content"][0]["text"])
        assert m_id
        new_id = int(m_id.group(1))

        st, _, upd_resp = rpc("tools/call", {
            "name": "memory_update",
            "arguments": {"id": new_id, "feedback": "stale", "expires_at": ""},
        }, sid=sid, req_id=5)
        assert st == 200 and not upd_resp["result"]["isError"]

        cp_args: dict[str, Any] = {
            "project": "dsh-rag",
            "goal": "E2E real-DB verification",
            "pin_decisions": [{
                "kind": "pitfall",
                "title": "Pinned via real HTTP",
                "content": "Verify pin_decisions expires_at over uvicorn",
                "expires_at": "2026-12-28",
            }],
        }
        if exp_rev:
            cp_args["expected_revision"] = exp_rev
        st, _, cp_resp = rpc("tools/call", {"name": "checkpoint_put", "arguments": cp_args}, sid=sid, req_id=6)
        assert st == 200 and not cp_resp["result"]["isError"], cp_resp

        for tool_name, args, rid in (
            ("recall", {"project": "dsh-rag", "query": "expiry decision"}, 7),
            ("memory_stats", {}, 8),
            ("doctor", {}, 9),
        ):
            st, _, rr = rpc("tools/call", {"name": tool_name, "arguments": args}, sid=sid, req_id=rid)
            assert st == 200 and not rr["result"]["isError"], (tool_name, rr)

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("DELETE", "/mcp", headers={"Host": f"127.0.0.1:{port}", "Mcp-Session-Id": sid})
        r_del = conn.getresponse()
        r_del.read()
        conn.close()
        assert r_del.status == 200

        # Real data cleanup plan -> apply -> backdate -> purge
        pl = cleanup.plan(s, include_stale_paths=True, include_stale_feedback=True)
        assert isinstance(pl["neverUsedOld"]["items"], list)
        assert pl["staleFeedback"]["count"] >= 1
        assert any(it["id"] == new_id for it in pl["staleFeedback"]["items"])
        done = cleanup.apply(s, pl)
        assert done["archived"] >= 1
        with s._lock:
            s._conn.execute("UPDATE memories SET updated_at='2020-01-01T00:00:00+08:00' WHERE status='archived'")
            s._conn.commit()
        purged = cleanup.purge(s, days=30)
        assert purged["deleted"] >= 1
        assert [tuple(r) for r in s._conn.execute("PRAGMA quick_check").fetchall()] == [("ok",)]
        assert doctor.run(s, session_probe=0)["errors"] == 0
        # Confirm mirrored workspace wasn't empty
        assert (ws_dir / "dsh-rag").is_dir()
    finally:
        uv_srv.should_exit = True
        th.join(timeout=5)
        s.close()
