"""Real-world user scenario stress tests beyond single-developer happy paths:
1. Decision A->B->A reactivation refreshes paths & source_commit.
2. Glob-bound stale hints preserved on PreInvocation; uncommitted dirty edits & unreachable commits detected.
3. Expired pending_refs (never delivered) are NOT permanently suppressed by 7-day seen table.
4. Two HTTP clients pointing to different store_id servers trigger doctor warning; broken global Codex TOML flagged.
5. Subdirectory cwd + Unicode/space filenames + out-of-repo path safety.
6. Unborn-HEAD (zero-commit) Git repo & non-Git directory resilience.
7. Fail-open resilience under corrupted hooks.sqlite3 & malformed stdin JSON.
8. Scale & dedup: 1,000 noise memories + 20 repeated edits -> single injection, fast latency.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

src = Path(__file__).resolve().parents[1] / "src"


def cli(cwd, env, *args, event=None, raw_stdin=None, expect_fail=False):
    inp = raw_stdin if raw_stdin is not None else (json.dumps(event).encode() if event is not None else b"")
    proc = subprocess.run(
        [sys.executable, "-B", str(src / "cli.py"), *args],
        cwd=cwd,
        env=env,
        input=inp,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if expect_fail:
        assert proc.returncode != 0, (args, proc.stdout, proc.stderr)
    else:
        assert proc.returncode == 0, (args, proc.stderr.decode("utf-8", "replace"), proc.stdout.decode("utf-8", "replace"))
    out = proc.stdout.decode("utf-8", "replace")
    return json.loads(out) if (event is not None or raw_stdin is not None) else out


def git(cwd, *args):
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10, check=False)
    assert proc.returncode == 0, (args, proc.stderr)
    return proc.stdout.strip()


with tempfile.TemporaryDirectory(prefix="wm-scenarios-") as tmp:
    base = Path(tmp).resolve()
    projects_root = base / "projects"
    root = projects_root / "我的项目"
    sub = root / "services/billing"
    sub.mkdir(parents=True)
    pay_file = sub / "支付 逻辑.py"
    pay_file.write_text("def pay():\n    return 1\n", encoding="utf-8")
    (root / "README.md").write_text("# 我的项目\n", encoding="utf-8")

    env = dict(
        os.environ,
        HOME=str(base / "home"),
        USERPROFILE=str(base / "home"),
        CODEX_HOME=str(base / "home/.codex"),
        DSH_RAG_PROJECTS_ROOT=str(projects_root),
        DSH_RAG_DATA=str(base / "data"),
        DSH_RAG_DB=str(base / "main.db"),
        DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
        DSH_RAG_EMBED="off",
        DSH_RAG_STARTUP_ARCHIVE="0",
        DSH_RAG_DOCTOR_DSH="0",
        DSH_RAG_TOKEN="",
        PYTHONIOENCODING="utf-8",
    )

    # --- Scenario 6a: Unborn HEAD (git init with 0 commits) ---
    git(root, "init", "-q")
    git(root, "config", "user.name", "Tester")
    git(root, "config", "user.email", "tester@example.invalid")
    cli(root, env, "setup", "antigravity")
    cli(root, env, "init")
    cli(
        root,
        env,
        "remember",
        "--project",
        "我的项目",
        "--kind",
        "decision",
        "--title",
        "UnbornRule",
        "--path",
        "services/billing/支付 逻辑.py",
        "--content",
        "UNBORN_HEAD_OK",
    )
    unborn_hit = cli(
        sub,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(sub),
            "workspacePaths": [str(root)],
            "conversationId": "s-unborn",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert "UNBORN_HEAD_OK" in unborn_hit["reason"], unborn_hit
    assert cli(
        root,
        env,
        "antigravity-hook",
        event={"hookEventName": "Stop", "cwd": str(root), "workspacePaths": [str(root)], "conversationId": "s-unborn"},
    ) == {}

    # Now make initial commit
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "Initial unicode repo")

    # --- Scenario 1 & 2: A->B->A meta refresh, glob PreInvocation stale hint, uncommitted dirty edit ---
    sys.path.insert(0, str(src))
    for k, v in env.items():
        os.environ[k] = v
    import store as store_mod

    st = store_mod.Store(Path(env["DSH_RAG_DB"]))
    with closing(st._conn):
        id_a, _ = st.remember("我的项目", "decision", "DBEngine", "Use SQLite", meta={"paths": ["old/path.py"]})
        old_sha = st.get_memory(id_a).meta["source_commit"]
        id_b, _ = st.remember(
            "我的项目", "decision", "DBEnginePG", "Use PG", meta={"paths": ["services/billing/*.py"]}, supersedes_id=id_a
        )
        pay_file.write_text("def pay():\n    return 2\n", encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "Update pay")
        new_head = git(root, "rev-parse", "HEAD")

        # Reactivate A with updated path & new HEAD
        st.remember(
            "我的项目", "decision", "DBEngine", "Use SQLite", meta={"paths": ["services/billing/*.py"]}, supersedes_id=id_b
        )
        refreshed_a = st.get_memory(id_a)
        assert refreshed_a.status == "active"
        assert refreshed_a.meta["paths"] == ["services/billing/*.py"]
        assert refreshed_a.meta["source_commit"] == new_head and new_head != old_sha

        # Uncommitted dirty edit on pay_file must trigger [verify: path changed since ...] on BOTH PreToolUse and PreInvocation!
        pay_file.write_text("def pay():\n    return 999  # uncommitted dirty edit\n", encoding="utf-8")

        # Also add a decision with an unreachable commit SHA
        st.remember(
            "我的项目",
            "decision",
            "UnreachableCommitRule",
            "UNREACHABLE_BODY",
            meta={"paths": ["services/billing/支付 逻辑.py"], "source_commit": "deadbeef1234567"},
        )

    hit_dirty = cli(
        sub,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(sub),
            "workspacePaths": [str(root)],
            "conversationId": "s-dirty",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert "[verify: path changed since " in hit_dirty["reason"], hit_dirty
    assert "[verify: commit deadbee unreachable]" in hit_dirty["reason"], hit_dirty

    inv_dirty = cli(
        sub,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreInvocation",
            "cwd": str(sub),
            "workspacePaths": [str(root)],
            "conversationId": "s-dirty",
        },
    )
    inv_msg = inv_dirty["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[verify: path changed since " in inv_msg, inv_msg

    # --- Scenario 3: Expired pending_refs (never delivered) NOT suppressed by 7-day seen ---
    hit_exp1 = cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-expire",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert hit_exp1.get("reason")
    # Immediate duplicate PreToolUse before PreInvocation IS suppressed via pending_refs
    hit_exp_dup = cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-expire",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert hit_exp_dup == {}
    # Simulate 15 minutes passing so pending_refs expires without PreInvocation ever running
    hooks_db = Path(env["DSH_RAG_DB"]).with_name("main.db.hooks.sqlite3")
    with closing(sqlite3.connect(hooks_db)) as hdb:
        hdb.execute("UPDATE pending_refs SET ts = ts - 1000")
        hdb.commit()
    # Now editing again MUST re-surface the undelivered decision!
    hit_exp2 = cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-expire",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert hit_exp2.get("reason"), "Undelivered decision after pending expiry must re-surface!"

    # --- Scenario 5: Out-of-repo file edit must return {} ---
    outside = base / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    assert cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-out",
            "toolCall": {"name": "edit_file", "args": {"Path": str(outside)}},
        },
    ) == {}

    # --- Scenario 7: Fail-open under malformed stdin JSON and corrupted hooks.sqlite3 ---
    assert cli(root, env, "antigravity-hook", raw_stdin=b"{not valid json") == {}
    hooks_db.write_bytes(b"THIS IS NOT A SQLITE DATABASE" * 10)
    still_works = cli(
        root,
        env,
        "antigravity-hook",
        event={
            "hookEventName": "PreToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": "s-corrupt",
            "toolCall": {"name": "edit_file", "args": {"Path": str(pay_file)}},
        },
    )
    assert still_works.get("reason"), "Corrupted diagnostics DB must fail open and still return context"
    hooks_db.unlink()

    # --- Scenario 6b: Non-Git directory works cleanly ---
    nongit = projects_root / "plain_notes"
    nongit.mkdir()
    (nongit / "README.md").write_text("# Plain Notes\n", encoding="utf-8")
    (nongit / "spec.md").write_text("hello\n", encoding="utf-8")
    cli(nongit, env, "init")
    assert "Plain Notes" in cli(nongit, env, "resume")

    # --- Scenario 8: 1,000 noise memories + 20 consecutive edits -> single injection ---
    scale_root = projects_root / "scale_repo"
    (scale_root / "src").mkdir(parents=True)
    (scale_root / "src/core.py").write_text("x=1\n", encoding="utf-8")
    scale_db = base / "scale.db"
    scale_env = dict(env, DSH_RAG_DB=str(scale_db))
    st_scale = store_mod.Store(scale_db)
    with closing(st_scale._conn):
        st_scale.remember("scale_repo", "decision", "CoreRule", "CORE_SCALE_TOKEN", meta={"paths": ["src/core.py"]})
        ts_now = store_mod.now_iso()
        batch = []
        for i in range(1000):
            h = st_scale._hash("scale_repo", f"Noise-{i}", f"Body {i}")
            batch.append(("scale_repo", "fact", f"Noise-{i}", f"Body {i}", "{}", "active", None, "manual", ts_now, ts_now, h))
        st_scale._conn.executemany(
            "INSERT INTO memories (project,kind,title,content,meta_json,status,session_id,source,created_at,updated_at,content_hash) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            batch,
        )
        st_scale._conn.commit()
    cli(scale_root, scale_env, "setup", "codex")
    t0 = time.monotonic()
    sent_count = 0
    for _ in range(20):
        res = cli(
            scale_root,
            scale_env,
            "codex-hook",
            event={
                "hook_event_name": "PreToolUse",
                "cwd": str(scale_root),
                "session_id": "scale-20",
                "tool_name": "apply_patch",
                "tool_input": {"command": "*** Begin Patch\n*** Update File: src/core.py\n*** End Patch"},
            },
        )
        if res:
            sent_count += 1
            assert "CORE_SCALE_TOKEN" in res["hookSpecificOutput"]["additionalContext"]
    elapsed = time.monotonic() - t0
    assert sent_count == 1, f"Expected 1 injection across 20 edits, got {sent_count}"
    assert elapsed < 15.0, f"20 hook calls under 1000 memories took too long: {elapsed:.2f}s"

    # --- Scenario 4: Two HTTP servers with different store_ids -> doctor warns; broken Codex TOML -> review ---
    def free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    p_a, p_b = free_port(), free_port()
    env_a = dict(env, DSH_RAG_DB=str(base / "http_a.db"), DSH_RAG_DATA=str(base / "data_a"))
    env_b = dict(env, DSH_RAG_DB=str(base / "http_b.db"), DSH_RAG_DATA=str(base / "data_b"))
    proc_a = subprocess.Popen([sys.executable, "-B", str(src / "server.py"), "--http", f"127.0.0.1:{p_a}"], env=env_a, cwd=root, stderr=subprocess.DEVNULL)
    proc_b = subprocess.Popen([sys.executable, "-B", str(src / "server.py"), "--http", f"127.0.0.1:{p_b}"], env=env_b, cwd=root, stderr=subprocess.DEVNULL)
    try:
        for port in (p_a, p_b):
            for _ in range(50):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.1)
        cli(root, env, "uninstall", "antigravity")
        ag_cfg = base / "home/.gemini/config/mcp_config.json"
        ag_cfg.parent.mkdir(parents=True, exist_ok=True)
        ag_cfg.write_text(json.dumps({"mcpServers": {"workspace-memory": {"url": f"http://127.0.0.1:{p_a}/mcp"}}}), encoding="utf-8")
        cx_cfg = base / "home/.codex/config.toml"
        cx_cfg.parent.mkdir(parents=True, exist_ok=True)
        cx_cfg.write_text(f'[mcp_servers.workspace-memory]\nurl = "http://127.0.0.1:{p_b}/mcp"\n', encoding="utf-8")
        cli(root, env, "setup", "antigravity")
        cli(root, env, "setup", "codex")
        doc = cli(root, env, "doctor", "--plain")
        assert "HTTP clients point to different stores" in doc, doc

        # Broken global Codex TOML must fail setup instead of silently falling back to stdio
        cx_cfg.write_text("[mcp_servers.workspace-memory\nurl = broken", encoding="utf-8")
        cli(root, env, "setup", "codex", expect_fail=True)
    finally:
        for p in (proc_a, proc_b):
            p.terminate()
            p.wait(timeout=8)

print("All 8 real-world user scenario stress tests OK")
