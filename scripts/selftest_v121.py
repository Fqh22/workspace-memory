"""Verify 1.2.1 capabilities: unified Codex/AG HTTP routing, source_commit stale hints,
supersedes_id, zero-LLM Stop draft check, and stale-path cleanup."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

src = Path(__file__).resolve().parents[1] / "src"


def run_cli(root, env, *args, event=None):
    proc = subprocess.run(
        [sys.executable, "-B", str(src / "cli.py"), *args],
        cwd=root,
        env=env,
        input=json.dumps(event).encode() if event is not None else b"",
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, (args, proc.stderr.decode("utf-8", "replace"), proc.stdout.decode("utf-8", "replace"))
    return json.loads(proc.stdout) if event is not None else proc.stdout.decode("utf-8", "replace")


def git(root, *args):
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, (args, proc.stderr)
    return proc.stdout.strip()


with tempfile.TemporaryDirectory(prefix="wm-v121-") as tmp:
    base = Path(tmp).resolve()
    root = base / "projects/shop"
    (root / "src").mkdir(parents=True)
    (root / "README.md").write_text("# Shop v121\n", encoding="utf-8")
    (root / "src/pay.py").write_text("def charge():\n    return 1\n", encoding="utf-8")
    (root / "src/old.py").write_text("LEGACY = True\n", encoding="utf-8")

    git(root, "init", "-q")
    git(root, "config", "user.name", "Tester")
    git(root, "config", "user.email", "tester@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "Initial shop")

    env = dict(
        os.environ,
        HOME=str(base / "home"),
        USERPROFILE=str(base / "home"),
        CODEX_HOME=str(base / "home/.codex"),
        DSH_RAG_PROJECTS_ROOT=str(root.parent),
        DSH_RAG_DATA=str(base / "local_data"),
        DSH_RAG_DB=str(base / "local.db"),
        DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
        DSH_RAG_STARTUP_ARCHIVE="0",
        DSH_RAG_TOKEN="",
        DSH_RAG_EMBED="off",
        DSH_RAG_DOCTOR_DSH="0",
    )

    # 1. Init + source_commit auto-anchoring + supersedes_id
    run_cli(root, env, "setup", "antigravity")
    run_cli(root, env, "setup", "codex")
    run_cli(root, env, "init")

    r1 = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "OldPayRule",
            "--path",
            "src/pay.py",
            "--content",
            "OLD_RULE_100",
        )
    )
    old_id = r1["id"]
    item1 = json.loads(run_cli(root, env, "get", "--id", str(old_id)))["item"]
    assert item1["meta"].get("source_commit"), "source_commit must be auto-recorded in git repos"

    # Supersede old decision with new decision
    r2 = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "NewPayRule",
            "--path",
            "src/pay.py",
            "--supersedes-id",
            str(old_id),
            "--content",
            "NEW_RULE_200",
        )
    )
    assert r2["created"]
    old_after = json.loads(run_cli(root, env, "get", "--id", str(old_id)))["item"]
    assert old_after["status"] == "superseded", old_after

    # Modify src/pay.py and commit so source_commit is now behind HEAD
    (root / "src/pay.py").write_text("def charge():\n    return 2\n", encoding="utf-8")
    git(root, "add", "src/pay.py")
    git(root, "commit", "-q", "-m", "Change pay.py")

    hook_res = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stale",
            "toolCall": {"name": "edit_file", "args": {"Path": str(root / "src/pay.py")}},
        },
    )
    assert "NEW_RULE_200" in hook_res["reason"]
    assert "OLD_RULE_100" not in hook_res["reason"]
    assert "[verify: path changed since " in hook_res["reason"], hook_res

    # 2. Stop hook zero-LLM local draft check (idempotent, never modifies HANDOFF.md)
    handoff_before = (root / "HANDOFF.md").read_text(encoding="utf-8")
    stop_res1 = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "Stop",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stop",
        },
    )
    assert stop_res1 == {}
    assert (root / "HANDOFF.md").read_text(encoding="utf-8") == handoff_before
    draft1 = json.loads(run_cli(root, env, "draft", "--project", "shop"))["draft"]
    assert draft1 is not None and draft1["meta"].get("stop_fingerprint")

    # Second Stop on identical state must not recreate/change draft
    stop_res2 = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "Stop",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stop-2",
        },
    )
    assert stop_res2 == {}
    draft2 = json.loads(run_cli(root, env, "draft", "--project", "shop"))["draft"]
    assert draft2["id"] == draft1["id"] and draft2["updated_at"] == draft1["updated_at"]

    # Antigravity SessionStart(source="compact") resets dedup and pending queue
    run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "SessionStart",
            "source": "compact",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stale",
        },
    )
    assert run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreInvocation",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stale",
        },
    ) == {}
    hook_res_after_compact = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-stale",
            "toolCall": {"name": "edit_file", "args": {"Path": str(root / "src/pay.py")}},
        },
    )
    assert "NEW_RULE_200" in hook_res_after_compact["reason"]

    # 3. Stale-path cleanup detection
    r_old = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "LegacyFileRule",
            "--path",
            "src/old.py",
            "--content",
            "LEGACY_RULE",
        )
    )
    (root / "src/old.py").unlink()
    r_mixed = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "MixedRule",
            "--path",
            "src/old.py",
            "--path",
            "src/pay*.py",
            "--content",
            "MIXED_LIVE_RULE",
        )
    )
    cl_default = json.loads(run_cli(root, env, "cleanup"))
    assert cl_default["stalePaths"]["count"] == 1
    assert "--stale-paths" in cl_default["text"] and "no longer exist" in cl_default["text"].lower()
    assert not any(c["id"] == r_old["id"] for c in cl_default["candidates"])

    cl_stale = json.loads(run_cli(root, env, "cleanup", "--stale-paths"))
    assert any(c["id"] == r_old["id"] and c["reason"] == "path-missing" for c in cl_stale["candidates"])
    assert not any(c["id"] == r_mixed["id"] for c in cl_stale["candidates"])

    # 4. Unified Codex + Antigravity loopback HTTP reuse (no split-brain!)
    run_cli(root, env, "uninstall", "antigravity")
    run_cli(root, env, "uninstall", "codex")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    host = f"127.0.0.1:{port}"

    ag_global = base / "home/.gemini/config/mcp_config.json"
    ag_global.parent.mkdir(parents=True, exist_ok=True)
    ag_global.write_text(json.dumps({"mcpServers": {"workspace-memory": {"url": f"http://{host}/mcp"}}}), encoding="utf-8")

    cx_global = base / "home/.codex/config.toml"
    cx_global.parent.mkdir(parents=True, exist_ok=True)
    cx_global.write_text(f'[mcp_servers.workspace-memory]\nurl = "http://{host}/mcp"\n', encoding="utf-8")

    run_cli(root, env, "setup", "antigravity")
    run_cli(root, env, "setup", "codex")
    assert not (root / ".agents/mcp_config.json").exists()
    assert not (root / ".codex/config.toml").exists()

    srv_env = dict(env, DSH_RAG_DATA=str(base / "srv_data"), DSH_RAG_DB=str(base / "server.db"))
    run_cli(
        root,
        srv_env,
        "remember",
        "--project",
        "shop",
        "--kind",
        "decision",
        "--title",
        "SharedHttpRule",
        "--path",
        "src/pay.py",
        "--content",
        "SHARED_HTTP_999",
    )
    proc = subprocess.Popen(
        [sys.executable, "-B", str(src / "server.py"), "--http", host],
        env=srv_env,
        cwd=root,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        cx_out = run_cli(
            root,
            env,
            "codex-hook",
            event={
                "hook_event_name": "PreToolUse",
                "cwd": str(root),
                "session_id": "cx-shared",
                "tool_name": "apply_patch",
                "tool_input": {
                    "command": "*** Begin Patch\n*** Update File: README.md\n*** Update File: src/pay.py\n*** End Patch"
                },
            },
        )
        assert "SHARED_HTTP_999" in cx_out["hookSpecificOutput"]["additionalContext"], cx_out
        doc_plain = run_cli(root, env, "doctor", "--plain")
        assert "mixed MCP transports" not in doc_plain, doc_plain

        # 5. CODEX_HOME override works when HOME/.codex is empty
        cx_global.unlink()
        custom_codex_home = base / "custom_codex_home"
        custom_codex_home.mkdir(parents=True, exist_ok=True)
        (custom_codex_home / "config.toml").write_text(
            f'[mcp_servers.workspace-memory]\nurl = "http://{host}/mcp"\n', encoding="utf-8"
        )
        env_codex_home = dict(env, CODEX_HOME=str(custom_codex_home))
        cx_out_home = run_cli(
            root,
            env_codex_home,
            "codex-hook",
            event={
                "hook_event_name": "PreToolUse",
                "cwd": str(root),
                "session_id": "cx-custom-home",
                "tool_name": "apply_patch",
                "tool_input": {"command": "*** Begin Patch\n*** Update File: src/pay.py\n*** End Patch"},
            },
        )
        assert "SHARED_HTTP_999" in cx_out_home["hookSpecificOutput"]["additionalContext"], cx_out_home
    finally:
        proc.terminate()
        proc.wait(timeout=8)

    # 6. Regression tests for Codex review items 1-6 (in-process + CLI checks)
    sys.path.insert(0, str(src))
    for k, v in env.items():
        os.environ[k] = v
    import sqlite3
    import store as store_mod
    import wm_antigravity as ag_mod

    # 6a. supersedes_id MUST NOT supersede system records (checkpoint / handoff)
    cp_info = json.loads(run_cli(root, env, "checkpoint", "--project", "shop"))["checkpoint"]
    cp_id = cp_info["id"]
    run_cli(
        root,
        env,
        "remember",
        "--project",
        "shop",
        "--kind",
        "decision",
        "--title",
        "TrySupersedeCheckpoint",
        "--supersedes-id",
        str(cp_id),
        "--content",
        "SHOULD_NOT_SUPERSEDE_CP",
    )
    cp_after = json.loads(run_cli(root, env, "get", "--id", str(cp_id)))["item"]
    assert cp_after["status"] == "active", cp_after

    # 6b. P0-1: Decision recovery A -> B -> A (no double-superseded, no cycle) & verified_at semantics
    from contextlib import closing
    st = store_mod.Store(Path(env["DSH_RAG_DB"]))
    with closing(st._conn):
        hist_ts = "2025-01-01T00:00:00+08:00"
        hist_id, hist_created = st.remember(
            "shop", "decision", "HistoricalRule", "HIST_BODY", ts=hist_ts, meta={"paths": ["src/pay.py"]}
        )
        assert hist_created
        hist_mem = st.get_memory(hist_id)
        assert hist_mem.created_at == hist_ts
        assert not hist_mem.meta.get("verified_at"), "auto source_commit must not forge human verified_at"

        # A -> B -> A recovery test
        id_a, _ = st.remember("shop", "decision", "DBChoice", "Use SQLite", meta={"paths": ["src/pay.py"]})
        id_b, _ = st.remember(
            "shop", "decision", "DBChoicePG", "Use PostgreSQL", meta={"paths": ["src/pay.py"]}, supersedes_id=id_a
        )
        assert st.get_memory(id_a).status == "superseded"
        assert st.get_memory(id_b).status == "active"
        id_a2, created_a2 = st.remember(
            "shop", "decision", "DBChoice", "Use SQLite", meta={"paths": ["src/pay.py"]}, supersedes_id=id_b
        )
        assert id_a2 == id_a and not created_a2
        assert st.get_memory(id_a).status == "active"
        assert st.get_memory(id_b).status == "superseded"
        row_a = st._conn.execute("SELECT superseded_by FROM memories WHERE id=?", (id_a,)).fetchone()
        assert row_a["superseded_by"] is None, "reactivated decision must not retain cycle pointer"

        # 6c. Stop hook MUST NOT overwrite existing non-stop (archive/manual) draft (atomic under lock)
        st.checkpoint_draft("shop", {"goal": "VALUABLE_ARCHIVE_GOAL", "next": ["Keep me"]}, source="archive-draft")
        assert (
            st.checkpoint_draft(
                "shop",
                {"goal": "SHOULD_NOT_OVERWRITE"},
                source="antigravity-stop",
                only_if_stop_or_missing=True,
                stop_fingerprint="fp-new",
            )
            is None
        )

    # 6c2. Python 3.10 TOML fallback parser check
    parsed_fallback = ag_mod._parse_toml_fallback(
        '[mcp_servers.workspace-memory]\nurl = "http://127.0.0.1:8765/mcp"\nenabled = false\n'
    )
    assert parsed_fallback["mcp_servers"]["workspace-memory"]["url"] == "http://127.0.0.1:8765/mcp"
    assert parsed_fallback["mcp_servers"]["workspace-memory"]["enabled"] is False

    # 6c3. P0-2 & P0-3: >50 memories in HTTP lite mode + transient HTTP disconnect retry on PreInvocation
    srv2_db = base / "server_p0.db"
    srv2_env = dict(env, DSH_RAG_DATA=str(base / "srv2_data"), DSH_RAG_DB=str(srv2_db), DSH_RAG_TOOL_PROFILE="lite")
    st2 = store_mod.Store(srv2_db)
    with closing(st2._conn):
        sid_before = st2.store_id()
        assert sid_before
        st2.remember(
            "shop", "decision", "OldDeepRule", "OLD_DEEP_RULE_BEYOND_50", meta={"paths": ["src/pay.py"]}
        )
        for idx in range(60):
            st2.remember("shop", "fact", f"NoiseFact-{idx}", f"Unrelated noise body {idx}")

    with socket.socket() as sock2:
        sock2.bind(("127.0.0.1", 0))
        port2 = sock2.getsockname()[1]
    host2 = f"127.0.0.1:{port2}"
    ag_global.write_text(json.dumps({"mcpServers": {"workspace-memory": {"url": f"http://{host2}/mcp"}}}), encoding="utf-8")
    run_cli(root, env, "uninstall", "antigravity")
    run_cli(root, env, "setup", "antigravity")

    def start_srv2():
        p = subprocess.Popen(
            [sys.executable, "-B", str(src / "server.py"), "--http", host2],
            env=srv2_env,
            cwd=root,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", port2), timeout=0.2):
                    return p
            except OSError:
                time.sleep(0.1)
        p.terminate()
        raise RuntimeError("srv2 failed to start")

    p2 = start_srv2()
    try:
        assert ag_mod.remote_store_id(ag_mod.urlsplit(f"http://{host2}/mcp")) == sid_before
        hit_deep = run_cli(
            root,
            env,
            "antigravity-hook",
            event={
                "hookEventName": "PreToolUse",
                "cwd": str(root),
                "workspacePaths": [str(root)],
                "conversationId": "s-deep-retry",
                "toolCall": {"name": "edit_file", "args": {"Path": str(root / "src/pay.py")}},
            },
        )
        assert "OLD_DEEP_RULE_BEYOND_50" in hit_deep["reason"], hit_deep
    finally:
        p2.terminate()
        p2.wait(timeout=8)

    # Transient disconnect: PreInvocation fails open AND preserves pending_refs for retry!
    offline_inv = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreInvocation",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-deep-retry",
        },
    )
    assert offline_inv == {}

    # Server comes back: PreInvocation retries and injects OLD_DEEP_RULE_BEYOND_50 despite >50 newer facts & lite mode!
    p2_again = start_srv2()
    try:
        retry_inv = run_cli(
            root,
            env,
            "antigravity-hook",
            event={
                "hookEventName": "PreInvocation",
                "cwd": str(root),
                "workspacePaths": [str(root)],
                "conversationId": "s-deep-retry",
            },
        )
        assert "OLD_DEEP_RULE_BEYOND_50" in retry_inv["injectSteps"][0]["systemMessage"]["systemMessage"], retry_inv
        # After successful ack, next PreInvocation is empty
        after_ack = run_cli(
            root,
            env,
            "antigravity-hook",
            event={
                "hookEventName": "PreInvocation",
                "cwd": str(root),
                "workspacePaths": [str(root)],
                "conversationId": "s-deep-retry",
            },
        )
        assert after_ack == {}
    finally:
        p2_again.terminate()
        p2_again.wait(timeout=8)

    # Re-enable stdio Antigravity for Stop + PreInvocation checks
    ag_global.unlink()
    run_cli(root, env, "uninstall", "antigravity")
    run_cli(root, env, "setup", "antigravity")
    (root / "src/pay.py").write_text("def charge():\n    return 3\n", encoding="utf-8")
    run_cli(
        root,
        env,
        "antigravity-hook",
        event={"hookEventName": "Stop", "cwd": str(root), "workspacePaths": [str(root)], "conversationId": "s-keep"},
    )
    kept_draft = json.loads(run_cli(root, env, "draft", "--project", "shop"))["draft"]
    assert kept_draft["meta"].get("goal") == "VALUABLE_ARCHIVE_GOAL", kept_draft

    # 6d. PreInvocation queue stores ONLY integer IDs (no raw body) and re-verifies before injecting
    r_temp = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "EphemeralRule",
            "--path",
            "src/pay.py",
            "--content",
            "SECRET_BODY_MUST_NOT_PERSIST_IN_HOOK_DB",
        )
    )
    run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-reverify",
            "toolCall": {"name": "edit_file", "args": {"Path": str(root / "src/pay.py")}},
        },
    )
    hooks_db = Path(env["DSH_RAG_DB"]).with_name("local.db.hooks.sqlite3")
    from contextlib import closing
    with closing(sqlite3.connect(hooks_db)) as hdb:
        rows = hdb.execute("SELECT refs FROM pending_refs").fetchall()
    assert rows and all("SECRET_BODY_MUST_NOT_PERSIST_IN_HOOK_DB" not in r[0] for r in rows), rows
    # Supersede the decision BEFORE PreInvocation fires -> must NOT inject invalidated content!
    run_cli(
        root,
        env,
        "remember",
        "--project",
        "shop",
        "--kind",
        "decision",
        "--title",
        "ReplacementRule",
        "--path",
        "src/pay.py",
        "--supersedes-id",
        str(r_temp["id"]),
        "--content",
        "REPLACEMENT_BODY",
    )
    pre_inv_out = run_cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreInvocation",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-reverify",
        },
    )
    assert "SECRET_BODY_MUST_NOT_PERSIST_IN_HOOK_DB" not in json.dumps(pre_inv_out), pre_inv_out

    # 6e. Cleanup conservatively preserves escaping/absolute paths
    r_abs = json.loads(
        run_cli(
            root,
            env,
            "remember",
            "--project",
            "shop",
            "--kind",
            "decision",
            "--title",
            "EscapePathRule",
            "--path",
            "../outside.py",
            "--content",
            "CONSERVATIVE_KEEP",
        )
    )
    cl_escape = json.loads(run_cli(root, env, "cleanup", "--stale-paths"))
    assert not any(c["id"] == r_abs["id"] for c in cl_escape["candidates"])

    # 6f. v1.2.0 Antigravity managed config upgrade & uninstall, preserving manual edits
    hooks_file = root / ".agents/hooks.json"
    v120_managed = {"workspace-memory": ag_mod.legacy_handlers()[0]}
    hooks_file.write_text(json.dumps(v120_managed), encoding="utf-8")
    run_cli(root, env, "setup", "antigravity")
    upgraded = json.loads(hooks_file.read_text(encoding="utf-8"))["workspace-memory"]
    assert "PreInvocation" in upgraded and "Stop" in upgraded, upgraded

    hooks_file.write_text(json.dumps(v120_managed), encoding="utf-8")
    run_cli(root, env, "uninstall", "antigravity")
    assert not hooks_file.exists()

    manual_cfg = {"workspace-memory": {"SessionStart": [{"type": "command", "command": "custom-cmd"}]}}
    hooks_file.write_text(json.dumps(manual_cfg), encoding="utf-8")
    proc_setup_manual = subprocess.run(
        [sys.executable, "-B", str(src / "cli.py"), "setup", "antigravity"],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=15,
    )
    assert proc_setup_manual.returncode != 0
    assert json.loads(hooks_file.read_text(encoding="utf-8")) == manual_cfg

print("v1.2.1 unified HTTP routing, source_commit stale hints, supersedes_id, Stop draft and stale-path cleanup OK")
